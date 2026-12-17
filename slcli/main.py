"""slcli entry points."""

import hashlib
import json
import os
import socket
import ssl
import tomllib
from pathlib import Path
from types import ModuleType
from typing import Any, Dict, List, Optional, Tuple, Union
from urllib.parse import urlparse

import click as base_click
import questionary

from .alarm_click import register_alarm_commands
from .asset_click import register_asset_commands
from .cli_utils import validate_confirmation
from .comment_click import register_comment_commands
from .completion_click import register_completion_command
from .config_click import register_config_commands
from .dataframe_click import register_dataframe_commands
from .dff_click import register_dff_commands
from .example_click import register_example_commands
from .feed_click import register_feed_commands
from .file_click import register_file_commands
from .function_click import register_function_commands
from .managed_client_click import register_managed_client_commands
from .mcp_click import register_mcp_commands
from .migrate_click import register_migrate_command
from .notebook_click import register_notebook_commands
from .platform import get_platform_info
from .policy_click import register_policy_commands
from .profiles import get_active_profile_name, set_profile_override
from .rich_output import install_rich_output, render_table
from .routine_click import register_routine_commands
from .skill_click import register_skill_commands
from .spec_click import register_spec_commands
from .ssl_trust import (
    OS_TRUST_INJECTED,
    OS_TRUST_REASON,
    STRICT_X509_HELP,
    NonStrictX509Bundle,
    create_explicit_tls_context,
    requires_relaxed_x509,
    strict_x509_hint,
)
from .state_click import register_state_commands
from .system_click import register_system_commands
from .tag_click import register_tag_commands
from .templates_click import register_templates_commands
from .testmonitor_click import register_testmonitor_commands
from .user_click import register_user_commands
from .utils import describe_config_source
from .version_click import register_version_commands
from .webapp_click import register_webapp_commands
from .workitem_click import register_workitem_commands
from .workspace_click import register_workspace_commands

click: ModuleType
try:
    import rich_click as rich_click_module  # type: ignore[import-not-found]
except ModuleNotFoundError:
    click = base_click
else:
    click = rich_click_module


def _configure_rich_click_command_groups() -> None:
    """Configure top-level help command groups when rich-click is available."""
    rich_click_config = getattr(click, "rich_click", None)
    if rich_click_config is None:
        return

    # Keep the command-name/help split consistent across top-level panels so
    # descriptions start at the same column in every group.
    rich_click_config.STYLE_COMMANDS_TABLE_EXPAND = True
    rich_click_config.STYLE_COMMANDS_TABLE_COLUMN_WIDTH_RATIO = (1, 5)

    rich_click_config.COMMAND_GROUPS = {
        "slcli": [
            {
                "name": "Configure",
                "commands": [
                    "config",
                    "login",
                    "logout",
                    "info",
                    "version",
                    "completion",
                    "example",
                    "migrate",
                ],
            },
            {
                "name": "Administer",
                "commands": ["auth", "user", "workspace"],
            },
            {
                "name": "Operate",
                "commands": [
                    "alarm",
                    "asset",
                    "system",
                    "state",
                    "tag",
                    "file",
                    "feed",
                    "comment",
                    "dataframe",
                ],
            },
            {
                "name": "Build & Automate",
                "commands": ["notebook", "routine", "webapp", "customfield", "skill", "mcp"],
            },
            {
                "name": "Validate & Plan",
                "commands": ["testmonitor", "template", "spec", "workitem", "managed-client"],
            },
        ]
    }


def _get_ca_source_display() -> str:
    """Describe the CA source used for HTTPS verification."""
    try:
        from .ssl_trust import get_managed_trust_path
        from .utils import get_base_url

        managed_path = get_managed_trust_path(get_base_url())
        if managed_path is not None:
            return f"managed-pem ({managed_path})"
    except (OSError, ValueError):
        pass

    if OS_TRUST_INJECTED:
        return f"system (reason={OS_TRUST_REASON})"

    verify_env = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("SSL_CERT_FILE")
    if verify_env:
        return f"custom-pem ({verify_env})"

    return f"certifi (reason={OS_TRUST_REASON})"


