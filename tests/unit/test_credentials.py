"""Unit tests for operating-system credential storage."""

import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from hypothesis import given, strategies as st

from slcli import credentials
from slcli.profiles import Profile, ProfileConfig


@given(
    active=st.one_of(st.none(), st.text(max_size=40)),
    pending=st.lists(st.text(max_size=40), max_size=30),
)
def test_windows_pkce_state_round_trip_deduplicates_pending_entries(
    active: Any, pending: list[str]
) -> None:
    """The persisted pointer retains its active generation and ordered pending IDs."""
    serialized = credentials._windows_pkce_state_value(active, pending)

    assert credentials._parse_windows_pkce_state(serialized) == (
        active,
        list(dict.fromkeys(pending)),
    )


@given(
    invalid=st.one_of(st.booleans(), st.integers()),
    field=st.sampled_from(("active", "pending", "pending_item")),
)
def test_windows_pkce_state_rejects_generated_invalid_fields(invalid: Any, field: str) -> None:
    """Invalid pointer fields and non-string cleanup entries fail explicitly."""
    if field == "active":
        state = {"active": invalid}
    elif field == "pending":
        state = {"pending": invalid}
    else:
        state = {"pending": [invalid]}

    with pytest.raises(credentials.CredentialStoreError):
        credentials._parse_windows_pkce_state(json.dumps(state))


@given(state=st.one_of(st.none(), st.booleans(), st.integers(), st.text(), st.lists(st.text())))
def test_windows_pkce_state_rejects_non_object_roots(state: Any) -> None:
    """JSON values other than an object are not valid credential pointers."""
    with pytest.raises(credentials.CredentialStoreError):
        credentials._parse_windows_pkce_state(json.dumps(state))


@pytest.fixture
def file_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProfileConfig:
    """Persist isolated profiles for both supported file credential types."""
    monkeypatch.setattr(
        ProfileConfig, "get_config_path", classmethod(lambda cls: tmp_path / "config.json")
    )
    config = ProfileConfig(
        profiles={
            "api": Profile(name="api", server="https://example.com", credential_id="profile-id"),
            "pkce": Profile(
                name="pkce", server="https://example.com", credential_id="pkce-id", auth_mode="pkce"
            ),
        }
    )
    config.save()
    return config


def test_macos_set_keeps_secret_out_of_process_arguments(monkeypatch: Any) -> None:
    """The macOS credential is sent over stdin and allows same-user processes."""
    run = MagicMock(return_value=subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(credentials, "_security_executable", lambda: "/usr/bin/security")
    monkeypatch.setattr(credentials.subprocess, "run", run)

    credentials._macos_set("profile-id", "api-key", "secret with spaces")

    args, kwargs = run.call_args
    assert args[0] == ["/usr/bin/security", "-i"]
    assert "-A" in kwargs["input"]
    assert "secret with spaces" in kwargs["input"]
    assert "secret with spaces" not in args[0]


def test_macos_get_returns_missing_item_as_none(monkeypatch: Any) -> None:
    """A missing macOS Keychain item is not an access failure."""
    monkeypatch.setattr(credentials, "_security_executable", lambda: "/usr/bin/security")
    monkeypatch.setattr(
        credentials.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            [],
            44,
            "",
            "security: SecKeychainSearchCopyNext: The specified item could not be found.",
        ),
    )

    assert credentials._macos_get("profile-id", "api-key") is None


def test_macos_locked_keychain_error_suggests_unlock(monkeypatch: Any) -> None:
    """A locked Keychain has a concrete recovery command in its error."""
    monkeypatch.setattr(credentials, "_security_executable", lambda: "/usr/bin/security")
    monkeypatch.setattr(
        credentials.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            [], 36, "", "security: User interaction is not allowed."
        ),
    )

    with pytest.raises(credentials.CredentialStoreError, match="security unlock-keychain"):
        credentials._macos_get("profile-id", "api-key")


@pytest.mark.parametrize("operation", ["_macos_get", "_macos_set", "_macos_delete"])
def test_macos_operations_report_keychain_errors(monkeypatch: Any, operation: str) -> None:
    """Security command failures are surfaced without exposing credential values."""
    monkeypatch.setattr(credentials, "_security_executable", lambda: "/usr/bin/security")
    monkeypatch.setattr(
        credentials.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 1, "", "access denied"),
    )

    with pytest.raises(credentials.CredentialStoreError, match="access denied"):
        if operation == "_macos_set":
            credentials._macos_set("profile-id", "api-key", "secret")
        else:
            getattr(credentials, operation)("profile-id", "api-key")


