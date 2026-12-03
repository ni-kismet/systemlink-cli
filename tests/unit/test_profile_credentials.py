"""Behavior tests through the profile credential module's interface."""

import json
import multiprocessing
import os
from multiprocessing.synchronize import Event
from pathlib import Path
from typing import Iterator, Optional

import pytest
from filelock import FileLock

from slcli import credentials
from slcli.profile_credentials import (
    PENDING_DELETIONS_SETTING,
    ProfileCredentialError,
    delete_profile_with_credentials,
    finish_pending_profile_deletion,
    retry_pending_profile_deletions,
    save_profile_credentials,
    secure_profile_credentials,
)
from slcli.profiles import Profile, ProfileConfig


def _run_credential_transaction(
    config_path: str, operation: str, ready: Event, proceed: Event, completed: Event
) -> None:
    os.environ["SLCLI_CONFIG"] = config_path
    config = ProfileConfig.load()
    original = config.profiles["dev"]
    store = Path(config_path).parent / "store"

    def set_value(profile_id: str, credential: str, value: str) -> None:
        (store / f"{profile_id}-{credential}").write_text(value, encoding="utf-8")

    def get_value(profile_id: str, credential: str) -> Optional[str]:
        path = store / f"{profile_id}-{credential}"
        return path.read_text(encoding="utf-8") if path.exists() else None

    def delete(profile_id: str, credential: str) -> None:
        (store / f"{profile_id}-{credential}").unlink(missing_ok=True)

    ready.set()
    assert proceed.wait(20), "Transaction was not started"
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(credentials.platform, "system", lambda: "Darwin")
        monkeypatch.setattr(credentials, "_macos_set", set_value)
        monkeypatch.setattr(credentials, "_macos_get", get_value)
        monkeypatch.setattr(credentials, "_macos_delete", delete)
        monkeypatch.setattr(credentials, "_macos_delete_account", lambda account: None)
        if operation == "login":
            save_profile_credentials(
                config,
                Profile(
                    name="dev",
                    server="https://new.example.com",
                    api_key="new-key",
                    credential_store="os",
                ),
            )
        elif operation == "secure":
            secure_profile_credentials(config, [original])
        elif operation == "logout":
            delete_profile_with_credentials(config, original)
        elif operation == "use":
            from click.testing import CliRunner

            from slcli.main import cli

            result = CliRunner().invoke(cli, ["config", "use", "other"])
            assert result.exit_code == 0, result.output
        elif operation == "cache":
            from slcli.profiles import save_service_probe_cache_entry

            save_service_probe_cache_entry("probe", {"available": True})
        elif operation == "warning":
            from types import SimpleNamespace

            from slcli import utils

            monkeypatch.delenv("SLCLI_API_KEY", raising=False)
            monkeypatch.setattr(
                utils, "sys", SimpleNamespace(stderr=SimpleNamespace(isatty=lambda: True))
            )
            assert utils.get_auth_resolution().value == "other"
        elif operation == "file-set":
            credentials.set_credential(
                config.profiles["other"].credential_id, "api-key", "updated", "file"
            )
        elif operation == "file-delete":
            credentials.delete_credential(config.profiles["other"].credential_id, "api-key", "file")
        else:
            retry_pending_profile_deletions(config)
    completed.set()


