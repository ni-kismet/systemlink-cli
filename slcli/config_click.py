"""CLI commands for managing slcli configuration and profiles."""

import getpass
import json
import os
import re
import ssl
import sys
from pathlib import Path
from typing import Any, NoReturn, Optional
from urllib.parse import urlparse

import click
import questionary

from .cli_utils import validate_confirmation
from .credentials import (
    CredentialStoreError,
    describe_credential_store,
    get_credential,
)
from .platform import (
    PLATFORM_SLE,
    PLATFORM_SLS,
    check_service_status,
    check_web_server_auth,
)
from .profiles import Profile, ProfileConfig, check_config_file_permissions
from .rich_output import render_table
from .ssl_trust import (
    STRICT_X509_HELP,
    NonStrictX509Bundle,
    get_managed_trust_path,
    get_managed_trust_records,
    get_ssl_server_origin,
    inspect_server_certificate,
    load_ca_certificate,
    remove_managed_trust,
    requires_relaxed_x509,
    save_managed_certificate,
)
from .table_utils import output_formatted_list
from .utils import ExitCodes, build_ssl_verify, get_base_url_resolution

API_KEY_LENGTH = 42
API_KEY_PATTERN = re.compile(rf"^[A-Za-z0-9_-]{{{API_KEY_LENGTH}}}$")
ENV_OVERRIDE_FIELDS = (
    ("API URL", ("SLCLI_API_URL",)),
    ("API Key", ("SLCLI_API_KEY",)),
    ("Web URL", ("SLCLI_WEB_URL",)),
)


def _exit_with_validation_error(message: str, exit_code: int = ExitCodes.INVALID_INPUT) -> NoReturn:
    """Exit the command with a consistent validation message."""
    click.echo(f"✗ {message}", err=True)
    sys.exit(exit_code)


def _normalize_profile_name(profile: str) -> str:
    """Normalize and validate a profile name."""
    normalized = profile.strip()
    if not normalized:
        _exit_with_validation_error("Profile name cannot be empty.")
    return normalized


def _normalize_base_url(raw_url: str, label: str) -> str:
    """Normalize and validate a SystemLink base URL."""
    normalized = raw_url.strip()
    if not normalized:
        _exit_with_validation_error(f"{label} cannot be empty.")

    if "://" not in normalized:
        click.echo(f"⚠️  Warning: Adding HTTPS protocol to {label.lower()}.")
        normalized = f"https://{normalized}"

    parsed = urlparse(normalized)
    if parsed.scheme not in ("http", "https"):
        _exit_with_validation_error(f"{label} must use HTTP or HTTPS.")
    if not parsed.hostname:
        _exit_with_validation_error(f"{label} must include a valid host name.")
    if parsed.path and parsed.path.strip("/"):
        _exit_with_validation_error(
            f"{label} must be a base URL without a path, query string, or fragment."
        )
    if parsed.params or parsed.query or parsed.fragment:
        _exit_with_validation_error(
            f"{label} must be a base URL without a path, query string, or fragment."
        )

    return normalized.rstrip("/")


def _get_active_env_overrides() -> list[str]:
    """Return config fields currently overridden by environment variables."""
    active_overrides: list[str] = []
    for label, env_names in ENV_OVERRIDE_FIELDS:
        if any(os.environ.get(env_name) for env_name in env_names):
            active_overrides.append(label)
    return active_overrides


def _normalize_api_key(api_key: str) -> str:
    """Normalize and validate an API key before probing the server."""
    normalized = api_key.strip()
    if not normalized:
        _exit_with_validation_error("API key cannot be empty.")
    if any(character.isspace() for character in normalized):
        _exit_with_validation_error("API key must not contain spaces or line breaks.")
    if not API_KEY_PATTERN.fullmatch(normalized):
        _exit_with_validation_error(
            f"API key must be a {API_KEY_LENGTH}-character URL-safe token containing only "
            "letters, digits, '-' and '_'."
        )
    return normalized


def _all_service_probes_unauthorized(services: dict[str, str]) -> bool:
    """Return True only when every recorded service probe failed with authorization."""
    return bool(services) and all(status == "unauthorized" for status in services.values())


def _any_service_probes_unauthorized(services: dict[str, str]) -> bool:
    """Return True if any recorded service probe failed with authorization."""
    return bool(services) and any(status == "unauthorized" for status in services.values())


def _normalize_fingerprint(fingerprint: str) -> str:
    """Normalize a SHA-256 certificate fingerprint supplied by a user."""
    normalized = fingerprint.replace(":", "").replace(" ", "").strip().upper()
    if len(normalized) != 64 or any(
        character not in "0123456789ABCDEF" for character in normalized
    ):
        _exit_with_validation_error("Certificate fingerprint must be a 64-character SHA-256 value.")
    return normalized


def _show_certificate_details(certificate: dict[str, Any], err: bool = False) -> None:
    """Display certificate identity and validity details."""
    click.echo(f"  Server: {certificate.get('origin', 'unknown')}", err=err)
    click.echo(f"  Subject: {certificate.get('subject', 'unknown')}", err=err)
    click.echo(f"  Issuer: {certificate.get('issuer', 'unknown')}", err=err)
    click.echo(f"  SHA-256: {certificate.get('fingerprint', 'unknown')}", err=err)
    click.echo(f"  Self-signed: {'yes' if certificate.get('self-signed') else 'no'}", err=err)
    click.echo(
        f"  Valid: {certificate.get('not-before', 'unknown')} to "
        f"{certificate.get('not-after', 'unknown')}",
        err=err,
    )


