"""Profile credential replacement, deletion, and recoverable persistence."""

import json
from dataclasses import replace
from functools import wraps
from typing import Any, Callable, Concatenate, Optional, ParamSpec, TypeVar
from uuid import uuid4

from . import credentials
from .credentials import (
    CredentialStoreError,
    CredentialStoreUnavailable,
    set_credential,
)
from .profiles import Profile, ProfileConfig

PENDING_DELETIONS_SETTING = "pending-credential-deletions"
_Parameters = ParamSpec("_Parameters")
_Result = TypeVar("_Result")


def _credential_transaction(
    operation: Callable[Concatenate[ProfileConfig, _Parameters], _Result],
) -> Callable[Concatenate[ProfileConfig, _Parameters], _Result]:
    @wraps(operation)
    def locked(
        config: ProfileConfig, *args: _Parameters.args, **kwargs: _Parameters.kwargs
    ) -> _Result:
        with config.transaction():
            return operation(config, *args, **kwargs)

    return locked


@_credential_transaction
def finish_pending_profile_deletion(config: ProfileConfig, record: dict[str, str]) -> None:
    """Finish credential cleanup, retaining its record until removal is saved.

    Args:
        config: Configuration owning the pending cleanup records.
        record: Obsolete credential identity and storage metadata.

    Raises:
        CredentialStoreError: Cleanup references active or inaccessible credentials.
        RuntimeError: Completed cleanup could not be persisted.
    """
    if any(profile.credential_id == record["id"] for profile in config.profiles.values()):
        raise CredentialStoreError(
            "Pending cleanup references an active profile. Run 'slcli login' for that "
            "profile to replace its credential before retrying cleanup."
        )
    if record not in config.settings.get(PENDING_DELETIONS_SETTING, []):
        return
    credentials.delete_profile_credentials(
        record["id"], record["store"], record["name"], record["auth-mode"]
    )
    pending = config.settings[PENDING_DELETIONS_SETTING]
    pending.remove(record)
    if not pending:
        config.settings.pop(PENDING_DELETIONS_SETTING)
    try:
        config.save()
    except RuntimeError:
        config.settings.setdefault(PENDING_DELETIONS_SETTING, []).append(record)
        raise


@_credential_transaction
def retry_pending_profile_deletions(config: ProfileConfig, name: Optional[str] = None) -> list[str]:
    """Retry persisted removals after interrupted credential cleanup.

    Args:
        config: Configuration owning the pending cleanup records.
        name: Limit cleanup to this profile name, or retry all pending records.

    Returns:
        Profile names whose pending credential cleanup completed.

    Raises:
        CredentialStoreError: A credential could not be removed safely.
        RuntimeError: Completed cleanup could not be persisted.
    """
    completed = []
    for record in list(config.settings.get(PENDING_DELETIONS_SETTING, [])):
        if name is None or record["name"] == name:
            finish_pending_profile_deletion(config, record)
            completed.append(record["name"])
    return completed


@_credential_transaction
def delete_profile_with_credentials(config: ProfileConfig, profile: Profile) -> None:
    """Persist a recoverable profile deletion before removing its credentials.

    Args:
        config: Configuration owning the profile and pending cleanup.
        profile: Profile whose metadata and credentials should be removed.

    Raises:
        CredentialStoreError: Removal is persisted but credential cleanup is pending.
        RuntimeError: Profile removal or completed cleanup could not be persisted.
    """
    current = config.get_profile(profile.name)
    if current is None:
        return
    profile = current
    record = {
        "id": profile.credential_id,
        "name": profile.name,
        "store": profile.credential_store,
        "auth-mode": profile.auth_mode,
    }
    previous_current_profile = config.current_profile
    config.settings.setdefault(PENDING_DELETIONS_SETTING, []).append(record)
    config.delete_profile(profile.name)
    try:
        config.save()
    except RuntimeError:
        config.profiles[profile.name] = profile
        config.current_profile = previous_current_profile
        config.settings[PENDING_DELETIONS_SETTING].remove(record)
        if not config.settings.get(PENDING_DELETIONS_SETTING):
            config.settings.pop(PENDING_DELETIONS_SETTING)
        raise
    finish_pending_profile_deletion(config, record)