@pytest.mark.parametrize(
    "second_operation",
    ["login", "secure", "logout", "cleanup", "use", "cache", "warning", "file-set", "file-delete"],
)
def test_process_transactions_reload_stale_snapshots_under_lock(
    config: ProfileConfig, second_operation: str
) -> None:
    """Concurrent lifecycle operations leave only credentials referenced by metadata."""
    config.add_profile(Profile(name="dev", server="https://old.example.com", api_key="old-key"))
    path = ProfileConfig.get_config_path().resolve()
    store = path.parent / "store"
    store.mkdir()
    pending = []
    if second_operation not in {"login", "secure", "logout"}:
        pending = [{"id": "obsolete", "name": "dev", "store": "os", "auth-mode": "api-key"}]
        config.settings[PENDING_DELETIONS_SETTING] = pending
        (store / "obsolete-api-key").write_text("obsolete-key", encoding="utf-8")
    config.save()
    context = multiprocessing.get_context("spawn")
    proceed = context.Event()
    ready = [context.Event(), context.Event()]
    completed = [context.Event(), context.Event()]
    processes = [
        context.Process(
            target=_run_credential_transaction,
            args=(str(path), operation, ready[index], proceed, completed[index]),
        )
        for index, operation in enumerate(["login", second_operation])
    ]
    try:
        with FileLock(str(path) + ".lock"):
            for process in processes:
                process.start()
            assert all(event.wait(20) for event in ready)
            proceed.set()
            assert not any(event.wait(0.25) for event in completed)
            assert [item.name for item in store.iterdir()] == (
                ["obsolete-api-key"] if pending else []
            )
        for process in processes:
            process.join(20)
            assert process.exitcode == 0
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(20)

    saved = ProfileConfig.load()
    assert saved.profiles["other"].api_key == {"file-set": "updated", "file-delete": ""}.get(
        second_operation, "other"
    )
    assert saved.current_profile == "other"
    if second_operation == "cleanup":
        pending = []
    assert saved.settings.get(PENDING_DELETIONS_SETTING, []) == pending
    if second_operation == "cache":
        assert saved.settings["service-probe-cache"]["probe"] == {"available": True}
    if second_operation == "warning":
        assert saved.settings["plaintext-credential-warning-date"]
    current = saved.get_profile("dev")
    if current is None:
        assert second_operation == "logout"
        assert list(store.iterdir()) == []
    else:
        assert current.credential_store == "os"
        assert current.api_key == ""
        expected = [f"{current.credential_id}-api-key"]
        if pending:
            expected.append("obsolete-api-key")
        assert sorted(item.name for item in store.iterdir()) == sorted(expected)
        assert (store / f"{current.credential_id}-api-key").read_text() == "new-key"


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProfileConfig:
    """Use an isolated config with an unrelated selected profile."""
    path = tmp_path / "config.json"
    monkeypatch.setattr(ProfileConfig, "get_config_path", classmethod(lambda cls: path))
    config = ProfileConfig(current_profile="other")
    config.add_profile(Profile(name="other", server="https://other.example.com", api_key="other"))
    config.save()
    return config