def _build_tls_debug_context(ssl_verify: Union[bool, str]) -> ssl.SSLContext:
    """Build an SSL context aligned with the current CLI trust configuration."""
    if not ssl_verify:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx

    if isinstance(ssl_verify, str):
        return create_explicit_tls_context(ssl_verify)

    verify_env = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("SSL_CERT_FILE")
    if verify_env:
        return create_explicit_tls_context(verify_env)

    if OS_TRUST_INJECTED:
        try:
            import truststore  # type: ignore[import-not-found]

            return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        except (AttributeError, ImportError, RuntimeError, OSError, ssl.SSLError, ValueError):
            pass

    return ssl.create_default_context()


def _format_cert_name(name: object) -> str:
    """Flatten SSL certificate subject or issuer names for display."""
    if not isinstance(name, tuple):
        return "Unavailable"

    parts: List[str] = []
    for relative_name in name:
        if not isinstance(relative_name, tuple):
            continue
        try:
            for key, value in relative_name:
                if not isinstance(key, str) or not isinstance(value, str):
                    continue
                parts.append(f"{key}={value}")
        except (TypeError, ValueError):
            continue
    return ", ".join(parts) if parts else "Unavailable"


def _format_subject_alt_names(subject_alt_names: object) -> str:
    """Format certificate SANs for compact debug output."""
    if not isinstance(subject_alt_names, tuple) or not subject_alt_names:
        return "Unavailable"

    entries: List[str] = []
    extra_count = 0
    for subject_alt_name in subject_alt_names:
        if (
            not isinstance(subject_alt_name, tuple)
            or len(subject_alt_name) != 2
            or not isinstance(subject_alt_name[0], str)
            or not isinstance(subject_alt_name[1], str)
        ):
            continue

        if len(entries) < 5:
            entries.append(f"{subject_alt_name[0]}={subject_alt_name[1]}")
        else:
            extra_count += 1

    if extra_count:
        entries.append(f"... (+{extra_count} more)")

    return ", ".join(entries)


def _get_proxy_debug_rows(api_url: str) -> List[Tuple[str, str]]:
    """Return a compact view of proxy environment state for the target URL."""
    import requests

    effective_proxies = requests.utils.get_environ_proxies(api_url)
    return [
        (
            "Proxy HTTPS",
            "set" if os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") else "unset",
        ),
        (
            "Proxy HTTP",
            "set" if os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy") else "unset",
        ),
        (
            "Proxy NO_PROXY",
            "set" if os.environ.get("NO_PROXY") or os.environ.get("no_proxy") else "unset",
        ),
        ("Proxy Active", "yes" if effective_proxies else "no"),
    ]


def _probe_tls_connection(api_url: str, ssl_verify: Union[bool, str]) -> List[Tuple[str, str]]:
    """Collect TLS handshake and leaf certificate details for the API host."""
    import requests

    if not api_url or api_url == "Not configured":
        return [("TLS Probe", "Skipped (API URL not configured)")]

    parsed = urlparse(api_url)
    if parsed.scheme.lower() != "https":
        return [("TLS Probe", "Skipped (non-HTTPS API URL)")]

    hostname = parsed.hostname
    if not hostname:
        return [("TLS Probe", "Skipped (unable to parse host)")]

    if requests.utils.get_environ_proxies(api_url):
        return [("TLS Probe", "Skipped (proxy-configured environment)")]

    port = parsed.port or 443
    target = f"{hostname}:{port}"

    try:
        context = _build_tls_debug_context(ssl_verify)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        with socket.create_connection((hostname, port), timeout=5) as tcp_socket:
            with context.wrap_socket(tcp_socket, server_hostname=hostname) as tls_socket:
                cert = tls_socket.getpeercert()
                cert_bytes = tls_socket.getpeercert(binary_form=True)
                cipher = tls_socket.cipher()

                rows: List[Tuple[str, str]] = [
                    ("TLS Target", target),
                    ("TLS Version", tls_socket.version() or "Unavailable"),
                    ("TLS Cipher", cipher[0] if cipher else "Unavailable"),
                ]

                if isinstance(cert, dict):
                    rows.extend(
                        [
                            ("Leaf Cert Subject", _format_cert_name(cert.get("subject", ()))),
                            ("Leaf Cert Issuer", _format_cert_name(cert.get("issuer", ()))),
                            (
                                "Leaf Cert SANs",
                                _format_subject_alt_names(cert.get("subjectAltName", ())),
                            ),
                            ("Leaf Cert Valid From", str(cert.get("notBefore", "Unavailable"))),
                            ("Leaf Cert Valid To", str(cert.get("notAfter", "Unavailable"))),
                        ]
                    )

                if cert_bytes:
                    rows.append(("Leaf Cert SHA256", hashlib.sha256(cert_bytes).hexdigest()))

                return rows
    except Exception as exc:
        return [
            ("TLS Target", target),
            ("TLS Probe Error", f"{exc.__class__.__name__}: {exc}"),
        ]