class ProfileCredentialError(RuntimeError):
    """A profile credential change could not be completed."""

    def __init__(self, message: str, warnings: Optional[list[str]] = None) -> None:
        """Keep nonfatal warnings available when persistence subsequently fails."""
        super().__init__(message)
        self.warnings = warnings or []


class _ProfileSaveError(RuntimeError):
    def __init__(
        self,
        error: RuntimeError,
        cleanup_failures: list[str],
        rollback_error: Optional[RuntimeError] = None,
    ) -> None:
        super().__init__(str(error))
        self.error = error
        self.cleanup_failures = cleanup_failures
        self.rollback_error = rollback_error


def _deletion_record(profile: Profile) -> dict[str, str]:
    return {
        "id": profile.credential_id,
        "name": profile.name,
        "store": "os",
        "auth-mode": profile.auth_mode,
    }


def _remove_staged_credentials(
    config: ProfileConfig,
    staged: list[tuple[Profile, str]],
    persist_failures: bool = True,
) -> list[str]:
    from .credentials import delete_credential

    failures = []
    for profile, credential in staged:
        try:
            delete_credential(profile.credential_id, credential)
        except CredentialStoreError as exc:
            failures.append(f"{profile.credential_id}: {exc}")
            record = _deletion_record(profile)
            records = config.settings.setdefault(PENDING_DELETIONS_SETTING, [])
            if record not in records:
                records.append(record)
    if failures and persist_failures:
        try:
            config.save()
        except RuntimeError as exc:
            failures.append(f"Could not persist cleanup records: {exc}")
    return failures


def _finish_replacements(config: ProfileConfig, records: list[dict[str, str]]) -> list[str]:
    warnings = []
    for record in records:
        try:
            finish_pending_profile_deletion(config, record)
        except (CredentialStoreError, RuntimeError) as exc:
            warnings.append(
                f"Could not remove replaced credentials: {exc}. "
                "Retry cleanup with 'slcli config cleanup'."
            )
    return warnings


def _persist_replacements(
    config: ProfileConfig,
    replacements: dict[str, Profile],
    staged: list[tuple[Profile, str]],
    current_profile: Optional[str],
) -> list[str]:
    originals = {name: config.get_profile(name) for name in replacements}
    previous_current = config.current_profile
    replacement_records = []
    for name, profile in replacements.items():
        original = originals[name]
        if original and original.credential_store == "os":
            record = _deletion_record(original)
            records = config.settings.setdefault(PENDING_DELETIONS_SETTING, [])
            if record not in records:
                records.append(record)
                replacement_records.append(record)
        config.profiles[name] = profile
    config.current_profile = current_profile
    try:
        config.save()
    except RuntimeError as exc:
        for name, original in originals.items():
            if original is None:
                config.profiles.pop(name, None)
            else:
                config.profiles[name] = original
        config.current_profile = previous_current
        for record in replacement_records:
            config.settings[PENDING_DELETIONS_SETTING].remove(record)
        if not config.settings.get(PENDING_DELETIONS_SETTING):
            config.settings.pop(PENDING_DELETIONS_SETTING, None)
        failures = _remove_staged_credentials(config, staged, persist_failures=False)
        rollback_error = None
        try:
            config.save()
        except RuntimeError as rollback_exc:
            rollback_error = rollback_exc
        raise _ProfileSaveError(exc, failures, rollback_error) from exc
    return _finish_replacements(config, replacement_records)