def _show_certificate_warning(certificate: dict[str, Any]) -> None:
    """Display the identity of a certificate before it is trusted."""
    click.echo("\n⚠️  TLS certificate verification failed.", err=True)
    _show_certificate_details(certificate, err=True)


def _trust_certificate_if_requested(
    url: str,
    credential: str,
    status: dict[str, Any],
    trust_fingerprint: Optional[str],
    auth_scheme: str = "api-key",
    x509_strict: bool = True,
) -> tuple[dict[str, Any], bool]:
    """Prompt for or apply certificate trust after a verification failure.

    Returns:
        The verified service status and the strict X.509 setting to save.
    """
    certificate_details = status.get("certificate")
    if not isinstance(certificate_details, dict):
        _exit_with_validation_error(
            "TLS certificate verification failed, but the server certificate could not be "
            "inspected. Profile was not saved.",
            ExitCodes.NETWORK_ERROR,
        )

    _show_certificate_warning(certificate_details)
    expected_fingerprint = _normalize_fingerprint(trust_fingerprint) if trust_fingerprint else None
    actual_fingerprint = str(certificate_details.get("fingerprint", "")).upper()
    if expected_fingerprint:
        if expected_fingerprint != actual_fingerprint:
            _exit_with_validation_error(
                "The server certificate fingerprint does not match --trust-fingerprint. "
                "Profile was not saved.",
                ExitCodes.INVALID_INPUT,
            )
    elif not click.confirm("Trust this certificate for this server?", default=False):
        _exit_with_validation_error("Certificate was not trusted. Profile was not saved.")

    try:
        certificate = inspect_server_certificate(url)
    except (OSError, ValueError, ssl.SSLError) as exc:
        _exit_with_validation_error(
            f"Could not inspect the server certificate: {exc}. Profile was not saved.",
            ExitCodes.NETWORK_ERROR,
        )

    if certificate.fingerprint != actual_fingerprint:
        _exit_with_validation_error(
            "The server certificate changed during approval. Profile was not saved.",
            ExitCodes.NETWORK_ERROR,
        )

    try:
        trusted_path = save_managed_certificate(certificate)
    except OSError as exc:
        _exit_with_validation_error(
            f"Could not save the trusted certificate: {exc}. Profile was not saved.",
            ExitCodes.GENERAL_ERROR,
        )

    # Diagnose strict X.509 failures with credential-free handshakes before retrying.
    if x509_strict and requires_relaxed_x509(url, str(trusted_path)):
        click.echo(
            "\n⚠️  The trusted certificate fails Python's strict X.509 checks "
            "(common with SystemLink Server generated certificates).\n"
            "   Disabling only those checks keeps certificate trust, hostname, and "
            "validity verification for this profile's servers.",
            err=True,
        )
        if trust_fingerprint or not click.confirm(
            "Disable strict X.509 checks for this profile?", default=False
        ):
            remove_managed_trust(url)
            _exit_with_validation_error(
                "Profile was not saved. Retry with --no-strict-x509 to allow this certificate.",
                ExitCodes.NETWORK_ERROR,
            )
        x509_strict = False

    try:
        # Retry against exactly the certificate the user just approved.
        trusted_ssl_verify = (
            str(trusted_path) if x509_strict else NonStrictX509Bundle(str(trusted_path))
        )
        if auth_scheme == "bearer":
            retry_status = check_web_server_auth(
                url, credential, auth_scheme=auth_scheme, ssl_verify=trusted_ssl_verify
            )
        else:
            retry_status = check_service_status(
                url, credential, auth_scheme=auth_scheme, ssl_verify=trusted_ssl_verify
            )
    except (OSError, ValueError) as exc:
        remove_managed_trust(url)
        _exit_with_validation_error(
            f"Could not verify the trusted certificate: {exc}. Profile was not saved.",
            ExitCodes.GENERAL_ERROR,
        )

    if not retry_status.get("server_reachable") or retry_status.get("certificate_error"):
        remove_managed_trust(url)
        _exit_with_validation_error(
            "The server could not be verified after trusting its certificate. "
            "Profile was not saved.",
            ExitCodes.NETWORK_ERROR,
        )

    click.echo("  Certificate: ✓ Trusted for this server")
    if not x509_strict:
        click.echo("  Strict X.509 checks: disabled for this profile's servers")
    return retry_status, x509_strict