@pytest.fixture
def credential_store(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[dict[tuple[str, str], str]]:
    """Substitute native storage without replacing the credential module."""
    store: dict[tuple[str, str], str] = {}

    def get(profile_id: str, credential: str) -> Optional[str]:
        return store.get((profile_id, credential))

    def set_value(profile_id: str, credential: str, value: str) -> None:
        store[profile_id, credential] = value

    def delete(profile_id: str, credential: str) -> None:
        store.pop((profile_id, credential), None)

    monkeypatch.setattr(credentials.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(credentials, "_macos_get", get)
    monkeypatch.setattr(credentials, "_macos_set", set_value)
    monkeypatch.setattr(credentials, "_macos_delete", delete)
    monkeypatch.setattr(credentials, "_macos_delete_account", lambda account: None)
    credentials._cached_get.cache_clear()
    yield store
    credentials._cached_get.cache_clear()


@pytest.mark.parametrize("auth_mode", ["api-key", "pkce"])
@pytest.mark.parametrize("original_store", ["file", "os"])
@pytest.mark.parametrize("set_current", [False, True])
def test_login_replaces_credentials_and_selects_profile(
    config: ProfileConfig,
    credential_store: dict[tuple[str, str], str],
    monkeypatch: pytest.MonkeyPatch,
    auth_mode: str,
    original_store: str,
    set_current: bool,
) -> None:
    """Persistence exposes the new credential and retires the previous ID."""
    original = Profile(
        name="dev",
        server="https://old.example.com",
        credential_store=original_store,
        api_key="old" if original_store == "file" else "",
    )
    config.add_profile(original)
    config.save()
    if original_store == "os":
        credential_store[(original.credential_id, "api-key")] = "old"

    def stage(profile_id: str, credential: str, value: str) -> None:
        assert ProfileConfig.load().profiles["dev"] == original
        if original_store == "os":
            assert credential_store[(original.credential_id, "api-key")] == "old"
        credential_store[(profile_id, credential)] = value

    monkeypatch.setattr(credentials, "_macos_set", stage)
    profile = Profile(
        name="dev",
        server="https://new.example.com",
        api_key="new-key" if auth_mode == "api-key" else "",
        credential_store="os",
        auth_mode=auth_mode,
        pkce_credentials=(
            {"access-token": "new-token", "refresh-token": None, "access-expires-at": None}
            if auth_mode == "pkce"
            else {}
        ),
    )

    assert save_profile_credentials(config, profile, set_current=set_current) == []

    saved = ProfileConfig.load()
    assert saved.current_profile == ("dev" if set_current else "other")
    assert saved.profiles["dev"].server == profile.server
    assert saved.profiles["dev"].credential_id != original.credential_id
    assert "new-key" not in ProfileConfig.get_config_path().read_text()
    assert "new-token" not in ProfileConfig.get_config_path().read_text()
    assert not any(profile_id == original.credential_id for profile_id, _ in credential_store)
    credential = "pkce" if auth_mode == "pkce" else "api-key"
    assert credentials.get_credential(profile.credential_id, credential) is not None
    assert PENDING_DELETIONS_SETTING not in saved.settings


def test_secure_batch_keeps_selection_and_stages_before_metadata(
    config: ProfileConfig,
    credential_store: dict[tuple[str, str], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """All selected plaintext profiles stay persisted until staging succeeds."""
    selected = [
        Profile(name=name, server="https://example.com", api_key=name) for name in ("dev", "prod")
    ]
    for profile in selected:
        config.add_profile(profile)
    config.save()

    def stage(profile_id: str, credential: str, value: str) -> None:
        saved = ProfileConfig.load()
        assert all(saved.profiles[profile.name].api_key == profile.name for profile in selected)
        credential_store[(profile_id, credential)] = value

    def verify(profile_id: str, credential: str) -> Optional[str]:
        saved = ProfileConfig.load()
        assert all(saved.profiles[profile.name].api_key == profile.name for profile in selected)
        return credential_store.get((profile_id, credential))

    monkeypatch.setattr(credentials, "_macos_set", stage)
    monkeypatch.setattr(credentials, "_macos_get", verify)

    assert secure_profile_credentials(config, selected) == (["dev", "prod"], [])

    saved = ProfileConfig.load()
    assert saved.current_profile == "other"
    for original in selected:
        secured = saved.profiles[original.name]
        assert secured.credential_id != original.credential_id
        assert secured.api_key == ""
        assert secured.credential_store == "os"
        assert credential_store[(secured.credential_id, "api-key")] == original.api_key


@pytest.mark.parametrize("auth_mode", ["api-key", "pkce"])
@pytest.mark.parametrize("failure", ["missing", "mismatch", "unavailable", "invalid"])
def test_secure_verification_failure_preserves_plaintext(
    config: ProfileConfig,
    credential_store: dict[tuple[str, str], str],
    monkeypatch: pytest.MonkeyPatch,
    auth_mode: str,
    failure: str,
) -> None:
    """Unreadable or incorrect staged values cannot replace the original profile."""
    original = Profile(
        name="dev",
        server="https://example.com",
        credential_store="file",
        auth_mode=auth_mode,
        api_key="original-secret" if auth_mode == "api-key" else "",
        pkce_credentials={"access-token": "original-secret"} if auth_mode == "pkce" else {},
    )
    config.add_profile(original)
    config.save()

    def read(profile_id: str, credential: str) -> Optional[str]:
        if failure == "unavailable":
            raise credentials.CredentialStoreUnavailable("store locked")
        if failure == "missing":
            return None
        if failure == "invalid":
            return "invalid-json"
        return '{"access-token": "other-secret"}' if credential == "pkce" else "other-secret"

    monkeypatch.setattr(credentials, "_macos_get", read)
    with pytest.raises(ProfileCredentialError) as error:
        secure_profile_credentials(config, [original])

    assert "original-secret" not in str(error.value)
    assert "other-secret" not in str(error.value)
    assert ProfileConfig.load().profiles["dev"] == original
    assert credential_store == {}


def test_secure_verification_failure_retains_failed_cleanup(
    config: ProfileConfig,
    credential_store: dict[tuple[str, str], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Failed verification cleans every staged item or records it for retry."""
    selected = [
        Profile(name=name, server="https://example.com", api_key=name) for name in ("dev", "prod")
    ]
    for profile in selected:
        config.add_profile(profile)
    config.save()
    reads = 0

    def read(profile_id: str, credential: str) -> Optional[str]:
        nonlocal reads
        reads += 1
        if reads == 2:
            raise credentials.CredentialStoreUnavailable("store locked")
        return credential_store.get((profile_id, credential))

    def deny_cleanup(profile_id: str, credential: str) -> None:
        raise credentials.CredentialStoreError("store locked")

    monkeypatch.setattr(credentials, "_macos_get", read)
    monkeypatch.setattr(credentials, "_macos_delete", deny_cleanup)
    with pytest.raises(ProfileCredentialError, match="Could not remove staged credentials"):
        secure_profile_credentials(config, selected)

    saved = ProfileConfig.load()
    assert all(saved.profiles[profile.name] == profile for profile in selected)
    assert {record["id"] for record in saved.settings[PENDING_DELETIONS_SETTING]} == {
        profile_id for profile_id, _ in credential_store
    }
    assert len(credential_store) == 2


def test_secure_removes_credential_after_partial_write_failure(
    config: ProfileConfig,
    credential_store: dict[tuple[str, str], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed write may have persisted a credential before reporting an error."""
    original = Profile(name="dev", server="https://example.com", api_key="original-secret")
    config.add_profile(original)
    config.save()

    def partial_write(profile_id: str, credential: str, value: str, store: str) -> None:
        credential_store[profile_id, credential] = value
        raise credentials.CredentialStoreError("write failed")

    monkeypatch.setattr("slcli.profile_credentials.set_credential", partial_write)
    with pytest.raises(ProfileCredentialError, match="write failed"):
        secure_profile_credentials(config, [original])

    assert ProfileConfig.load().profiles["dev"] == original
    assert credential_store == {}


@pytest.fixture
def pkce_store(
    system: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[dict[tuple[str, str], str]]:
    """Use an in-memory store with the selected OS adapter."""
    import keyring.errors

    class Keyring:
        errors = keyring.errors

        def __init__(self) -> None:
            self.values: dict[tuple[str, str], str] = {}

        def set_password(self, service: str, account: str, value: str) -> None:
            self.values[service, account] = value

        def get_password(self, service: str, account: str) -> Optional[str]:
            return self.values.get((service, account))

        def delete_password(self, service: str, account: str) -> None:
            try:
                del self.values[service, account]
            except KeyError as exc:
                raise keyring.errors.PasswordDeleteError() from exc

    backend = Keyring()
    monkeypatch.setattr(credentials.platform, "system", lambda: system)
    monkeypatch.setattr(credentials, "_get_keyring_module", lambda: backend)
    monkeypatch.setattr(
        credentials,
        "_macos_set",
        lambda profile_id, credential, value: backend.set_password(
            credentials.KEYRING_SERVICE,
            credentials.credential_account(profile_id, credential),
            value,
        ),
    )
    monkeypatch.setattr(
        credentials,
        "_macos_get",
        lambda profile_id, credential: backend.get_password(
            credentials.KEYRING_SERVICE, credentials.credential_account(profile_id, credential)
        ),
    )
    monkeypatch.setattr(
        credentials,
        "_macos_delete",
        lambda profile_id, credential: backend.delete_password(
            credentials.KEYRING_SERVICE, credentials.credential_account(profile_id, credential)
        ),
    )
    credentials._cached_get.cache_clear()
    yield backend.values
    credentials._cached_get.cache_clear()


@pytest.fixture
def file_pkce_profile(config: ProfileConfig, bundle_in_profile: dict[str, object]) -> Profile:
    """Persist a file-backed profile with the specified PKCE bundle."""
    profile = Profile(
        name="dev",
        server="https://example.com",
        credential_store="file",
        auth_mode="pkce",
        pkce_credentials=bundle_in_profile,
    )
    config.add_profile(profile)
    config.save()
    return profile


pkce_bundle_test_cases = [
    pytest.param(
        {
            "refresh-token": "refresh",
            "access-token": 'token-\u00e9\n"quoted"',
            "access-expires-at": 1780000000.5,
        },
        id="reordered-special-characters",
    ),
    pytest.param(
        {"refresh-token": None, "access-token": "token", "access-expires-at": None},
        id="null-fields",
    ),
    pytest.param(
        {"access-token": "token", "refresh-token": "", "access-expires-at": 0},
        id="empty-and-zero",
    ),
    pytest.param({"access-token": "token"}, id="missing-fields"),
    pytest.param({"access-token": "token", "unexpected": "value"}, id="extra-field"),
    pytest.param({"access-token": None, "refresh-token": None}, id="all-null"),
]
windows_pkce_bundle_test_cases = [
    pytest.param(
        {
            "refresh-token": "refresh",
            "access-token": 'token-\u00e9\n"quoted"',
            "access-expires-at": 1780000000.5,
        },
        {
            "access-token": 'token-\u00e9\n"quoted"',
            "refresh-token": "refresh",
            "access-expires-at": 1780000000.5,
        },
        id="reordered-special-characters",
    ),
    pytest.param(
        {"refresh-token": None, "access-token": "token", "access-expires-at": None},
        {"access-token": "token"},
        id="null-fields",
    ),
    pytest.param(
        {"access-token": "token", "refresh-token": "", "access-expires-at": 0},
        {"access-token": "token", "refresh-token": "", "access-expires-at": 0},
        id="empty-and-zero",
    ),
    pytest.param({"access-token": "token"}, {"access-token": "token"}, id="missing-fields"),
    pytest.param({"access-token": "token", "unexpected": "value"}, None, id="extra-field"),
    pytest.param({"access-token": None, "refresh-token": None}, None, id="all-null"),
]


@pytest.mark.usefixtures("pkce_store")
@pytest.mark.parametrize("system", ["Darwin", "Linux"])
@pytest.mark.parametrize("bundle_in_profile", pkce_bundle_test_cases)
def test_secure_pkce_round_trip_on_non_windows(
    config: ProfileConfig,
    file_pkce_profile: Profile,
    bundle_in_profile: dict[str, object],
) -> None:
    """Verify PKCE bundles moved to OS storage on macOS and Linux."""
    assert secure_profile_credentials(config, [file_pkce_profile]) == (["dev"], [])
    updated_profile = ProfileConfig.load().profiles["dev"]
    assert updated_profile.pkce_credentials == {}
    assert (
        json.loads(credentials.get_credential(updated_profile.credential_id, "pkce") or "")
        == bundle_in_profile
    )
    credentials.delete_credential(updated_profile.credential_id, "pkce")


@pytest.mark.parametrize("system", ["Windows"])
@pytest.mark.parametrize(
    "bundle_in_profile,bundle_in_windows_store", windows_pkce_bundle_test_cases
)
def test_secure_pkce_round_trip_on_windows(
    config: ProfileConfig,
    file_pkce_profile: Profile,
    bundle_in_windows_store: Optional[dict[str, object]],
    pkce_store: dict[tuple[str, str], str],
) -> None:
    """Verify PKCE bundle representation when moved from file to OS secure storage on Windows."""
    if bundle_in_windows_store:
        assert secure_profile_credentials(config, [file_pkce_profile]) == (["dev"], [])
        updated_profile = ProfileConfig.load().profiles["dev"]
        assert updated_profile.pkce_credentials == {}
        assert (
            json.loads(credentials.get_credential(updated_profile.credential_id, "pkce") or "")
            == bundle_in_windows_store
        )
        credentials.delete_credential(updated_profile.credential_id, "pkce")
    else:
        with pytest.raises(ProfileCredentialError):
            secure_profile_credentials(config, [file_pkce_profile])
        assert ProfileConfig.load().profiles["dev"] == file_pkce_profile
        assert pkce_store == {}


@pytest.mark.parametrize("operation", ["login", "secure"])
@pytest.mark.parametrize("cleanup_fails", [False, True])
@pytest.mark.parametrize("original_store", ["file", "os"])
@pytest.mark.parametrize("auth_mode", ["api-key", "pkce"])
def test_failed_save_preserves_profile_and_tracks_failed_cleanup(
    config: ProfileConfig,
    credential_store: dict[tuple[str, str], str],
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    cleanup_fails: bool,
    original_store: str,
    auth_mode: str,
) -> None:
    """Save failures preserve usable credentials and retryable cleanup records."""
    original = Profile(
        name="dev",
        server="https://old.example.com",
        api_key="old" if auth_mode == "api-key" else "",
        auth_mode=auth_mode,
        credential_store=original_store,
        pkce_credentials={"access-token": "old-token"} if auth_mode == "pkce" else {},
    )
    config.add_profile(original)
    config.save()
    save = ProfileConfig.save
    failed = False

    def fail_once(config: ProfileConfig) -> None:
        nonlocal failed
        if not failed:
            failed = True
            raise RuntimeError("disk full")
        save(config)

    def fail_cleanup(profile_id: str, credential: str) -> None:
        raise credentials.CredentialStoreError("locked")

    monkeypatch.setattr(ProfileConfig, "save", fail_once)
    if cleanup_fails:
        monkeypatch.setattr(credentials, "_macos_delete", fail_cleanup)

    with pytest.raises(ProfileCredentialError, match="Could not save"):
        if operation == "login":
            save_profile_credentials(
                config,
                Profile(
                    name="dev",
                    server="https://new.example.com",
                    api_key="new",
                    credential_store="os",
                    auth_mode=auth_mode,
                    pkce_credentials=(
                        {
                            "access-token": "new-token",
                            "refresh-token": None,
                            "access-expires-at": None,
                        }
                        if auth_mode == "pkce"
                        else {}
                    ),
                ),
                set_current=True,
            )
        else:
            secure_profile_credentials(config, [original])

    saved = ProfileConfig.load()
    assert saved.current_profile == "other"
    assert saved.profiles["dev"] == original
    assert config.profiles["dev"] == original
    pending = saved.settings.get(PENDING_DELETIONS_SETTING, [])
    if cleanup_fails:
        assert len(pending) == 1
        assert pending[0]["id"] != original.credential_id
        assert pending[0]["id"] in {profile_id for profile_id, _ in credential_store}
    else:
        assert pending == []
        assert credential_store == {}


@pytest.mark.parametrize("operation", ["login", "secure"])
def test_failed_rollback_reports_stranded_id_and_preserves_original(
    config: ProfileConfig,
    credential_store: dict[tuple[str, str], str],
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    """Compound failures retain usable metadata and identify the unreachable OS item."""
    original = Profile(name="dev", server="https://example.com", api_key="old")
    config.add_profile(original)
    config.save()

    def fail_save(config: ProfileConfig) -> None:
        raise RuntimeError("disk full")

    def fail_cleanup(profile_id: str, credential: str) -> None:
        raise credentials.CredentialStoreError("locked")

    monkeypatch.setattr(ProfileConfig, "save", fail_save)
    monkeypatch.setattr(credentials, "_macos_delete", fail_cleanup)
    with pytest.raises(ProfileCredentialError) as error:
        if operation == "login":
            save_profile_credentials(
                config,
                Profile(
                    name="dev", server="https://example.com", api_key="new", credential_store="os"
                ),
                set_current=True,
            )
        else:
            secure_profile_credentials(config, [original])

    saved = ProfileConfig.load()
    assert saved.profiles["dev"] == original
    assert saved.current_profile == "other"
    assert config.profiles["dev"] == original
    assert config.current_profile == "other"
    stranded_id = next(iter(credential_store))[0]
    assert stranded_id in str(error.value)
    assert "restore" in str(error.value)
    assert config.settings[PENDING_DELETIONS_SETTING][0]["id"] == stranded_id


def test_retirement_failure_keeps_successful_replacement(
    config: ProfileConfig,
    credential_store: dict[tuple[str, str], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retirement failure warns without rolling back a usable replacement."""
    original = Profile(name="dev", server="https://old.example.com", credential_store="os")
    config.add_profile(original)
    config.save()
    credential_store[(original.credential_id, "api-key")] = "old"

    def fail_cleanup(profile_id: str, credential: str) -> None:
        raise credentials.CredentialStoreError("locked")

    monkeypatch.setattr(credentials, "_macos_delete", fail_cleanup)
    profile = Profile(
        name="dev", server="https://new.example.com", api_key="new", credential_store="os"
    )

    warnings = save_profile_credentials(config, profile)

    assert len(warnings) == 1
    assert "Could not remove replaced credentials" in warnings[0]
    saved = ProfileConfig.load()
    assert saved.profiles["dev"].credential_id == profile.credential_id
    assert saved.settings[PENDING_DELETIONS_SETTING][0]["id"] == original.credential_id
    assert credentials.get_credential(profile.credential_id, "api-key") == "new"


@pytest.mark.parametrize("auth_mode", ["api-key", "pkce"])
@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_partial_login_write_is_removed_or_reachable_for_retry(
    config: ProfileConfig,
    credential_store: dict[tuple[str, str], str],
    monkeypatch: pytest.MonkeyPatch,
    auth_mode: str,
    cleanup_fails: bool,
) -> None:
    """Fallback keeps abandoned OS IDs separate from the usable file profile."""
    attempted: list[str] = []

    def partial_write(profile_id: str, credential: str, value: str) -> None:
        attempted.append(profile_id)
        credential_store[(profile_id, credential)] = value
        raise credentials.CredentialStoreError("partial write")

    def fail_cleanup(profile_id: str, credential: str) -> None:
        raise credentials.CredentialStoreError("locked")

    monkeypatch.setattr(credentials, "_macos_set", partial_write)
    if cleanup_fails:
        monkeypatch.setattr(credentials, "_macos_delete", fail_cleanup)
    profile = Profile(
        name="dev",
        server="https://example.com",
        api_key="new-key" if auth_mode == "api-key" else "",
        auth_mode=auth_mode,
        credential_store="os",
        pkce_credentials=(
            {"access-token": "new-token", "refresh-token": None, "access-expires-at": None}
            if auth_mode == "pkce"
            else {}
        ),
    )

    warnings = save_profile_credentials(config, profile)

    saved = ProfileConfig.load()
    assert saved.profiles["dev"].credential_store == "file"
    assert saved.profiles["dev"].credential_id != attempted[0]
    assert "storing this profile in the config file" in warnings[0]
    assert saved.profiles["dev"].api_key == profile.api_key
    assert saved.profiles["dev"].pkce_credentials == profile.pkce_credentials
    if cleanup_fails:
        assert saved.settings[PENDING_DELETIONS_SETTING][0]["id"] == attempted[0]
        assert "Retry cleanup" in warnings[1]
        monkeypatch.setattr(
            credentials,
            "_macos_delete",
            lambda profile_id, credential: credential_store.pop((profile_id, credential), None),
        )
        assert retry_pending_profile_deletions(saved) == ["dev"]
        assert ProfileConfig.load().profiles["dev"] == profile
    else:
        assert PENDING_DELETIONS_SETTING not in saved.settings
    assert credential_store == {}


@pytest.mark.parametrize("auth_mode", ["api-key", "pkce"])
@pytest.mark.parametrize("rollback_fails", [False, True])
def test_partial_login_write_save_failure_reports_abandoned_os_id(
    config: ProfileConfig,
    credential_store: dict[tuple[str, str], str],
    monkeypatch: pytest.MonkeyPatch,
    auth_mode: str,
    rollback_fails: bool,
) -> None:
    """Fallback errors identify abandoned OS credentials even when recovery saves fail."""
    original = Profile(name="dev", server="https://example.com", api_key="old")
    config.add_profile(original)
    config.save()
    save = ProfileConfig.save
    save_attempts = 0

    def partial_write(profile_id: str, credential: str, value: str) -> None:
        credential_store[(profile_id, credential)] = value
        raise credentials.CredentialStoreError("partial write")

    def fail_cleanup(profile_id: str, credential: str) -> None:
        raise credentials.CredentialStoreError("locked")

    def fail_save(config: ProfileConfig) -> None:
        nonlocal save_attempts
        save_attempts += 1
        if save_attempts == 1 or rollback_fails:
            raise RuntimeError("disk full")
        save(config)

    monkeypatch.setattr(credentials, "_macos_set", partial_write)
    monkeypatch.setattr(credentials, "_macos_delete", fail_cleanup)
    monkeypatch.setattr(ProfileConfig, "save", fail_save)
    profile = Profile(
        name="dev",
        server="https://example.com",
        api_key="new-key" if auth_mode == "api-key" else "",
        auth_mode=auth_mode,
        credential_store="os",
        pkce_credentials=(
            {"access-token": "new-token", "refresh-token": None, "access-expires-at": None}
            if auth_mode == "pkce"
            else {}
        ),
    )

    with pytest.raises(ProfileCredentialError) as error:
        save_profile_credentials(config, profile, set_current=True)

    stranded_id = next(iter(credential_store))[0]
    assert profile.credential_store == "file"
    assert profile.credential_id != stranded_id
    assert stranded_id in str(error.value)
    assert "locked" in str(error.value)
    assert "Retry cleanup" in str(error.value)
    assert save_attempts == 2
    assert config.settings[PENDING_DELETIONS_SETTING][0]["id"] == stranded_id
    assert config.profiles["dev"] == original
    assert config.current_profile == "other"
    saved = ProfileConfig.load()
    assert saved.profiles["dev"] == original
    assert saved.current_profile == "other"


@pytest.mark.parametrize("operation", ["login", "secure"])
@pytest.mark.parametrize("auth_mode", ["api-key", "pkce"])
def test_unavailable_store_preserves_each_operation_policy(
    config: ProfileConfig,
    credential_store: dict[tuple[str, str], str],
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    auth_mode: str,
) -> None:
    """Login permits warned file fallback while secure preserves plaintext on failure."""
    original = Profile(name="dev", server="https://old.example.com", api_key="old")
    config.add_profile(original)
    config.save()

    def unavailable(profile_id: str, credential: str, value: str) -> None:
        raise credentials.CredentialStoreUnavailable("unavailable")

    def unavailable_delete(profile_id: str, credential: str) -> None:
        pytest.fail("A never-written credential must not be deleted")

    monkeypatch.setattr(credentials, "_macos_set", unavailable)
    monkeypatch.setattr(credentials, "_macos_delete", unavailable_delete)
    profile = Profile(
        name="dev",
        server="https://new.example.com",
        api_key="new" if auth_mode == "api-key" else "",
        auth_mode=auth_mode,
        credential_store="os",
        pkce_credentials=(
            {"access-token": "new-token", "refresh-token": None, "access-expires-at": None}
            if auth_mode == "pkce"
            else {}
        ),
    )
    if operation == "login":
        warnings = save_profile_credentials(config, profile)
        assert len(warnings) == 1
        assert "storing this profile in the config file" in warnings[0]
        assert ProfileConfig.load().profiles["dev"].api_key == profile.api_key
        assert ProfileConfig.load().profiles["dev"].pkce_credentials == profile.pkce_credentials
        assert ProfileConfig.load().profiles["dev"].credential_store == "file"
    else:
        original.api_key = profile.api_key
        original.auth_mode = auth_mode
        original.pkce_credentials = profile.pkce_credentials
        config.save()
        with pytest.raises(ProfileCredentialError, match="Could not secure"):
            secure_profile_credentials(config, [original])
        assert ProfileConfig.load().profiles["dev"] == original
    saved = ProfileConfig.load()
    assert PENDING_DELETIONS_SETTING not in saved.settings
    delete_profile_with_credentials(saved, saved.profiles["dev"])
    assert "dev" not in ProfileConfig.load().profiles
    assert credential_store == {}


@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_secure_unavailable_later_write_cleans_only_earlier_entries(
    config: ProfileConfig,
    credential_store: dict[tuple[str, str], str],
    monkeypatch: pytest.MonkeyPatch,
    cleanup_fails: bool,
) -> None:
    """Unavailable writes do not hide earlier entries that still require cleanup."""
    selected = [
        Profile(name=name, server="https://example.com", api_key=name) for name in ("dev", "prod")
    ]
    for profile in selected:
        config.add_profile(profile)
    config.save()
    attempted: list[str] = []
    deleted: list[str] = []

    def stage(profile_id: str, credential: str, value: str) -> None:
        attempted.append(profile_id)
        if len(attempted) == 2:
            raise credentials.CredentialStoreUnavailable("unavailable")
        credential_store[(profile_id, credential)] = value

    def cleanup(profile_id: str, credential: str) -> None:
        deleted.append(profile_id)
        if cleanup_fails:
            raise credentials.CredentialStoreUnavailable("unavailable")
        credential_store.pop((profile_id, credential), None)

    monkeypatch.setattr(credentials, "_macos_set", stage)
    monkeypatch.setattr(credentials, "_macos_delete", cleanup)
    with pytest.raises(ProfileCredentialError, match="Could not secure"):
        secure_profile_credentials(config, selected)

    assert deleted == [attempted[0]]
    saved = ProfileConfig.load()
    assert saved.current_profile == "other"
    assert all(saved.profiles[profile.name] == profile for profile in selected)
    pending = saved.settings.get(PENDING_DELETIONS_SETTING, [])
    assert [record["id"] for record in pending] == ([attempted[0]] if cleanup_fails else [])


def test_pending_cleanup_preserves_active_profile_credential(
    config: ProfileConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stale deletion record cannot remove credentials still used by a profile."""
    profile = config.profiles["other"]
    record = {
        "id": profile.credential_id,
        "name": profile.name,
        "store": "os",
        "auth-mode": "api-key",
    }
    config.settings[PENDING_DELETIONS_SETTING] = [record]
    config.save()

    def delete(profile_id: str, store: str, name: str, auth_mode: str) -> None:
        pytest.fail("Cleanup must not delete an active credential")

    monkeypatch.setattr(credentials, "delete_profile_credentials", delete)
    with pytest.raises(credentials.CredentialStoreError, match="active profile"):
        finish_pending_profile_deletion(config, record)
    assert config.settings[PENDING_DELETIONS_SETTING] == [record]