def _collect_info_debug_rows(api_url: str) -> List[Tuple[str, str]]:
    """Return structured connection diagnostics for info --debug."""
    from .utils import active_profile_ssl_verify

    ssl_verify = active_profile_ssl_verify(api_url)
    verify_display = "enabled" if ssl_verify else "disabled"
    if isinstance(ssl_verify, NonStrictX509Bundle):
        verify_display += " (strict X.509 off)"
    rows = [
        ("SSL Verify", verify_display),
        ("CA Source", _get_ca_source_display()),
    ]
    rows.extend(_get_proxy_debug_rows(api_url))
    tls_rows = _probe_tls_connection(api_url, ssl_verify)
    rows.extend(tls_rows)
    if any(name == "TLS Probe Error" and "keyCertSign" in value for name, value in tls_rows):
        rows.append(("TLS Hint", strict_x509_hint(get_active_profile_name())))
    return rows


def _emit_strict_x509_hint(platform_info: Dict[str, Any]) -> None:
    """Explain an unreachable server whose trusted certificate fails strict X.509 checks."""
    api_url = platform_info.get("api_url")
    if platform_info.get("server_reachable") is not False or not api_url:
        return
    from .utils import active_profile_ssl_verify

    ssl_verify = active_profile_ssl_verify(api_url)
    if (
        isinstance(ssl_verify, str)
        and not isinstance(ssl_verify, NonStrictX509Bundle)
        and requires_relaxed_x509(api_url, ssl_verify)
    ):
        click.echo(strict_x509_hint(get_active_profile_name()), err=True)


def _emit_info_debug_diagnostics(api_url: str) -> None:
    """Write structured connection diagnostics to stderr."""
    click.echo("Debug Connection Diagnostics:", err=True)
    for label, value in _collect_info_debug_rows(api_url):
        click.echo(f"  {label}: {value}", err=True)
    click.echo(err=True)


_configure_rich_click_command_groups()


def get_version() -> str:
    """Get version from _version.py (built binary) or pyproject.toml (development)."""
    try:
        # Try to import from _version.py first (works in built binary)
        from ._version import __version__

        return __version__
    except ImportError:
        # Fall back to reading pyproject.toml (works in development)
        try:
            current_dir = Path(__file__).parent
            pyproject_path = current_dir.parent / "pyproject.toml"

            with open(pyproject_path, "rb") as f:
                pyproject_data = tomllib.load(f)

            return pyproject_data["tool"]["poetry"]["version"]
        except Exception:
            return "unknown"


CONTEXT_SETTINGS = dict(help_option_names=["-h", "--help"])


def get_ascii_art() -> str:
    """Return ASCII art for SystemLink CLI."""
    return """
 ███████╗██╗   ██╗███████╗████████╗███████╗███╗   ███╗██╗     ██╗███╗   ██╗██╗  ██╗     ██████╗██╗     ██╗
 ██╔════╝╚██╗ ██╔╝██╔════╝╚══██╔══╝██╔════╝████╗ ████║██║     ██║████╗  ██║██║ ██╔╝    ██╔════╝██║     ██║
 ███████╗ ╚████╔╝ ███████╗   ██║   █████╗  ██╔████╔██║██║     ██║██╔██╗ ██║█████╔╝     ██║     ██║     ██║
 ╚════██║  ╚██╔╝  ╚════██║   ██║   ██╔══╝  ██║╚██╔╝██║██║     ██║██║╚██╗██║██╔═██╗     ██║     ██║     ██║
 ███████║   ██║   ███████║   ██║   ███████╗██║ ╚═╝ ██║███████╗██║██║ ╚████║██║  ██╗    ╚██████╗███████╗██║
 ╚══════╝   ╚═╝   ╚══════╝   ╚═╝   ╚══════╝╚═╝     ╚═╝╚══════╝╚═╝╚═╝  ╚═══╝╚═╝  ╚═╝     ╚═════╝╚══════╝╚═╝
"""