def _add_profile_impl(
    profile_name: Optional[str],
    url: Optional[str],
    api_key: Optional[str],
    web_url: Optional[str],
    workspace: Optional[str],
    set_current: bool,
    readonly: bool,
    trust_fingerprint: Optional[str] = None,
    auth_mode: str = "api-key",
    client_id: Optional[str] = None,
    scopes: tuple[str, ...] = (),
    callback_port: Optional[int] = None,
    credential_store: str = "os",
    ssl_verify: bool = True,
    x509_strict: bool = True,
) -> None:
    """Shared implementation for add-profile and login commands.

    This function contains the common logic for both the config add-profile
    and login commands. Both commands invoke this function with the same parameters.

    Args:
        profile_name: Profile name (default: 'default')
        url: SystemLink API URL
        api_key: SystemLink API key
        web_url: SystemLink Web UI base URL
        workspace: Default workspace for this profile
        set_current: Whether to set as the current profile
        readonly: Whether to enable readonly mode
        trust_fingerprint: Optional SHA-256 fingerprint for non-interactive trust approval
        auth_mode: Authentication flow to use
        client_id: Public OAuth client ID for the PKCE login
        scopes: OAuth scopes for the PKCE login
        callback_port: Optional loopback callback port; zero selects an ephemeral port
        credential_store: Store for profile API keys and PKCE credentials
        ssl_verify: Whether to verify TLS certificates for this profile's hosts
        x509_strict: Whether CA bundle verification for this profile's hosts
            applies strict X.509 checks
    """
    # Get profile name
    if not profile_name:
        profile_name = click.prompt("Profile name", default="default")
    assert isinstance(profile_name, str)
    profile_name = _normalize_profile_name(profile_name)

    # Get URL - either from flag or prompt
    if not url:
        click.echo("Example: https://api.my-systemlink.com")
        url = click.prompt("Enter your SystemLink API URL")
    assert isinstance(url, str)
    url = _normalize_base_url(url, "SystemLink API URL")

    if auth_mode == "api-key":
        # Get API key - either from flag or prompt
        if not api_key:
            api_key = getpass.getpass("Enter your SystemLink API key: ")
        assert isinstance(api_key, str)
        api_key = _normalize_api_key(api_key)
    elif auth_mode == "pkce":
        if api_key:
            _exit_with_validation_error(
                "--api-key cannot be combined with --auth pkce. "
                "Use --auth api-key for the API-key login flow."
            )
    else:
        _exit_with_validation_error(f"Unsupported authentication flow: {auth_mode}")

    # Normalize and validate web_url (prompt if not provided)
    if not web_url:
        click.echo("Example: https://my-systemlink.com")
        web_url = click.prompt("Enter your SystemLink Web UI URL")
    assert isinstance(web_url, str)
    web_url = _normalize_base_url(web_url, "SystemLink Web UI URL")

    pkce_result: Any = None
    pkce_scopes = list(scopes) if scopes else ["openid", "profile", "email", "offline_access"]
    if auth_mode == "pkce":
        certificate_status = check_web_server_auth(
            web_url,
            "",
            auth_scheme="bearer",
            ssl_verify=build_ssl_verify(web_url, enabled=ssl_verify, strict_x509=x509_strict),
        )
        if certificate_status.get("certificate_error") and not certificate_status.get(
            "server_reachable"
        ):
            _, x509_strict = _trust_certificate_if_requested(
                web_url,
                "",
                certificate_status,
                trust_fingerprint,
                auth_scheme="bearer",
                x509_strict=x509_strict,
            )
        if not client_id:
            client_id = click.prompt("PKCE client ID")
        assert isinstance(client_id, str)
        client_id = client_id.strip()
        if not client_id:
            _exit_with_validation_error("PKCE client ID cannot be empty.")

        from .pkce import PkceError, perform_pkce_login

        click.echo("Opening the SystemLink Web UI for authentication...")
        try:
            if callback_port is None:
                pkce_result = perform_pkce_login(
                    web_url,
                    client_id,
                    pkce_scopes,
                    ssl_verify=build_ssl_verify(
                        web_url, enabled=ssl_verify, strict_x509=x509_strict
                    ),
                )
            else:
                pkce_result = perform_pkce_login(
                    web_url,
                    client_id,
                    pkce_scopes,
                    callback_port=callback_port,
                    ssl_verify=build_ssl_verify(
                        web_url, enabled=ssl_verify, strict_x509=x509_strict
                    ),
                )
        except PkceError as exc:
            _exit_with_validation_error(f"PKCE login failed: {exc}")
        api_key = pkce_result.access_token

    assert isinstance(api_key, str)

    # Validate PKCE against the Web Server identity route; API-key login retains API probes.
    click.echo("Checking server connectivity and services...")
    if auth_mode == "pkce":
        status = check_web_server_auth(
            web_url,
            api_key,
            auth_scheme="bearer",
            ssl_verify=build_ssl_verify(web_url, enabled=ssl_verify, strict_x509=x509_strict),
        )
    else:
        status = check_service_status(
            url,
            api_key,
            ssl_verify=build_ssl_verify(url, enabled=ssl_verify, strict_x509=x509_strict),
        )

    if status.get("certificate_error") and not status.get("server_reachable"):
        validation_url = web_url if auth_mode == "pkce" else url
        status, x509_strict = _trust_certificate_if_requested(
            validation_url,
            api_key,
            status,
            trust_fingerprint,
            auth_scheme="bearer" if auth_mode == "pkce" else "api-key",
            x509_strict=x509_strict,
        )

    platform = status["platform"]
    if auth_mode == "pkce":
        platform_status = check_service_status(
            web_url,
            api_key,
            auth_scheme="bearer",
            ssl_verify=build_ssl_verify(web_url, enabled=ssl_verify, strict_x509=x509_strict),
        )
        detected_platform = platform_status.get("platform")
        if detected_platform in (PLATFORM_SLE, PLATFORM_SLS):
            platform = detected_platform
    services = status.get("services", {})

    if not status["server_reachable"]:
        _exit_with_validation_error(
            "Could not connect to the SystemLink server. Verify the URL and network access. "
            "Profile was not saved.",
            ExitCodes.NETWORK_ERROR,
        )

    if status["auth_valid"] is False and (
        _all_service_probes_unauthorized(services)
        or (_any_service_probes_unauthorized(services) and platform == PLATFORM_SLS)
    ):
        auth_failure_message = (
            "PKCE bearer token validation failed. The server responded, but the token was not authorized. "
            if auth_mode == "pkce"
            else "API key validation failed. The server responded, but the key was not authorized. "
        )
        _exit_with_validation_error(
            auth_failure_message + "Profile was not saved.",
            ExitCodes.PERMISSION_DENIED,
        )

    if status["auth_valid"] is not True:
        verification_message = (
            "Connected to the server, but profile verification was inconclusive. Check the "
            "Web UI URL, bearer token, and service availability. Profile was not saved."
            if auth_mode == "pkce"
            else "Connected to the server, but profile verification was inconclusive. Check the "
            "API URL, API key, and service availability. Profile was not saved."
        )
        _exit_with_validation_error(
            verification_message,
            ExitCodes.GENERAL_ERROR,
        )

    click.echo("  Connection: ✓ Verified")
    if platform == PLATFORM_SLE:
        click.echo("  Platform: SystemLink Enterprise (Cloud)")
    elif platform == PLATFORM_SLS:
        click.echo("  Platform: SystemLink Server (On-Premises)")
    else:
        click.echo("  Platform: Unknown (will attempt all features)")

    if auth_mode == "pkce":
        click.echo("  PKCE bearer token:  ✓ Authorized")
    else:
        click.echo("  API key:  ✓ Authorized")

    if status.get("file_query_endpoint") == "query-files":
        click.echo("  File query: query-files")
    elif status.get("elasticsearch_available") is False:
        click.echo("  File query: query-files-linq (Elasticsearch unavailable)")
        click.echo(
            "      'slcli file list' will fall back automatically; 'slcli file query' requires search-files."
        )

    problem_services = [
        name for name, svc_status in services.items() if svc_status == "unauthorized"
    ]
    for svc_name in problem_services:
        click.echo(f"  ⚠️  {svc_name}: unauthorized", err=True)

    # Get default workspace (optional)
    if workspace is None:
        workspace_input = click.prompt(
            "Default workspace (optional, press Enter to skip)", default="", show_default=False
        )
        workspace = workspace_input if workspace_input else None

    # Create profile
    cfg = ProfileConfig.load()
    new_profile = Profile(
        name=profile_name,
        server=url,
        api_key=api_key or "",
        web_url=web_url,
        platform=platform,
        workspace=workspace,
        readonly=readonly,
        auth_mode=auth_mode,
        pkce_client_id=client_id if auth_mode == "pkce" else None,
        pkce_scopes=pkce_scopes if auth_mode == "pkce" else None,
        ssl_verify=ssl_verify,
        x509_strict=x509_strict,
        credential_store=credential_store,
    )
    if auth_mode == "pkce" and pkce_result is not None:
        new_profile.pkce_credentials = {
            "access-token": pkce_result.access_token,
            "refresh-token": pkce_result.refresh_token,
            "access-expires-at": pkce_result.expires_at,
        }

    from .profile_credentials import ProfileCredentialError, save_profile_credentials

    try:
        warnings = save_profile_credentials(cfg, new_profile, set_current=set_current)
    except ProfileCredentialError as exc:
        for warning in exc.warnings:
            click.echo(f"⚠️  {warning}", err=True)
        _exit_with_validation_error(str(exc), ExitCodes.GENERAL_ERROR)
    for warning in warnings:
        click.echo(f"⚠️  {warning}", err=True)

    click.echo(f"\n✓ Profile '{profile_name}' saved successfully.")
    click.echo(f"  Server: {url}")
    click.echo(f"  Web URL: {web_url}")
    if workspace:
        click.echo(f"  Default workspace: {workspace}")
    if readonly:
        click.echo(f"  Readonly mode: enabled (mutation operations disabled)")
    if not ssl_verify:
        click.echo("  TLS verification: disabled for this profile's servers")
    elif not x509_strict:
        click.echo("  Strict X.509 checks: disabled for this profile's servers")
    if set_current:
        click.echo(f"  Set as current profile: yes")
    click.echo(f"\nConfig file: {ProfileConfig.get_config_path()}")