def test_macos_reads_and_deletes_existing_credential(monkeypatch: Any) -> None:
    """A successful Keychain read strips only the command's trailing newline."""
    run = MagicMock(return_value=subprocess.CompletedProcess([], 0, "secret value\n", ""))
    monkeypatch.setattr(credentials, "_security_executable", lambda: "/usr/bin/security")
    monkeypatch.setattr(credentials.subprocess, "run", run)

    assert credentials._macos_get("profile-id", "api-key") == "secret value"
    credentials._macos_delete("profile-id", "api-key")
    assert run.call_args.args[0][-1] == "profile:profile-id:api-key"


@pytest.mark.parametrize("operation", ["_macos_get", "_macos_set", "_macos_delete"])
def test_macos_launch_failure_uses_store_error(monkeypatch: Any, operation: str) -> None:
    """OS launch errors follow the same controlled error path as backend failures."""
    monkeypatch.setattr(credentials, "_security_executable", lambda: "/usr/bin/security")
    monkeypatch.setattr(credentials.subprocess, "run", MagicMock(side_effect=PermissionError()))

    with pytest.raises(credentials.CredentialStoreUnavailable, match="Could not launch"):
        if operation == "_macos_set":
            credentials._macos_set("profile-id", "api-key", "secret")
        else:
            getattr(credentials, operation)("profile-id", "api-key")


def test_macos_delete_ignores_missing_credential(monkeypatch: Any) -> None:
    """Deleting an already absent Keychain item is idempotent."""
    monkeypatch.setattr(credentials, "_security_executable", lambda: "/usr/bin/security")
    monkeypatch.setattr(
        credentials.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 44, "", ""),
    )

    credentials._macos_delete("profile-id", "api-key")


def test_file_credentials_round_trip(file_config: ProfileConfig) -> None:
    """File storage reads and updates both API keys and bundled PKCE credentials."""
    assert credentials.get_credential("profile-id", "api-key", "file") is None
    assert credentials.get_credential("pkce-id", "pkce", "file") is None
    credentials.set_credential("profile-id", "api-key", "secret", "file")
    credentials.set_credential("pkce-id", "pkce", '{"access_token": "token"}', "file")
    assert credentials.get_credential("profile-id", "api-key", "file") == "secret"
    assert json.loads(credentials.get_credential("pkce-id", "pkce", "file") or "") == {
        "access_token": "token"
    }
    credentials.delete_credential("profile-id", "api-key", "file")
    credentials.delete_credential("pkce-id", "pkce", "file")
    saved = ProfileConfig.load()
    assert saved.profiles["api"].api_key == ""
    assert saved.profiles["pkce"].pkce_credentials == {}


@pytest.mark.parametrize("value", ["not json", "[]"])
def test_file_rejects_invalid_pkce_bundle(file_config: ProfileConfig, value: str) -> None:
    """Only JSON objects can be saved as file-backed PKCE credentials."""
    before = ProfileConfig.get_config_path().read_text()

    with pytest.raises(credentials.CredentialStoreError, match="bundle is invalid"):
        credentials.set_credential("pkce-id", "pkce", value, "file")
    assert ProfileConfig.get_config_path().read_text() == before