@_credential_transaction
def save_profile_credentials(
    config: ProfileConfig, profile: Profile, set_current: bool = False
) -> list[str]:
    """Stage credentials and persist a new or replacement login profile.

    Args:
        config: Configuration owning the profile and pending cleanup.
        profile: New profile containing the API key or PKCE bundle to store.
        set_current: Whether to select this profile after persistence.

    Returns:
        Nonfatal file-fallback or credential-cleanup warnings.

    Raises:
        ProfileCredentialError: Credential staging or profile persistence failed.
    """
    from .pkce import PkceError, save_pkce_credentials

    previous = config.get_profile(profile.name)
    if previous:
        profile.credential_id = (
            str(uuid4())
            if previous.credential_store == "os" or profile.credential_store == "os"
            else previous.credential_id
        )
    warnings: list[str] = []
    staging_cleanup_failures: list[str] = []
    staged: list[tuple[Profile, str]] = []
    if profile.credential_store == "os":
        credential = "pkce" if profile.auth_mode == "pkce" else "api-key"
        staged.append((replace(profile), credential))
        try:
            if profile.auth_mode == "pkce" and profile.pkce_credentials:
                bundle = profile.pkce_credentials
                save_pkce_credentials(
                    profile.credential_id,
                    bundle["access-token"],
                    bundle["refresh-token"],
                    bundle["access-expires-at"],
                    "os",
                )
            elif profile.auth_mode == "api-key":
                set_credential(profile.credential_id, "api-key", profile.api_key, "os")
        except Exception as exc:
            if isinstance(exc, CredentialStoreUnavailable) or (
                isinstance(exc, PkceError) and isinstance(exc.__cause__, CredentialStoreUnavailable)
            ):
                staged.pop()
            failures = _remove_staged_credentials(config, staged, persist_failures=False)
            staging_cleanup_failures = failures
            staged.clear()
            if not (
                isinstance(exc, CredentialStoreError)
                or (isinstance(exc, PkceError) and isinstance(exc.__cause__, CredentialStoreError))
            ):
                if failures:
                    try:
                        config.save()
                    except RuntimeError as save_exc:
                        failures.append(f"Could not persist cleanup records: {save_exc}")
                raise ProfileCredentialError(
                    f"Could not store credentials in the OS store: {exc}."
                    + (
                        f" Could not remove staged credentials: {', '.join(failures)}."
                        if failures
                        else ""
                    )
                ) from exc
            profile.credential_store = "file"
            profile.credential_id = str(uuid4())
            warnings.append(
                f"OS credential store unavailable ({exc}); "
                "storing this profile in the config file."
            )
            if failures:
                warnings.append(
                    f"Could not remove staged credentials: {', '.join(failures)}. "
                    "Retry cleanup with 'slcli config cleanup'."
                )
        else:
            profile.api_key = ""
            profile.pkce_credentials = {}
    try:
        warnings.extend(
            _persist_replacements(
                config,
                {profile.name: profile},
                staged,
                (
                    profile.name
                    if set_current or not config.current_profile
                    else config.current_profile
                ),
            )
        )
    except _ProfileSaveError as exc:
        cleanup_failures = [*staging_cleanup_failures, *exc.cleanup_failures]
        if exc.rollback_error:
            if staged:
                message = (
                    f"Could not save the profile or restore the previous config: "
                    f"{exc.error}; {exc.rollback_error}. Credential ID: {profile.credential_id}."
                )
            else:
                message = (
                    f"Could not save the profile: {exc.error}. Could not restore previous profile: "
                    f"{exc.rollback_error}. Credential ID: {profile.credential_id}."
                )
            if cleanup_failures:
                message += (
                    f" Could not remove staged credentials: {', '.join(cleanup_failures)}. "
                    "Retry cleanup with 'slcli config cleanup'."
                )
        else:
            message = f"Could not save the profile: {exc.error}. The previous profile was restored."
            if cleanup_failures:
                message = (
                    f"Could not save the profile: {exc.error}. The previous profile was "
                    "restored, but staged credentials could not be removed: "
                    f"{', '.join(cleanup_failures)}. Retry cleanup with 'slcli config cleanup'."
                )
        raise ProfileCredentialError(message, warnings) from exc
    if (
        previous
        and previous.credential_store != "os"
        and previous.auth_mode == "pkce"
        and profile.auth_mode == "api-key"
    ):
        from .credentials import delete_legacy_pkce_credentials

        try:
            delete_legacy_pkce_credentials(profile.name, profile.credential_store)
        except CredentialStoreError as exc:
            warnings.append(f"Could not remove obsolete PKCE credentials: {exc}")
    return warnings