@click.group(context_settings=CONTEXT_SETTINGS, invoke_without_command=True)
@click.option("--version", "-v", is_flag=True, help="Show version and exit")
@click.option(
    "--profile",
    "-p",
    envvar="SLCLI_PROFILE",
    help="Use a specific profile for this command",
)
@click.pass_context
def cli(ctx: base_click.Context, version: bool, profile: Optional[str]) -> None:
    """SystemLink CLI for managing SystemLink resources."""  # noqa: D403
    install_rich_output()

    if version:
        click.echo(f"slcli version {get_version()}")
        ctx.exit()

    # Set profile override if specified (applies to all subcommands)
    if profile:
        set_profile_override(profile)

    if ctx.invoked_subcommand is None:
        click.echo(get_ascii_art())
        click.echo(ctx.get_help())


@cli.command(hidden=True, name="_ca-info")
def ca_info() -> None:
    """Show TLS CA trust source (hidden diagnostic)."""
    click.echo(f"CA Source: {_get_ca_source_display()}")


@cli.command()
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
def login(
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
    """Create or update a SystemLink profile with credentials.

    This is an alias for 'slcli config add'. Use that command
    for the same functionality and more configuration options.

    Profiles allow you to configure multiple SystemLink environments and switch
    between them. Credentials use the OS store by default.

    Examples:
        slcli login --profile dev
        slcli login -p prod --url https://prod-api.example.com
        slcli login --profile test --workspace "Testing" --readonly
    """
    from .config_click import _add_profile_impl

    # Invoke the shared implementation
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


@cli.command()
@click.option("--profile", "-p", help="Profile to remove (default: current profile)")
@click.option("--all", "remove_all", is_flag=True, help="Remove all profiles")
@click.option(
    "--force",
    "--yes",
    "-y",
    "-f",
    is_flag=True,
    help="Skip confirmation prompt",
    callback=validate_confirmation,
)
def logout(profile: Optional[str], remove_all: bool, force: bool) -> None:
    """Remove stored SystemLink profiles and credentials.

    By default, removes the current profile. Use --profile to remove a specific
    profile, or --all to remove all profiles.

    Removes API keys and PKCE credentials from the operating-system store.
    """
    from .profiles import Profile, ProfileConfig

    cfg = ProfileConfig.load()
    from .credentials import CredentialStoreError
    from .profile_credentials import (
        delete_profile_with_credentials,
        retry_pending_profile_deletions,
    )

    try:
        retry_name = None if remove_all else (profile or cfg.current_profile)
        completed = retry_pending_profile_deletions(cfg, retry_name)
    except (CredentialStoreError, RuntimeError) as exc:
        raise click.ClickException(f"Could not finish pending credential deletion: {exc}.") from exc
    removed_profiles: list[Profile] = []

    if remove_all:
        if not force:
            if not questionary.confirm(
                "Remove all profiles and their stored credentials?",
                default=False,
            ).ask():
                click.echo("Aborted.")
                return

        # Clear all profiles
        removed_profiles = list(cfg.profiles.values())

    elif profile:
        # Remove specific profile
        if profile not in cfg.profiles:
            if profile in completed:
                click.echo(f"✓ Profile '{profile}' removed.")
                return
            click.echo(f"✗ Profile '{profile}' not found.", err=True)
            return

        if not force:
            if not questionary.confirm(
                f"Remove profile '{profile}'?",
                default=False,
            ).ask():
                click.echo("Aborted.")
                return

        removed_profiles = [cfg.profiles[profile]]

    else:
        # Remove current profile
        if not cfg.current_profile:
            if completed:
                click.echo("✓ Pending profile removal completed.")
                return
            click.echo("No current profile set.", err=True)
            return

        current = cfg.current_profile
        current_profile = cfg.get_profile(current)
        if current_profile is None:
            import sys
            from .utils import ExitCodes

            click.echo(
                f"✗ Current profile '{current}' not found. "
                "Use 'slcli config use' to select an existing profile or 'slcli logout --all'.",
                err=True,
            )
            sys.exit(ExitCodes.NOT_FOUND)
        if not force:
            if not questionary.confirm(
                f"Remove current profile '{current}'?",
                default=False,
            ).ask():
                click.echo("Aborted.")
                return

        removed_profiles = [current_profile]

    cleaned_profiles = 0
    for removed_profile in removed_profiles:
        try:
            delete_profile_with_credentials(cfg, removed_profile)
        except CredentialStoreError as exc:
            if remove_all:
                if cleaned_profiles == 0:
                    progress = "No profiles were removed. "
                elif cleaned_profiles == 1:
                    progress = "One earlier profile was removed. "
                else:
                    progress = f"{cleaned_profiles} earlier profiles were removed. "
                raise click.ClickException(
                    f"Could not remove credentials for '{removed_profile.name}': {exc}. "
                    f"{progress}Deletion is pending; retry logout --all."
                ) from exc
            raise click.ClickException(
                f"Could not remove credentials for '{removed_profile.name}': {exc}. "
                "Deletion is pending; resolve the credential-store issue and retry logout."
            ) from exc
        except RuntimeError as exc:
            raise click.ClickException(
                f"Could not save profile removal for '{removed_profile.name}': {exc}. "
                "Retry logout to finish any pending cleanup."
            ) from exc
        if remove_all:
            cleaned_profiles += 1

    if remove_all:
        try:
            with cfg.transaction():
                if not cfg.profiles and cfg.current_profile is not None:
                    cfg.current_profile = None
                    cfg.save()
        except RuntimeError as exc:
            raise click.ClickException(f"Could not clear the current profile: {exc}.") from exc
        click.echo("✓ All profiles removed.")
    else:
        removed_profile = removed_profiles[0]
        click.echo(f"✓ Profile '{removed_profile.name}' removed.")
        if cfg.current_profile:
            click.echo(f"  Current profile is now: {cfg.current_profile}")


@cli.command()
@click.option("--format", "-f", type=click.Choice(["table", "json"]), default="table")
@click.option(
    "--skip-health",
    is_flag=True,
    default=False,
    help="Show configured status without reading credentials or checking live service health.",
)
@click.option(
    "--debug", is_flag=True, default=False, help="Show HTTP request/response debug output."
)
def info(format: str, skip_health: bool, debug: bool) -> None:
    """Show the active profile, configuration, and platform status."""
    import http.client
    import logging

    if debug:
        # Enable HTTP-level debug logging to show requests, responses, and headers
        http.client.HTTPConnection.debuglevel = 1
        logging.basicConfig(level=logging.DEBUG)
        logging.getLogger("urllib3").setLevel(logging.DEBUG)

    from .profiles import ProfileConfig, get_active_profile

    platform_info = get_platform_info(skip_health=skip_health)

    if debug:
        _emit_info_debug_diagnostics(platform_info.get("api_url") or "Not configured")

    # Add profile information
    cfg = ProfileConfig.load()
    active_profile = get_active_profile()
    platform_info["current_profile"] = cfg.current_profile
    platform_info["profile_count"] = len(cfg.profiles)
    if active_profile:
        platform_info["active_profile_workspace"] = active_profile.workspace
        platform_info["active_profile_name"] = active_profile.name

    _emit_strict_x509_hint(platform_info)

    if format == "json":
        click.echo(json.dumps(platform_info, indent=2))
        return

    max_value_width = 45  # Maximum width for values before truncation

    def truncate(value: str, max_len: int = max_value_width) -> str:
        """Truncate a string with ellipsis if it exceeds max length."""
        if len(value) > max_len:
            return value[: max_len - 3] + "..."
        return value

    if not platform_info["logged_in"]:
        status = "✗ Not logged in"
    elif skip_health:
        status = "✓ Configured (not verified)"
    elif platform_info.get("server_reachable") is False:
        status = "✗ Server unreachable"
    elif platform_info.get("auth_valid") is False:
        credential_name = (
            "Bearer token" if active_profile and active_profile.auth_mode == "pkce" else "API key"
        )
        status = f"✗ {credential_name} unauthorized"
    else:
        status = "✓ Connected"

    profile_display = platform_info.get("active_profile_name", "None")
    if platform_info.get("profile_count", 0) > 1:
        profile_display = f"{profile_display} (1 of {platform_info['profile_count']})"
    profile_display = truncate(profile_display)
    platform_display = truncate(platform_info.get("platform_display", "Unknown"))
    api_url = truncate(platform_info.get("api_url", "Not configured"))
    web_url = truncate(platform_info.get("web_url", "Not configured"))

    api_url_source = truncate(
        describe_config_source(platform_info.get("api_url_source", "Unknown"))
    )
    api_key_source = truncate(
        describe_config_source(platform_info.get("api_key_source", "Unknown"))
    )
    web_url_source = truncate(
        describe_config_source(platform_info.get("web_url_source", "Unknown"))
    )

    info_rows = [
        ["Status", status],
        ["Profile", profile_display],
        ["Platform", platform_display],
        ["API URL", api_url],
        ["API URL Source", api_url_source],
        ["API Key Source", api_key_source],
        ["Web URL", web_url],
        ["Web URL Source", web_url_source],
    ]

    env_overrides = platform_info.get("env_overrides")
    if isinstance(env_overrides, list) and env_overrides:
        info_rows.append(["Overrides", truncate(", ".join(str(item) for item in env_overrides))])

    workspace = platform_info.get("active_profile_workspace")
    if workspace:
        workspace_display = truncate(workspace)
        info_rows.append(["Workspace", workspace_display])

    system_query_endpoint = platform_info.get("system_query_endpoint")
    if system_query_endpoint:
        system_query_display = truncate(str(system_query_endpoint))
        info_rows.append(["System Query", system_query_display])

    file_query_endpoint = platform_info.get("file_query_endpoint")
    if file_query_endpoint:
        if (
            file_query_endpoint == "query-files-linq"
            and platform_info.get("elasticsearch_available") is False
        ):
            file_query_display = f"{file_query_endpoint} (Elasticsearch unavailable)"
        else:
            file_query_display = str(file_query_endpoint)
        file_query_display = truncate(file_query_display)
        info_rows.append(["File Query", file_query_display])

    click.echo()
    click.echo("SystemLink CLI Info:")
    render_table(
        headers=["SETTING", "VALUE"],
        column_widths=[16, 48],
        rows=info_rows,
        show_total=False,
    )

    services = platform_info.get("services")
    if services:
        status_display = {
            "ok": ("✓", "OK"),
            "fallback": ("!", "Fallback (no Elasticsearch)"),
            "unauthorized": ("✗", "Unauthorized"),
            "not_found": ("—", "Not available"),
            "error": ("✗", "Error"),
            "unreachable": ("✗", "Unreachable"),
        }
        service_rows = []
        for svc_name, svc_status in services.items():
            icon, text = status_display.get(svc_status, ("?", svc_status))
            service_rows.append([truncate(svc_name, 29), f"{icon} {text}"])

        click.echo()
        click.echo("Service Health:")
        render_table(
            headers=["SERVICE", "STATUS"],
            column_widths=[26, 32],
            rows=service_rows,
            show_total=False,
        )
        click.echo()


register_completion_command(cli)
register_alarm_commands(cli)
register_asset_commands(cli)
register_comment_commands(cli)
register_dataframe_commands(cli)
register_dff_commands(cli)
register_config_commands(cli)
register_example_commands(cli)
register_feed_commands(cli)
register_file_commands(cli)
register_function_commands(cli)
register_managed_client_commands(cli)
register_mcp_commands(cli)
register_migrate_command(cli)
register_templates_commands(cli)
register_notebook_commands(cli)
register_policy_commands(cli)
register_routine_commands(cli)
register_state_commands(cli)
register_system_commands(cli)
register_spec_commands(cli)
register_tag_commands(cli)
register_testmonitor_commands(cli)
register_webapp_commands(cli)
register_skill_commands(cli)
register_user_commands(cli)
register_version_commands(cli)
register_workitem_commands(cli)
register_workspace_commands(cli)