@pytest.mark.parametrize("operation", ["set", "delete"])
def test_file_save_failure_uses_store_error(
    file_config: ProfileConfig, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    """File persistence errors do not escape the credential-store error contract."""
    monkeypatch.setattr(ProfileConfig, "save", MagicMock(side_effect=RuntimeError("disk full")))

    with pytest.raises(credentials.CredentialStoreError, match="config file"):
        if operation == "set":
            credentials.set_credential("pkce-id", "pkce", "{}", "file")
        else:
            credentials.delete_credential("pkce-id", "pkce", "file")


def test_get_credential_is_cached_and_invalidated_after_set(monkeypatch: Any) -> None:
    """Repeated reads avoid backend calls and writes clear cached values."""
    backend = MagicMock()
    backend.get_password.side_effect = ["first", "second"]
    monkeypatch.setattr(credentials.platform, "system", lambda: "Linux")
    monkeypatch.setattr(credentials, "_get_keyring_module", lambda: backend)
    credentials._cached_get.cache_clear()

    assert credentials.get_credential("profile-id", "api-key") == "first"
    assert credentials.get_credential("profile-id", "api-key") == "first"
    assert backend.get_password.call_count == 1

    credentials.set_credential("profile-id", "api-key", "replacement")
    assert credentials.get_credential("profile-id", "api-key") == "second"
    assert backend.set_password.call_count == 1
    assert backend.get_password.call_count == 2


@pytest.mark.parametrize("fail_suffix", [":refresh-token", ":pkce:active"])
def test_windows_pkce_credentials_use_split_size_limited_items(
    monkeypatch: Any, fail_suffix: str
) -> None:
    """Windows PKCE values fit Credential Manager's per-item blob limit."""
    import keyring.errors

    class SizeLimitedKeyring:
        errors = keyring.errors

        def __init__(self) -> None:
            self.values: dict[tuple[str, str], str] = {}
            self.fail_suffix: str | None = None
            self.fail_delete_suffix: str | None = None

        def set_password(self, service: str, account: str, password: str) -> None:
            should_fail = bool(self.fail_suffix and account.endswith(self.fail_suffix))
            if self.fail_suffix == "commit-pointer" and account.endswith(":pkce:active"):
                previous_value = self.values.get((service, account))
                previous = json.loads(previous_value) if previous_value else {"active": None}
                current = json.loads(password)
                should_fail = previous.get("active") != current.get("active")
            if should_fail:
                self.fail_suffix = None
                raise ValueError("simulated keyring write failure")
            if len(password.encode("utf-16-le")) > 2560:
                raise ValueError("credential blob exceeds 2560 bytes")
            self.values[(service, account)] = password

        def get_password(self, service: str, account: str) -> str | None:
            return self.values.get((service, account))

        def delete_password(self, service: str, account: str) -> None:
            if self.fail_delete_suffix and account.endswith(self.fail_delete_suffix):
                self.fail_delete_suffix = None
                raise ValueError("simulated keyring delete failure")
            try:
                del self.values[(service, account)]
            except KeyError as exc:
                raise keyring.errors.PasswordDeleteError() from exc

    backend = SizeLimitedKeyring()
    monkeypatch.setattr(credentials.platform, "system", lambda: "Windows")
    monkeypatch.setattr(credentials, "_get_keyring_module", lambda: backend)
    credentials._cached_get.cache_clear()
    bundle = {
        "access-token": "a" * 1250,
        "refresh-token": "r" * 1250,
        "access-expires-at": 1780000000.0,
    }
    serialized_bundle = json.dumps(bundle)
    assert len(serialized_bundle.encode("utf-16-le")) > 2560

    credentials.set_credential("profile-id", "pkce", serialized_bundle)

    assert len(backend.values) == 4
    assert all(
        len(value.encode("utf-16-le")) <= 2560
        for account, value in backend.values.items()
        if account[1] != credentials.credential_account("profile-id", "pkce:active")
    )
    assert json.loads(credentials.get_credential("profile-id", "pkce") or "") == bundle

    committed_values = backend.values.copy()
    pointer_account = (
        credentials.KEYRING_SERVICE,
        credentials.credential_account("profile-id", credentials.WINDOWS_PKCE_ACTIVE_ACCOUNT),
    )
    active_generation = json.loads(backend.values[pointer_account])["active"]
    updated_bundle = {**bundle, "access-token": "new-access-token"}
    backend.fail_suffix = "commit-pointer" if fail_suffix == ":pkce:active" else fail_suffix
    with pytest.raises(credentials.CredentialStoreError, match="Could not write"):
        credentials.set_credential("profile-id", "pkce", json.dumps(updated_bundle))
    if fail_suffix == ":pkce:active":
        failed_state = json.loads(backend.values[pointer_account])
        assert failed_state["active"] == active_generation
        assert len(failed_state["pending"]) == 1
    else:
        assert backend.values == committed_values
    assert json.loads(credentials.get_credential("profile-id", "pkce") or "") == bundle

    credentials.set_credential("profile-id", "pkce", json.dumps(updated_bundle))
    assert len(backend.values) == 4
    assert json.loads(credentials.get_credential("profile-id", "pkce") or "") == updated_bundle

    old_generation = json.loads(backend.values[pointer_account])["active"]
    cleanup_bundle = {**updated_bundle, "access-token": "cleanup-test-token"}
    backend.fail_delete_suffix = f":{old_generation}:access-token"
    credentials.set_credential("profile-id", "pkce", json.dumps(cleanup_bundle))
    pending_state = json.loads(backend.values[pointer_account])
    assert old_generation in pending_state["pending"]
    assert json.loads(credentials.get_credential("profile-id", "pkce") or "") == cleanup_bundle

    credentials.delete_credential("profile-id", "pkce")
    assert backend.values == {}
    assert credentials.get_credential("profile-id", "pkce") is None

    credentials.set_credential("profile-id", "pkce", '{"access-token": "token"}')
    assert json.loads(credentials.get_credential("profile-id", "pkce") or "") == {
        "access-token": "token"
    }
    credentials.delete_credential("profile-id", "pkce")
    assert backend.values == {}


def test_linux_rejects_non_secret_service_backend(monkeypatch: Any) -> None:
    """Linux never selects an unencrypted fallback keyring backend implicitly."""
    import keyring

    monkeypatch.setattr(credentials.platform, "system", lambda: "Linux")
    monkeypatch.setattr(keyring, "get_keyring", lambda: object())

    with pytest.raises(credentials.CredentialStoreUnavailable, match="Secret Service"):
        credentials._get_keyring_module()


def test_linux_selects_secret_service_from_chainer(monkeypatch: Any) -> None:
    """An encrypted backend in a chain is selected without using plaintext fallbacks."""
    import keyring
    from keyring.backends.SecretService import Keyring
    from keyring.backends.chainer import ChainerBackend

    secret_service = object.__new__(Keyring)
    chainer = object.__new__(ChainerBackend)
    monkeypatch.setattr(ChainerBackend, "backends", [object(), secret_service])
    monkeypatch.setattr(credentials.platform, "system", lambda: "Linux")
    monkeypatch.setattr(keyring, "get_keyring", lambda: chainer)
    select = MagicMock()
    monkeypatch.setattr(keyring, "set_keyring", select)

    assert credentials._get_keyring_module() is keyring
    select.assert_called_once_with(secret_service)


def test_keyring_read_and_delete_errors(monkeypatch: Any) -> None:
    """Backend failures distinguish missing credentials from other failures."""
    import keyring.errors

    backend = MagicMock()
    backend.errors.PasswordDeleteError = keyring.errors.PasswordDeleteError
    monkeypatch.setattr(credentials.platform, "system", lambda: "Linux")
    monkeypatch.setattr(credentials, "_get_keyring_module", lambda: backend)
    credentials._cached_get.cache_clear()
    backend.get_password.side_effect = RuntimeError("backend read failure")
    with pytest.raises(credentials.CredentialStoreError, match="Could not read"):
        credentials.get_credential("profile-id", "api-key")

    backend.get_password.side_effect = None
    backend.get_password.return_value = None
    backend.delete_password.side_effect = keyring.errors.PasswordDeleteError()
    credentials.delete_credential("profile-id", "api-key")
    backend.delete_password.side_effect = RuntimeError("backend delete failure")
    with pytest.raises(credentials.CredentialStoreError, match="Could not delete"):
        credentials.delete_credential("profile-id", "api-key")


@pytest.mark.parametrize("system", ["Windows", "Linux"])
def test_keyring_read_failure_suggests_recovery(monkeypatch: Any, system: str) -> None:
    """An inaccessible store gives actionable guidance without exposing backend details."""
    backend = MagicMock()
    backend.get_password.side_effect = RuntimeError("sensitive backend details")
    monkeypatch.setattr(credentials.platform, "system", lambda: system)
    monkeypatch.setattr(credentials, "_get_keyring_module", lambda: backend)
    credentials._cached_get.cache_clear()

    with pytest.raises(credentials.CredentialStoreError) as error:
        credentials.get_credential("profile-id", "api-key")

    assert "SLCLI_API_KEY" in str(error.value)
    assert "sensitive backend details" not in str(error.value)
    assert ("Credential Manager" if system == "Windows" else "Secret Service") in str(error.value)


@pytest.mark.parametrize("system", ["Windows", "Linux"])
def test_keyring_initialization_failure_suggests_recovery(monkeypatch: Any, system: str) -> None:
    """Backend initialization failure suggests a usable alternative."""
    import keyring

    monkeypatch.setattr(credentials.platform, "system", lambda: system)
    monkeypatch.setattr(keyring, "get_keyring", MagicMock(side_effect=RuntimeError("unavailable")))

    with pytest.raises(credentials.CredentialStoreUnavailable) as error:
        credentials._get_keyring_module()

    assert "--credential-store file" in str(error.value)
    assert "SLCLI_API_KEY" in str(error.value)


@pytest.mark.parametrize(
    ("system", "operation"),
    [
        ("Windows", "api-key"),
        ("Linux", "api-key"),
        ("Windows", "legacy"),
        ("Linux", "legacy"),
        ("Windows", "windows-generation"),
        ("Windows", "windows-pointer"),
    ],
)
@pytest.mark.parametrize("read_fails", [False, True])
def test_keyring_delete_error_does_not_claim_inaccessible_item_removed(
    monkeypatch: Any, system: str, operation: str, read_fails: bool
) -> None:
    """A failed delete is not treated as missing when the item remains or cannot be read."""
    import keyring.errors

    backend = MagicMock()
    backend.errors = keyring.errors
    backend.delete_password.side_effect = keyring.errors.PasswordDeleteError("access denied")
    if operation in ("windows-pointer", "windows-generation"):
        pointer = (
            '{"active": "generation", "pending": []}'
            if operation == "windows-generation"
            else '{"active": null, "pending": []}'
        )
        backend.get_password.side_effect = (
            [pointer, RuntimeError("read denied")] if read_fails else [pointer, "still present"]
        )
    elif read_fails:
        backend.get_password.side_effect = RuntimeError("read denied")
    else:
        backend.get_password.return_value = "still present"
    monkeypatch.setattr(credentials.platform, "system", lambda: system)
    monkeypatch.setattr(credentials, "_get_keyring_module", lambda: backend)

    with pytest.raises(credentials.CredentialStoreError):
        if operation == "legacy":
            credentials._delete_legacy_pkce_account("PKCE:dev:access-token")
        elif operation == "windows-generation":
            credentials.delete_credential("profile-id", "pkce")
        elif operation == "windows-pointer":
            credentials.delete_credential("profile-id", "pkce")
        else:
            credentials.delete_credential("profile-id", "api-key")


def test_windows_failed_pkce_delete_invalidates_cached_fields(monkeypatch: Any) -> None:
    """A partial deletion does not leave removed token fields in the process cache."""
    import keyring.errors

    backend = MagicMock()
    backend.errors = keyring.errors
    pointer = credentials.credential_account("profile-id", "pkce:active")
    access = credentials.credential_account("profile-id", "pkce:generation:access-token")
    refresh = credentials.credential_account("profile-id", "pkce:generation:refresh-token")
    values = {
        pointer: '{"active": "generation", "pending": []}',
        access: '"access"',
        refresh: '"refresh"',
    }

    def get_password(_service: str, account: str) -> str | None:
        return values.get(account)

    def delete_password(_service: str, account: str) -> None:
        if account == refresh:
            raise keyring.errors.PasswordDeleteError("access denied")
        values.pop(account, None)

    backend.get_password.side_effect = get_password
    backend.delete_password.side_effect = delete_password
    monkeypatch.setattr(credentials.platform, "system", lambda: "Windows")
    monkeypatch.setattr(credentials, "_get_keyring_module", lambda: backend)
    credentials._cached_get.cache_clear()
    assert json.loads(credentials.get_credential("profile-id", "pkce") or "") == {
        "access-token": "access",
        "refresh-token": "refresh",
    }

    with pytest.raises(credentials.CredentialStoreError):
        credentials.delete_credential("profile-id", "pkce")

    assert json.loads(credentials.get_credential("profile-id", "pkce") or "") == {
        "refresh-token": "refresh",
    }


def test_keyring_unavailable_on_write(monkeypatch: Any) -> None:
    """A missing keyring backend suggests file storage instead of leaking a traceback."""
    import keyring.errors

    backend = MagicMock()
    backend.errors.NoKeyringError = keyring.errors.NoKeyringError
    backend.set_password.side_effect = keyring.errors.NoKeyringError()
    monkeypatch.setattr(credentials.platform, "system", lambda: "Linux")
    monkeypatch.setattr(credentials, "_get_keyring_module", lambda: backend)

    with pytest.raises(credentials.CredentialStoreUnavailable, match="--credential-store file"):
        credentials.set_credential("profile-id", "api-key", "secret")


@pytest.mark.parametrize("failure_stage", ["read", "journal", "field", "commit"])
def test_windows_pkce_backend_loss_preserves_possible_partial_writes(
    monkeypatch: pytest.MonkeyPatch, failure_stage: str
) -> None:
    """Only backend failure before the first write proves no cleanup is needed."""
    import keyring.errors

    backend = MagicMock()
    backend.errors = keyring.errors
    backend.get_password.return_value = None
    if failure_stage == "read":
        backend.get_password.side_effect = keyring.errors.NoKeyringError("unavailable")
    write_attempts = 0
    failing_attempt = {"journal": 1, "field": 2, "commit": 3}.get(failure_stage)

    def write(service: str, account: str, value: str) -> None:
        nonlocal write_attempts
        write_attempts += 1
        if write_attempts == failing_attempt:
            raise keyring.errors.NoKeyringError("unavailable")

    backend.set_password.side_effect = write
    backend.delete_password.side_effect = keyring.errors.NoKeyringError("unavailable")
    monkeypatch.setattr(credentials.platform, "system", lambda: "Windows")
    monkeypatch.setattr(credentials, "_get_keyring_module", lambda: backend)

    with pytest.raises(credentials.CredentialStoreError) as error:
        credentials.set_credential("profile-id", "pkce", '{"access-token": "token"}')

    assert isinstance(error.value, credentials.CredentialStoreUnavailable) == (
        failure_stage == "read"
    )
    assert write_attempts == (0 if failure_stage == "read" else failing_attempt)


def test_delete_profile_credentials_removes_legacy_pkce_items(monkeypatch: Any) -> None:
    """Profile cleanup deletes old token entries without reading them."""
    backend = MagicMock()
    monkeypatch.setattr(credentials.platform, "system", lambda: "Linux")
    monkeypatch.setattr(credentials, "_get_keyring_module", lambda: backend)

    credentials.delete_profile_credentials("profile-id", "os", "dev", "pkce")

    deleted_accounts = [call.args[1] for call in backend.delete_password.call_args_list]
    assert deleted_accounts == [
        "PKCE:dev:access-token",
        "PKCE:dev:refresh-token",
        "PKCE:dev:access-expires-at",
        "PKCE:dev:session-key",
        "PKCE:dev:session-expires-at",
        "profile:profile-id:api-key",
        "profile:profile-id:pkce",
    ]
    backend.get_password.assert_not_called()


def test_delete_api_key_profile_also_removes_legacy_pkce_items(monkeypatch: Any) -> None:
    """A PKCE-to-API-key transition does not skip old per-token accounts."""
    backend = MagicMock()
    monkeypatch.setattr(credentials.platform, "system", lambda: "Linux")
    monkeypatch.setattr(credentials, "_get_keyring_module", lambda: backend)

    credentials.delete_profile_credentials("profile-id", "os", "dev", "api-key")

    deleted = [call.args[1] for call in backend.delete_password.call_args_list]
    assert deleted[:5] == [
        f"PKCE:dev:{credential}" for credential in credentials.LEGACY_PKCE_CREDENTIALS
    ]
    assert deleted[-2:] == ["profile:profile-id:pkce", "profile:profile-id:api-key"]


def test_delete_api_key_profile_removes_active_credential_last(monkeypatch: Any) -> None:
    """API-key profile cleanup removes inactive PKCE data before the API key."""
    backend = MagicMock()
    monkeypatch.setattr(credentials.platform, "system", lambda: "Linux")
    monkeypatch.setattr(credentials, "_get_keyring_module", lambda: backend)

    credentials.delete_profile_credentials("profile-id", "os")

    deleted_accounts = [call.args[1] for call in backend.delete_password.call_args_list]
    assert deleted_accounts == [
        "profile:profile-id:pkce",
        "profile:profile-id:api-key",
    ]


def test_delete_file_profile_without_legacy_os_store(monkeypatch: Any) -> None:
    """A file-backed profile can be removed when legacy OS storage is unavailable."""
    monkeypatch.setattr(credentials.platform, "system", lambda: "Linux")
    monkeypatch.setattr(
        credentials,
        "_get_keyring_module",
        MagicMock(side_effect=credentials.CredentialStoreUnavailable("no store")),
    )

    credentials.delete_profile_credentials("profile-id", "file", "dev")

    with pytest.raises(credentials.CredentialStoreUnavailable):
        credentials.delete_profile_credentials("profile-id", "os", "dev")