def _get_profile_secret(profile: Profile, credential: str) -> Optional[str]:
    """Read a profile secret only for an explicit secret-display operation."""
    try:
        return get_credential(profile.credential_id, credential, profile.credential_store)
    except CredentialStoreError as exc:
        raise click.ClickException(str(exc)) from exc


def register_config_commands(cli: Any) -> None:
    """Register the 'config' command group and its subcommands."""

    @cli.group()
    def config() -> None:
        """Manage slcli settings and profiles.

        Profiles allow you to configure multiple SystemLink environments
        (dev, test, prod) and switch between them easily.
        """
        pass

    @config.command(name="list")
    @click.option(
        "--format",
        "-f",
        type=click.Choice(["table", "json"]),
        default="table",
        help="Output format",
    )
    @click.option(
        "--take",
        "-t",
        type=click.IntRange(min=1),
        default=25,
        show_default=True,
        help="Maximum number of profiles to display per page",
    )
    def list_profiles(format: str, take: int) -> None:
        """List all configured profiles."""
        cfg = ProfileConfig.load()
        profiles = cfg.list_profiles()

        if format == "json":
            output = []
            for p in profiles:
                item = {
                    "name": p.name,
                    "server": p.server,
                    "auth-mode": p.auth_mode,
                    "current": p.name == cfg.current_profile,
                }
                if p.web_url:
                    item["web-url"] = p.web_url
                if p.platform:
                    item["platform"] = p.platform
                if p.workspace:
                    item["workspace"] = p.workspace
                if p.readonly:
                    item["readonly"] = p.readonly
                output.append(item)
            click.echo(json.dumps(output, indent=2))
            return

        if not profiles:
            click.echo("No profiles configured.")
            click.echo("\nRun 'slcli login --profile <name>' to create a profile.")
            return

        # Check for permission warning
        warning = check_config_file_permissions()
        if warning:
            click.echo(f"⚠️  {warning}\n", err=True)

        # Convert Profile objects to dictionaries for type compatibility
        from typing import Any, Dict, List

        table_items: List[Dict[str, Any]] = []
        for p in profiles:
            table_items.append(
                {
                    "name": p.name,
                    "server": p.server,
                    "workspace": p.workspace,
                    "readonly": p.readonly,
                    "is_current": p.name == cfg.current_profile,
                }
            )

        def format_row(profile_dict: Dict[str, Any]) -> List[str]:
            current = "*" if profile_dict.get("is_current") else ""
            # Truncate workspace if too long
            workspace = profile_dict.get("workspace") or "-"
            if profile_dict.get("workspace") and len(str(profile_dict["workspace"])) > 20:
                workspace = str(profile_dict["workspace"])[:17] + "..."
            # Truncate server URL if too long
            server = profile_dict["server"]
            if len(server) > 40:
                server = server[:37] + "..."
            readonly = "✓" if profile_dict.get("readonly") else ""
            return [current, profile_dict["name"], server, workspace, readonly]

        output_formatted_list(
            items=table_items,
            output_format="table",
            headers=["", "NAME", "SERVER", "WORKSPACE", "READONLY"],
            column_widths=[1, 15, 40, 20, 8],
            row_formatter_func=format_row,
            empty_message="No profiles configured.",
            total_label="profile(s)",
        )

    @config.command(name="current")
    def current_profile() -> None:
        """Show the current profile name."""
        cfg = ProfileConfig.load()

        if not cfg.current_profile:
            click.echo("No current profile set.", err=True)
            click.echo("Run 'slcli config use <name>' to set one.", err=True)
            sys.exit(ExitCodes.GENERAL_ERROR)

        click.echo(cfg.current_profile)

    @config.command(name="use")
    @click.argument("name")
    def use_profile(name: str) -> None:
        """Switch to a different profile."""
        with ProfileConfig().transaction() as cfg:
            if name not in cfg.profiles:
                click.echo(f"✗ Profile '{name}' not found.", err=True)
                if cfg.profiles:
                    click.echo(f"Available profiles: {', '.join(cfg.profiles.keys())}", err=True)
                sys.exit(ExitCodes.NOT_FOUND)

            cfg.set_current_profile(name)
            cfg.save()

        profile = cfg.get_profile(name)
        click.echo(f"✓ Switched to profile '{name}'")
        if profile:
            click.echo(f"  Server: {profile.server}")
            if profile.workspace:
                click.echo(f"  Default workspace: {profile.workspace}")

    @config.command(name="view")
    @click.option(
        "--format",
        "-f",
        type=click.Choice(["table", "json"]),
        default="table",
        help="Output format",
    )
    @click.option(
        "--show-secrets",
        is_flag=True,
        help="Show API keys in output (use with caution)",
    )
    def view(format: str, show_secrets: bool) -> None:
        """View the stored configuration file values."""
        cfg = ProfileConfig.load()
        env_overrides = _get_active_env_overrides()

        if format == "json":
            data: dict = {}
            if cfg.current_profile:
                data["current-profile"] = cfg.current_profile
            if cfg.profiles:
                # Mask API keys unless --show-secrets is specified
                data["profiles"] = {}
                for name, profile in cfg.profiles.items():
                    profile_dict = profile.to_dict()
                    if profile.auth_mode == "pkce":
                        if show_secrets:
                            try:
                                pkce_credentials = json.loads(
                                    _get_profile_secret(profile, "pkce") or "{}"
                                )
                            except json.JSONDecodeError:
                                _exit_with_validation_error(
                                    f"Stored PKCE credentials for profile '{name}' are invalid. "
                                    f"Run 'slcli login --profile {name}' to authenticate again.",
                                    ExitCodes.GENERAL_ERROR,
                                )
                            if not isinstance(pkce_credentials, dict):
                                _exit_with_validation_error(
                                    f"Stored PKCE credentials for profile '{name}' are invalid. "
                                    f"Run 'slcli login --profile {name}' to authenticate again.",
                                    ExitCodes.GENERAL_ERROR,
                                )
                            profile_dict["pkce-credentials"] = pkce_credentials
                        else:
                            profile_dict["pkce-credentials"] = (
                                f"stored in {describe_credential_store(profile.credential_store)}"
                            )
                    elif profile.credential_store == "os" and not profile.api_key:
                        if show_secrets:
                            profile_dict["api-key"] = _get_profile_secret(profile, "api-key")
                        else:
                            profile_dict["api-key"] = (
                                f"stored in {describe_credential_store(profile.credential_store)}"
                            )
                    elif not show_secrets and "api-key" in profile_dict:
                        key = profile_dict["api-key"]
                        profile_dict["api-key"] = "****" + key[-4:] if len(key) >= 4 else "****"
                    data["profiles"][name] = profile_dict
            if cfg.settings:
                data.update(cfg.settings)
            if env_overrides:
                data["env-overrides"] = env_overrides
            click.echo(json.dumps(data, indent=2))
            return

        rows = [
            ["Current Profile", cfg.current_profile or "(none)"],
            ["Config File", str(ProfileConfig.get_config_path())],
        ]

        if cfg.current_profile and cfg.current_profile in cfg.profiles:
            profile = cfg.profiles[cfg.current_profile]
            rows.append(["Server", profile.server])

            if profile.web_url:
                rows.append(["Web URL", profile.web_url])

            if profile.platform:
                rows.append(["Platform", profile.platform or "Unknown"])

            if profile.auth_mode == "pkce":
                rows.append(
                    [
                        "Authentication",
                        f"PKCE (bearer token in {describe_credential_store(profile.credential_store)})",
                    ]
                )
                if show_secrets:
                    rows.append(["PKCE Credentials", _get_profile_secret(profile, "pkce") or ""])
            else:
                if profile.credential_store == "os" and not profile.api_key:
                    if show_secrets:
                        api_key_display = _get_profile_secret(profile, "api-key") or ""
                    else:
                        api_key_display = (
                            f"stored in {describe_credential_store(profile.credential_store)}"
                        )
                elif show_secrets:
                    api_key_display = profile.api_key
                else:
                    api_key_display = (
                        "****" + profile.api_key[-4:] if len(profile.api_key) >= 4 else "****"
                    )
                rows.append(["API Key", api_key_display])

            if profile.workspace:
                rows.append(["Workspace", profile.workspace])

            if profile.readonly:
                rows.append(["Readonly", "enabled"])

        click.echo("slcli Configuration:")
        render_table(
            headers=["SETTING", "VALUE"],
            column_widths=[18, 70],
            rows=rows,
            show_total=False,
        )

        if env_overrides:
            click.echo(
                f"\n⚠️  Environment overrides active ({', '.join(env_overrides)}). "
                "Run 'slcli info' for effective values.",
                err=True,
            )

        # Check for permission warning
        warning = check_config_file_permissions()
        if warning:
            click.echo(f"\n⚠️  {warning}", err=True)

    @config.group(name="trust")
    def trust() -> None:
        """Manage explicitly trusted server certificates."""
        pass

    @trust.command(name="show")
    @click.option("--url", help="HTTPS server URL (defaults to the active API URL)")
    @click.option(
        "--format",
        "output_format",
        "-f",
        type=click.Choice(["table", "json"]),
        default="table",
        show_default=True,
        help="Output format",
    )
    def show_server_certificate(url: Optional[str], output_format: str) -> None:
        """Inspect and display the current server certificate without trusting it."""
        server_url = url or get_base_url_resolution().value
        try:
            certificate = inspect_server_certificate(server_url)
        except (OSError, ValueError, ssl.SSLError) as exc:
            _exit_with_validation_error(
                f"Could not inspect the server certificate: {exc}.", ExitCodes.NETWORK_ERROR
            )

        certificate_details = certificate.to_dict()
        trusted_certificate = None
        try:
            trusted_path = get_managed_trust_path(certificate.origin)
            if trusted_path is not None:
                trusted_certificate = json.loads(
                    trusted_path.with_suffix(".json").read_text(encoding="utf-8")
                )
                trusted_certificate["origin"] = certificate.origin
                trusted_certificate.setdefault("trust-type", "leaf")
        except (OSError, ValueError) as exc:
            click.echo(f"Could not read managed certificate metadata: {exc}.", err=True)
            trusted_certificate = None
        if output_format == "json":
            certificate_details["trusted-certificate"] = trusted_certificate
            click.echo(json.dumps(certificate_details, indent=2))
            return

        click.echo(f"Server certificate for {certificate_details.get('origin', 'unknown')}")
        _show_certificate_details(certificate_details)
        if trusted_certificate:
            kind = "CA" if trusted_certificate.get("trust-type") == "ca" else "leaf"
            click.echo(f"\nTrusted {kind} certificate for this origin")
            _show_certificate_details(trusted_certificate)
        else:
            click.echo("\nNo managed trust certificate for this origin.")

    @trust.command(name="list")
    @click.option(
        "--format",
        "-f",
        "output_format",
        type=click.Choice(["table", "json"]),
        default="table",
        help="Output format",
    )
    def list_trusted_certificates(output_format: str) -> None:
        """List certificates trusted by slcli."""
        records = get_managed_trust_records()
        if output_format == "json":
            click.echo(json.dumps(records, indent=2))
            return
        if not records:
            click.echo("No managed server certificates.")
            return

        rows = [
            [
                str(record.get("origin", "")),
                str(record.get("fingerprint", "")),
                "CA" if record.get("trust-type") == "ca" else "leaf",
                "yes" if record.get("self-signed") else "no",
            ]
            for record in records
        ]
        render_table(
            headers=["SERVER", "SHA-256", "TRUST TYPE", "SELF-SIGNED"],
            column_widths=[40, 64, 10, 12],
            rows=rows,
            show_total=True,
            total_label="certificate(s)",
        )

    @trust.command(name="add")
    @click.option("--url", help="HTTPS server URL (defaults to the active API URL)")
    @click.option(
        "--certificate",
        type=click.Path(exists=True, dir_okay=False, path_type=Path),
        help="Import one public CA certificate (PEM or DER), scoped to this server origin",
    )
    @click.option(
        "--fingerprint",
        required=True,
        help="Expected SHA-256 fingerprint of the certificate to trust",
    )
    def add_trusted_certificate(
        url: Optional[str], certificate: Optional[Path], fingerprint: str
    ) -> None:
        """Trust a live server certificate or imported CA after fingerprint verification."""
        server_url = url or get_base_url_resolution().value
        try:
            expected_fingerprint = _normalize_fingerprint(fingerprint)
            trusted_certificate = (
                load_ca_certificate(server_url, certificate)
                if certificate is not None
                else inspect_server_certificate(server_url)
            )
        except (OSError, ValueError, ssl.SSLError) as exc:
            _exit_with_validation_error(f"Could not load the certificate: {exc}.")

        _show_certificate_details(trusted_certificate.to_dict(), err=True)
        if trusted_certificate.fingerprint != expected_fingerprint:
            _exit_with_validation_error(
                "The certificate fingerprint does not match the supplied fingerprint."
            )
        if trusted_certificate.trust_type == "ca":
            click.echo(
                "Trusting certificates issued by this CA for this origin only; "
                "hostname and validity verification remain enabled.",
                err=True,
            )
        try:
            path = save_managed_certificate(trusted_certificate)
        except OSError as exc:
            _exit_with_validation_error(f"Could not save the trusted certificate: {exc}.")
        click.echo(f"✓ Trusted certificate for {trusted_certificate.origin}")
        click.echo(f"  Certificate file: {path}")

    @trust.command(name="remove")
    @click.option("--url", help="HTTPS server URL (defaults to the active API URL)")
    @click.option(
        "--force",
        "--yes",
        "-y",
        is_flag=True,
        help="Skip confirmation prompt",
        callback=validate_confirmation,
    )
    def remove_trusted_certificate(url: Optional[str], force: bool) -> None:
        """Remove a server certificate from the managed trust store."""
        server_url = url or get_base_url_resolution().value
        try:
            origin = get_ssl_server_origin(server_url)
        except ValueError as exc:
            _exit_with_validation_error(str(exc))
        if not force and not click.confirm(
            f"Remove trusted certificate for {origin}?", default=False
        ):
            click.echo("Certificate was not removed.")
            return
        try:
            removed = remove_managed_trust(server_url)
        except (OSError, ValueError) as exc:
            _exit_with_validation_error(f"Could not remove the trusted certificate: {exc}.")
        if not removed:
            _exit_with_validation_error(
                f"No trusted certificate found for {origin}.", ExitCodes.NOT_FOUND
            )
        click.echo(f"✓ Removed trusted certificate for {origin}")

    @config.command(name="cleanup")
    def cleanup_pending_credentials() -> None:
        """Retry pending credential cleanup without deleting profiles."""
        from .utils import check_readonly_mode
        from .credentials import CredentialStoreError
        from .profile_credentials import retry_pending_profile_deletions

        check_readonly_mode("clean up pending credentials")
        cfg = ProfileConfig.load()
        try:
            completed = retry_pending_profile_deletions(cfg)
        except (CredentialStoreError, RuntimeError) as exc:
            _exit_with_validation_error(
                f"Could not finish pending credential cleanup: {exc}. "
                "Resolve the credential-store issue and retry 'slcli config cleanup'.",
                ExitCodes.GENERAL_ERROR,
            )
        if not completed:
            click.echo("No pending credential cleanup.")
            return
        click.echo(f"✓ Finished pending credential cleanup for: {', '.join(completed)}")

    @config.command(name="delete")
    @click.argument("name")
    @click.option(
        "--force",
        "--yes",
        "-y",
        "-f",
        is_flag=True,
        help="Skip confirmation prompt",
        callback=validate_confirmation,
    )
    def delete_profile(name: str, force: bool) -> None:
        """Delete a profile."""
        from .utils import check_readonly_mode
        from .credentials import CredentialStoreError
        from .profile_credentials import (
            delete_profile_with_credentials,
            retry_pending_profile_deletions,
        )

        check_readonly_mode("delete a profile")

        cfg = ProfileConfig.load()

        try:
            completed = retry_pending_profile_deletions(cfg, name)
        except (CredentialStoreError, RuntimeError) as exc:
            _exit_with_validation_error(
                f"Could not finish deleting profile '{name}': {exc}. Retry when the store is available.",
                ExitCodes.GENERAL_ERROR,
            )

        if name not in cfg.profiles:
            if completed:
                click.echo(f"✓ Profile '{name}' deleted.")
                return
            click.echo(f"✗ Profile '{name}' not found.", err=True)
            sys.exit(ExitCodes.NOT_FOUND)

        if not force:
            if not questionary.confirm(
                f"Delete profile '{name}'?",
                default=False,
            ).ask():
                click.echo("Aborted.")
                sys.exit(ExitCodes.GENERAL_ERROR)

        profile_to_delete = cfg.profiles[name]
        was_current = cfg.current_profile == name
        try:
            delete_profile_with_credentials(cfg, profile_to_delete)
        except CredentialStoreError as exc:
            _exit_with_validation_error(
                f"Could not remove stored credentials: {exc}. Deletion is pending; "
                f"retry 'slcli config delete {name} --force'.",
                ExitCodes.GENERAL_ERROR,
            )
        except RuntimeError as exc:
            _exit_with_validation_error(
                f"Could not save profile removal for '{name}': {exc}. "
                "Credentials were not removed or deletion is pending; retry the command.",
                ExitCodes.GENERAL_ERROR,
            )

        click.echo(f"✓ Profile '{name}' deleted.")
        if was_current and cfg.current_profile:
            click.echo(f"  Current profile is now: {cfg.current_profile}")

    @config.command(name="secure")
    @click.option("--profile", "profile_name", help="Profile to secure (defaults to current)")
    @click.option("--all", "secure_all", is_flag=True, help="Secure every file-backed profile")
    def secure_profiles(profile_name: Optional[str], secure_all: bool) -> None:
        """Move plaintext API keys and PKCE credentials into the OS store."""
        from .utils import check_readonly_mode

        check_readonly_mode("secure profile credentials")
        if profile_name and secure_all:
            _exit_with_validation_error("Choose either --profile or --all, not both.")

        cfg = ProfileConfig.load()
        if secure_all:
            selected = list(cfg.profiles.values())
        else:
            selected_name = profile_name or cfg.current_profile
            if not selected_name:
                _exit_with_validation_error("No current profile is set.", ExitCodes.NOT_FOUND)
            profile_to_secure = cfg.get_profile(selected_name)
            if not profile_to_secure:
                _exit_with_validation_error(
                    f"Profile '{selected_name}' not found.", ExitCodes.NOT_FOUND
                )
            selected = [profile_to_secure]

        from .profile_credentials import ProfileCredentialError, secure_profile_credentials

        try:
            secured_names, warnings = secure_profile_credentials(cfg, selected)
        except ProfileCredentialError as exc:
            _exit_with_validation_error(str(exc))
        if not secured_names:
            click.echo("All selected profile credentials are already secured.")
            return
        for warning in warnings:
            click.echo(f"⚠️  {warning}", err=True)
        click.echo(f"✓ Secured credentials for: {', '.join(secured_names)}")

    @config.command(name="add")
    @click.option("--profile", "-p", help="Profile name (default: 'default')")
    @click.option("--url", help="SystemLink API URL")
    @click.option("--api-key", help="SystemLink API key")
    @click.option("--web-url", help="SystemLink Web UI base URL")
    @click.option(
        "--auth",
        "auth_mode",
        type=click.Choice(["api-key", "pkce"]),
        default="api-key",
        show_default=True,
        help="Authentication flow to use",
    )
    @click.option("--client-id", help="Public OAuth client ID for the PKCE prototype")
    @click.option(
        "--callback-port",
        type=click.IntRange(0, 65535),
        help="Loopback callback port; use 0 for an ephemeral port",
    )
    @click.option(
        "--scope",
        "scopes",
        multiple=True,
        help=(
            "OAuth scope to request; may be repeated "
            "(defaults to openid profile email offline_access)"
        ),
    )
    @click.option(
        "--credential-store",
        type=click.Choice(["os", "file"]),
        default="os",
        envvar="SLCLI_CREDENTIAL_STORE",
        show_default=True,
        help="Store credentials in the OS store or config file",
    )
    @click.option("--workspace", "-w", help="Default workspace for this profile")
    @click.option(
        "--set-current/--no-set-current",
        default=True,
        help="Set as current profile (default: yes)",
    )
    @click.option(
        "--readonly",
        is_flag=True,
        help=(
            "Enable readonly mode (disables create, update, delete, import, upload, "
            "publish, and disable commands)"
        ),
    )
    @click.option(
        "--ssl-verify/--no-ssl-verify",
        default=True,
        help="Verify TLS certificates during login and for this profile's servers (default: yes)",
    )
    @click.option(
        "--strict-x509/--no-strict-x509",
        "x509_strict",
        default=True,
        help=STRICT_X509_HELP,
    )
    @click.option(
        "--trust-fingerprint",
        help="Trust a certificate after its SHA-256 fingerprint matches exactly",
    )
    def add_profile(
        profile: Optional[str],
        url: Optional[str],
        api_key: Optional[str],
        web_url: Optional[str],
        auth_mode: str,
        client_id: Optional[str],
        callback_port: Optional[int],
        scopes: tuple[str, ...],
        credential_store: str,
        workspace: Optional[str],
        set_current: bool,
        readonly: bool,
        ssl_verify: bool,
        x509_strict: bool,
        trust_fingerprint: Optional[str],
    ) -> None:
        """Add or update a SystemLink profile.

        Profiles allow you to configure multiple SystemLink environments and switch
        between them. Credentials use the OS store by default.

        The readonly flag enables readonly mode, which disables all delete and edit
        commands in slcli. This is useful for AI agents or untrusted environments.

        Examples:
            slcli config add --profile dev
            slcli config add -p prod --url https://prod-api.example.com
            slcli config add --profile test --workspace "Testing" --readonly
        """
        _add_profile_impl(
            profile_name=profile,
            url=url,
            api_key=api_key,
            web_url=web_url,
            auth_mode=auth_mode,
            client_id=client_id,
            callback_port=callback_port,
            scopes=scopes,
            credential_store=credential_store,
            workspace=workspace,
            set_current=set_current,
            readonly=readonly,
            ssl_verify=ssl_verify,
            x509_strict=x509_strict,
            trust_fingerprint=trust_fingerprint,
        )