@_credential_transaction
def secure_profile_credentials(
    config: ProfileConfig, profiles: list[Profile]
) -> tuple[list[str], list[str]]:
    """Move selected plaintext credentials to the OS store as one metadata update.

    Args:
        config: Configuration owning the selected profiles and pending cleanup.
        profiles: Profiles whose plaintext credentials should be secured.

    Returns:
        Sorted secured profile names and nonfatal cleanup warnings.

    Raises:
        ProfileCredentialError: Staging, verification, or metadata persistence failed.
    """
    pending: list[tuple[Profile, str, str]] = []
    for requested in profiles:
        profile = config.get_profile(requested.name)
        if profile is None:
            continue
        if profile.api_key:
            pending.append((profile, "api-key", profile.api_key))
        if profile.pkce_credentials:
            pending.append((profile, "pkce", json.dumps(profile.pkce_credentials)))
    if not pending:
        return [], []

    originals = {profile.name: profile for profile, _, _ in pending}
    replacements = {
        name: replace(original, credential_id=str(uuid4()), credential_store="os")
        for name, original in originals.items()
    }
    # A failed write can leave a partial credential behind.
    added_credentials_to_roll_back: list[tuple[Profile, str]] = []
    try:
        for original, credential, value in pending:
            profile = replacements[original.name]
            added_credentials_to_roll_back.append((profile, credential))
            try:
                set_credential(profile.credential_id, credential, value, "os")
            except CredentialStoreUnavailable:
                added_credentials_to_roll_back.pop()
                raise
            _verify_fetched_credential(profile.credential_id, credential, value)
    except CredentialStoreError as exc:
        failures = _remove_staged_credentials(config, added_credentials_to_roll_back)
        raise ProfileCredentialError(
            f"Could not secure profile credentials: {exc}. "
            + (f"Could not remove staged credentials: {', '.join(failures)}." if failures else "")
        ) from exc

    for profile in replacements.values():
        profile.api_key = ""
        profile.pkce_credentials = {}
    try:
        warnings = _persist_replacements(
            config, replacements, added_credentials_to_roll_back, config.current_profile
        )
    except _ProfileSaveError as exc:
        raise ProfileCredentialError(
            f"Could not save secured profiles: {exc.error}. "
            + (
                f"Could not remove staged credentials: {', '.join(exc.cleanup_failures)}."
                if exc.cleanup_failures
                else ""
            )
            + (
                f" Could not restore previous config: {exc.rollback_error}."
                if exc.rollback_error
                else ""
            )
        ) from exc
    return sorted(replacements), warnings


def _verify_fetched_credential(profile_id: str, credential: str, expected_value: str) -> None:
    stored: Any = credentials.get_credential(profile_id, credential, "os")
    expected: Any = expected_value
    if credential == "pkce" and stored is not None:
        try:
            stored = json.loads(stored)
            expected = _parse_profile_pkce_credential(expected_value)
        except json.JSONDecodeError as exc:
            raise CredentialStoreError("Could not verify the stored credential.") from exc

    if stored != expected:
        raise CredentialStoreError("Could not verify the stored credential.")


def _parse_profile_pkce_credential(profile_pkce: str) -> dict[str, Any]:
    parsed = json.loads(profile_pkce)
    if credentials.platform.system() == "Windows":
        parsed = {
            field: field_value for field, field_value in parsed.items() if field_value is not None
        }
    return parsed
