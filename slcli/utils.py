"""Shared utility functions for SystemLink CLI."""

import datetime
import json
import os
import sys
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Literal, Optional, Sequence, Tuple, Union
from urllib.parse import quote, unquote, urlparse

import click
import requests

from . import ssl_trust
from .profiles import Profile
from .rich_output import print_json
from .ssl_trust import use_standard_ssl_context


class SystemLinkConfig:
    """Simple configuration class for SystemLink API connection."""

    def __init__(self, server_uri: str, api_key: str, ssl_verify: Union[bool, str] = True):
        """Initialize SystemLink configuration.

        Args:
            server_uri: Base URL for the SystemLink API
            api_key: API key for authentication
            ssl_verify: Whether to verify SSL certificates, or a CA bundle / PEM path
        """
        self.server_uri = server_uri
        self.api_key = api_key
        self.ssl_verify: Union[bool, str] = ssl_verify


@dataclass(frozen=True)
class ResolvedConfigValue:
    """Resolved configuration value plus the source that supplied it."""

    value: str
    source: str


@dataclass(frozen=True)
class ResolvedAuth:
    """Resolved credential, its source, and the HTTP authentication scheme."""

    value: str
    source: str
    scheme: str


RouteTarget = Literal["api", "web"]


class ExitCodes:
    """Standard exit codes for CLI operations."""

    SUCCESS = 0
    GENERAL_ERROR = 1
    INVALID_INPUT = 2
    NOT_FOUND = 3
    PERMISSION_DENIED = 4
    NETWORK_ERROR = 5
    INTERRUPTED = 130


def escape_filter_value(value: str) -> str:
    """Escape backslashes and double quotes in API filter string literals."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


def check_readonly_mode(operation: str = "this operation") -> None:
    """Check if the active profile is in readonly mode and exit if it is.

    This function should be called at the start of any mutation command
    (create, update, delete, edit, import, upload, publish, disable) to prevent
    modifications when the profile is in readonly mode.

    Args:
        operation: Description of the operation being attempted (e.g., "delete this resource")

    Raises:
        SystemExit: If the active profile is in readonly mode
    """
    from .profiles import is_active_profile_readonly

    if is_active_profile_readonly():
        click.echo(f"✗ Cannot {operation}: profile is in readonly mode", err=True)
        click.echo(
            "Readonly mode disables all mutation operations "
            "(create, update, delete, edit, import, upload, publish, disable) for safety.",
            err=True,
        )
        sys.exit(ExitCodes.PERMISSION_DENIED)


def _extract_response_error_message(exc: Exception) -> Optional[str]:
    """Extract a human-readable error message from an HTTP error response body.

    Attempts to parse the response JSON and extract the error message from
    common SystemLink error formats (e.g., ``{"error": {"message": "..."}}``)
    or a top-level ``"message"`` field.

    Args:
        exc: The exception, expected to be a ``requests.HTTPError`` with a response.

    Returns:
        The extracted message string, or ``None`` if unavailable.
    """
    response = getattr(exc, "response", None)
    if response is None:
        return None
    try:
        body = response.json()
    except (ValueError, AttributeError):
        return None

    # SystemLink standard: {"error": {"message": "..."}}
    error_obj = body.get("error") if isinstance(body, dict) else None
    if isinstance(error_obj, dict):
        msg = error_obj.get("message")
        if msg:
            return str(msg)

    # Fallback: top-level {"message": "..."}
    if isinstance(body, dict):
        msg = body.get("message")
        if msg:
            return str(msg)

    return None


def _extract_response_status_code(exc: Exception) -> Optional[int]:
    """Extract the HTTP status code from an exception response, if present."""
    response = getattr(exc, "response", None)
    status_code = getattr(response, "status_code", None)
    return status_code if isinstance(status_code, int) else None


def handle_api_error(exc: Exception) -> None:
    """Handle API errors with appropriate exit codes and consistent formatting.

    When the exception originates from an HTTP response that contains a JSON
    error body, the server-provided message is displayed instead of the generic
    HTTP status line so that users get actionable feedback.

    Args:
        exc: The exception to handle
    """
    # Try to get a detailed message from the response body first
    detail = _extract_response_error_message(exc)
    display_msg = detail if detail else str(exc)
    status_code = _extract_response_status_code(exc)

    error_msg = display_msg.lower()
    if status_code == 404:
        label, code = "Resource not found", ExitCodes.NOT_FOUND
    elif status_code in (401, 403):
        label, code = "Permission denied", ExitCodes.PERMISSION_DENIED
    elif isinstance(exc, (requests.Timeout, requests.ConnectionError)):
        label, code = "Network error", ExitCodes.NETWORK_ERROR
    elif "not found" in error_msg:
        label, code = "Resource not found", ExitCodes.NOT_FOUND
    elif any(word in error_msg for word in ("permission", "unauthorized", "forbidden")):
        label, code = "Permission denied", ExitCodes.PERMISSION_DENIED
    elif "network" in error_msg or "connection" in error_msg:
        label, code = "Network error", ExitCodes.NETWORK_ERROR
    else:
        label, code = "Error", ExitCodes.GENERAL_ERROR
    click.echo(f"✗ {label}: {display_msg}", err=True)
    if isinstance(exc, requests.exceptions.SSLError) and ssl_trust.is_strict_x509_error(exc):
        from .profiles import get_active_profile_name

        click.echo(ssl_trust.strict_x509_hint(get_active_profile_name()), err=True)
    sys.exit(code)


def format_success(message: str, data: Optional[Any] = None) -> None:
    """Format success messages consistently.

    Args:
        message: Success message to display
        data: Optional data to display with the message
    """
    if data:
        click.echo(f"✓ {message}")
        for key, value in data.items():
            click.echo(f"  {key}: {value}")
    else:
        click.echo(f"✓ {message}")


def output_list_data(
    items: List[Dict[str, Any]],
    output_format: str,
    headers: List[str],
    table_data_func: Callable[[Dict[str, Any]], List[str]],
    empty_message: str = "No items found.",
) -> None:
    """Handle JSON and table output for list commands consistently.

    Args:
        items: List of items to output
        output_format: 'json' or 'table'
        headers: List of header names for table output
        table_data_func: Function that converts items to table rows
        empty_message: Message to display when no items are found
    """
    if not items:
        if output_format.lower() == "json":
            click.echo("[]")
        else:
            click.echo(empty_message)
        return

    if output_format.lower() == "json":
        print_json(items)
    else:
        from .rich_output import render_table

        rows = [table_data_func(item) for item in items]
        column_widths = []
        for index, header in enumerate(headers):
            max_width = len(header)
            for row in rows:
                max_width = max(max_width, len(str(row[index] or "")))
            column_widths.append(min(max_width, 40))

        render_table(headers, column_widths, rows, show_total=False)


def output_formatted_list(
    items: List[Dict[str, Any]],
    output_format: str,
    headers: List[str],
    column_widths: List[int],
    row_formatter_func: Callable[[Dict[str, Any]], List[Any]],
    empty_message: str = "No items found.",
    total_label: str = "item(s)",
) -> None:
    """Handle JSON and table output with Rich-backed table rendering.

    Args:
        items: List of items to output
        output_format: 'json' or 'table'
        headers: List of header names for table output
        column_widths: List of column widths for table formatting
        row_formatter_func: Function that converts item to list of column values
        empty_message: Message to display when no items are found
        total_label: Label for total count (e.g., "configuration(s)", "template(s)")
    """
    from .table_utils import output_formatted_list as output_formatted_list_rich

    output_formatted_list_rich(
        items,
        output_format,
        headers,
        column_widths,
        row_formatter_func,
        empty_message,
        total_label,
    )


def resolve_workspace_filter(workspace: str, workspace_map: Dict[str, str]) -> str:
    """Resolve workspace name to ID for filtering.

    Args:
        workspace: Workspace name or ID to resolve
        workspace_map: Dictionary mapping workspace IDs to names

    Returns:
        Workspace ID (either the original if it was an ID, or resolved from name)
    """
    if not workspace:
        return workspace

    # Check if it's already an ID (exists as key in workspace_map)
    if workspace in workspace_map:
        return workspace

    # Try to find by name (case-insensitive)
    for ws_id, ws_name in workspace_map.items():
        if ws_name and workspace.lower() == ws_name.lower():
            return ws_id

    # Return original if no match found
    return workspace


def filter_by_workspace(
    items: List[Dict[str, Any]],
    workspace: str,
    workspace_map: Dict[str, str],
    workspace_field: str = "workspace",
) -> List[Dict[str, Any]]:
    """Filter items by workspace name or ID.

    Args:
        items: List of items to filter
        workspace: Workspace name or ID to filter by
        workspace_map: Dictionary mapping workspace IDs to names
        workspace_field: Field name in items that contains workspace ID

    Returns:
        Filtered list of items
    """
    if not workspace:
        return items

    filtered_items = []
    for item in items:
        item_workspace = item.get(workspace_field, "")
        item_workspace_name = workspace_map.get(item_workspace, item_workspace)

        # Match by ID or name (case-insensitive)
        if workspace.lower() == item_workspace.lower() or (
            item_workspace_name and workspace.lower() == item_workspace_name.lower()
        ):
            filtered_items.append(item)

    return filtered_items


# --- SystemLink HTTP Configuration ---
def get_http_configuration() -> SystemLinkConfig:
    """Return a configured SystemLink configuration using profiles or environment.

    Preference order:
    1. Environment variables (SLCLI_* only)
    2. Active profile from config file
    """
    server_uri = get_base_url()
    api_key = get_api_key()

    ssl_verify = active_profile_ssl_verify(server_uri)

    return SystemLinkConfig(
        server_uri=server_uri,
        api_key=api_key,
        ssl_verify=ssl_verify,
    )


def _get_env_override(env_names: Sequence[str]) -> Optional[ResolvedConfigValue]:
    """Return the first non-empty environment override from the provided names."""
    for env_name in env_names:
        value = os.environ.get(env_name)
        if value:
            return ResolvedConfigValue(value=value, source=f"env:{env_name}")
    return None


def source_is_env(source: str) -> bool:
    """Return True when the resolved source came from an environment variable."""
    return source.startswith("env:")


def _profile_source(profile_name: str, source_type: Optional[str] = None) -> str:
    """Build a source label with an unambiguous encoded profile name."""
    encoded_name = quote(profile_name, safe="")
    return f"profile:{encoded_name}:{source_type}" if source_type else f"profile:{encoded_name}"


def describe_config_source(source: str) -> str:
    """Return a user-facing description of a resolved configuration source."""
    if source.startswith("env:"):
        return f"Environment ({source.split(':', 1)[1]})"
    if source.startswith("profile:"):
        parts = source.split(":", 2)
        profile_name = unquote(parts[1])
        if len(parts) == 3 and parts[2] == "os":
            from .credentials import describe_credential_store

            return f"Profile '{profile_name}' ({describe_credential_store('os')})"
        if len(parts) == 3 and parts[2] == "file":
            return f"Profile '{profile_name}' (config file)"
        if len(parts) == 3 and parts[2] == "pkce":
            return f"Profile '{profile_name}' (PKCE bearer token)"
        if len(parts) == 3 and parts[2] == "pkce-refresh":
            return f"Profile '{profile_name}' (refreshed PKCE token)"
        if len(parts) == 3:
            store, _, token_type = parts[2].partition(":")
            if store in ("os", "file") and token_type in ("pkce", "pkce-refresh"):
                from .credentials import describe_credential_store

                label = (
                    "refreshed PKCE token" if token_type == "pkce-refresh" else "PKCE bearer token"
                )
                return f"Profile '{profile_name}' ({label} in {describe_credential_store(store)})"
        return f"Profile '{profile_name}'"
    if source.startswith("default:"):
        return f"Default ({source.split(':', 1)[1]})"
    if source.startswith("derived:"):
        derived_from = source.split(":", 1)[1]
        return f"Derived from API URL via {describe_config_source(derived_from)}"
    return source


def get_base_url_resolution() -> ResolvedConfigValue:
    """Resolve the SystemLink API base URL and record where it came from.

    Preference order:
    1. Environment variable SLCLI_API_URL
    2. Active profile from config file
    3. Default fallback to localhost
    """
    override = _get_env_override(("SLCLI_API_URL",))
    if override is not None:
        return ResolvedConfigValue(override.value.rstrip("/"), override.source)

    try:
        from .profiles import get_active_profile

        profile = get_active_profile()
        if profile and profile.server:
            return ResolvedConfigValue(profile.server.rstrip("/"), _profile_source(profile.name))
    except (FileNotFoundError, json.JSONDecodeError, KeyError, AttributeError):
        pass

    return ResolvedConfigValue("http://localhost:8000", "default:localhost")


def get_web_url_resolution() -> ResolvedConfigValue:
    """Resolve the SystemLink web UI URL and record where it came from.

    Preference order:
    1. Environment variable SLCLI_WEB_URL
    2. Active profile from config file
    3. Derived from the effective API base URL
    """
    override = _get_env_override(("SLCLI_WEB_URL",))
    if override is not None:
        return ResolvedConfigValue(override.value.rstrip("/"), override.source)

    try:
        from .profiles import get_active_profile

        profile = get_active_profile()
        if profile and profile.web_url:
            return ResolvedConfigValue(profile.web_url.rstrip("/"), _profile_source(profile.name))
    except (FileNotFoundError, json.JSONDecodeError, KeyError, AttributeError):
        pass

    base_resolution = get_base_url_resolution()
    base = base_resolution.value
    try:
        from urllib.parse import urlparse

        parsed = urlparse(base if base.startswith("http") else "https://" + base)
        host = parsed.netloc or parsed.path
        if not host:
            return ResolvedConfigValue("https://localhost", f"derived:{base_resolution.source}")
        return ResolvedConfigValue(
            f"https://{host.rstrip('/')}",
            f"derived:{base_resolution.source}",
        )
    except Exception:
        return ResolvedConfigValue("https://localhost", f"derived:{base_resolution.source}")


def resolve_profile_auth(profile: Profile, emit_error: bool = True) -> Optional[ResolvedAuth]:
    """Resolve the credentials stored by one profile, ignoring ``SLCLI_API_KEY``.

    Args:
        profile: Profile owning the credential identity and store.
        emit_error: Whether PKCE failures should include login guidance.

    Returns:
        Authentication details, or None when the profile has no API key.

    Raises:
        click.ClickException: The profile credential cannot be retrieved.
    """
    if profile.auth_mode == "pkce":
        from .pkce import PkceError, resolve_pkce_token

        try:
            token = resolve_pkce_token(profile, emit_error=emit_error)
        except PkceError as exc:
            raise click.ClickException(str(exc)) from exc
        return ResolvedAuth(
            token.access_token, _profile_source(profile.name, token.source), "bearer"
        )
    if profile.api_key:
        _warn_plaintext_credential()
        return ResolvedAuth(profile.api_key, _profile_source(profile.name, "file"), "api-key")
    if profile.credential_store == "os":
        from .credentials import CredentialStoreError, get_credential

        try:
            api_key = get_credential(profile.credential_id, "api-key")
        except CredentialStoreError as exc:
            raise click.ClickException(str(exc)) from exc
        if api_key:
            return ResolvedAuth(api_key, _profile_source(profile.name, "os"), "api-key")
    return None


def get_auth_resolution(emit_error: bool = True) -> ResolvedAuth:
    """Resolve the active credential and its HTTP authentication scheme.

    Preference order:
    1. Environment variable SLCLI_API_KEY
    2. Active profile from config file
    3. Error with login guidance when no credential is configured
    """
    override = _get_env_override(("SLCLI_API_KEY",))
    if override is not None:
        return ResolvedAuth(override.value, override.source, "api-key")

    try:
        from .profiles import get_active_profile

        profile = get_active_profile()
        resolved = resolve_profile_auth(profile, emit_error) if profile else None
        if resolved is not None:
            return resolved
    except (FileNotFoundError, json.JSONDecodeError, KeyError, AttributeError):
        pass

    if emit_error:
        raise click.ClickException(
            "API key not found. Please set the SLCLI_API_KEY environment variable "
            "or run 'slcli login --profile <name>'."
        )
    raise click.ClickException("API key not found.")


def _warn_plaintext_credential() -> None:
    """Warn interactive users about plaintext credentials at most once per day."""
    if not sys.stderr.isatty():
        return
    from .profiles import ProfileConfig

    today = datetime.date.today().isoformat()
    try:
        with ProfileConfig().transaction() as config:
            if config.settings.get("plaintext-credential-warning-date") == today:
                return
            click.echo(
                "⚠️  This profile stores its credential in config.json. Run 'slcli config secure' "
                "to move it to the OS credential store.",
                err=True,
            )
            config.settings["plaintext-credential-warning-date"] = today
            config.save()
    except (OSError, RuntimeError):
        pass


def get_api_key_resolution(emit_error: bool = True) -> ResolvedConfigValue:
    """Resolve the active credential using the legacy API-key result shape."""
    resolved = get_auth_resolution(emit_error=emit_error)
    return ResolvedConfigValue(resolved.value, resolved.source)


def _uses_web_routes() -> bool:
    """Return whether the active authentication profile uses Web Server routes.

    Returns:
        ``True`` for an active PKCE profile without an API-key environment
        override; otherwise ``False``.
    """
    if _get_env_override(("SLCLI_API_KEY",)) is not None:
        return False

    try:
        from .profiles import get_active_profile

        profile = get_active_profile()
    except (
        FileNotFoundError,
        json.JSONDecodeError,
        KeyError,
        AttributeError,
        click.ClickException,
    ):
        return False

    return bool(profile and profile.auth_mode == "pkce")


def get_base_url() -> str:
    """Retrieve the effective SystemLink command base URL.

    Preference order:
    1. Environment variable SLCLI_API_URL
    2. Active profile from config file
    3. Default fallback to localhost

    PKCE profiles use their Web UI URL because bearer tokens are supported by
    the Web Server route family. ``get_base_url_resolution()`` remains the
    accessor for the separately configured API URL.
    """
    api_url = get_base_url_resolution().value
    return get_web_url() if _uses_web_routes() else api_url


def get_web_url() -> str:
    """Return the SystemLink primary web UI URL.

    Preference order:
    1. Environment variable SLCLI_WEB_URL
    2. Active profile from config file
    3. Derived from get_base_url()
    """
    return get_web_url_resolution().value


def get_api_key() -> str:
    """Retrieve the active credential using the legacy API-key helper name.

    Preference order:
    1. Environment variable SLCLI_API_KEY
    2. Active profile and its selected credential store
    """
    return get_api_key_resolution().value


def get_auth_headers(
    credential: str, auth_scheme: str = "api-key", content_type: str = ""
) -> Dict[str, str]:
    """Build SystemLink request headers for an API key or bearer token."""
    headers = {
        "User-Agent": "SystemLink-CLI/1.0 (cross-platform)",
    }
    if auth_scheme == "bearer":
        headers["Authorization"] = f"Bearer {credential}"
    elif auth_scheme == "api-key":
        headers["x-ni-api-key"] = credential
    else:
        raise ValueError(f"Unsupported authentication scheme: {auth_scheme}")
    if content_type:
        headers["Content-Type"] = content_type
    return headers


def get_headers(content_type: str = "") -> Dict[str, str]:
    """Return headers for the active SystemLink authentication mode.

    Allows caller to override Content-Type. If content_type is None or empty, omit the header.
    """
    resolved = get_auth_resolution()
    return get_auth_headers(resolved.value, resolved.scheme, content_type)


def get_route_url(path: str, target: RouteTarget = "api") -> str:
    """Build a route URL from the configured API or Web Server base URL.

    Args:
        path: Route path, with or without a leading slash.
        target: Base URL to use, either ``api`` or ``web``.

    Returns:
        The fully qualified route URL.

    Raises:
        ValueError: If ``target`` is not a supported route target.
    """
    if target == "api":
        base_url = get_base_url_resolution().value
    elif target == "web":
        base_url = get_web_url()
    else:
        raise ValueError(f"Unsupported route target: {target}")
    return f"{base_url.rstrip('/')}/{path.lstrip('/')}"


def _is_profile_host(profile: Profile, server_uri: Optional[str]) -> bool:
    if not server_uri:
        return False

    def host(url: str) -> str:
        return urlparse(url if "://" in url else f"https://{url}").netloc.lower()

    target_host = host(server_uri)
    profile_hosts = {host(url) for url in (profile.server, profile.web_url) if url}
    return target_host in profile_hosts


def build_ssl_verify(
    server_uri: Optional[str], *, enabled: bool, strict_x509: bool = True
) -> Union[bool, str]:
    """Build the requests ``verify`` value for an operation against a server.

    No profile is consulted; callers that follow profile policy should use
    ``profile_ssl_verify`` or ``active_profile_ssl_verify`` instead.

    Args:
        server_uri: Server the operation connects to; selects managed trust.
        enabled: Whether the operation verifies TLS certificates.
        strict_x509: Whether CA bundle verification applies OpenSSL's strict
            X.509 checks. OS trust store verification is unaffected.

    Returns:
        ``False`` when ``enabled`` is false or ``SLCLI_SSL_VERIFY`` disables
        verification; otherwise a managed PEM path for an accepted certificate,
        a configured CA bundle path, or ``True`` for OS/certifi verification.
        Bundle paths are ``NonStrictX509Bundle`` values when ``strict_x509`` is false.
    """
    env = os.environ.get("SLCLI_SSL_VERIFY")
    if not enabled or (env is not None and env.lower() in ("0", "false", "no")):
        return False

    ssl_verify = _build_verified_ssl_verify(server_uri)
    if isinstance(ssl_verify, str) and not strict_x509:
        return ssl_trust.NonStrictX509Bundle(ssl_verify)
    return ssl_verify


def _build_verified_ssl_verify(server_uri: Optional[str]) -> Union[bool, str]:
    if server_uri:
        try:
            from .ssl_trust import get_managed_trust_path

            managed_path = get_managed_trust_path(server_uri)
            if managed_path is not None:
                return str(managed_path)
        except (OSError, ValueError):
            pass

    requests_ca_bundle = os.environ.get("REQUESTS_CA_BUNDLE")
    if requests_ca_bundle:
        return requests_ca_bundle

    ssl_cert_file = os.environ.get("SSL_CERT_FILE")
    if ssl_cert_file and not ssl_trust.OS_TRUST_INJECTED:
        return ssl_cert_file

    return True


def profile_ssl_verify(server_uri: Optional[str], profile: Profile) -> Union[bool, str]:
    """Return the requests ``verify`` value for a server under a profile's TLS policy.

    The profile's ``ssl-verify: false`` and ``x509-strict: false`` settings apply
    only to its own server and Web UI hosts, so they never weaken connections to
    other servers.

    Args:
        server_uri: Server the operation connects to.
        profile: Profile whose policy applies.

    Returns:
        The requests ``verify`` value from ``build_ssl_verify``.
    """
    is_profile_host = _is_profile_host(profile, server_uri)
    return build_ssl_verify(
        server_uri,
        enabled=profile.ssl_verify or not is_profile_host,
        strict_x509=profile.x509_strict or not is_profile_host,
    )


def active_profile_ssl_verify(server_uri: str) -> Union[bool, str]:
    """Return the requests ``verify`` value for a server under the active profile.

    Args:
        server_uri: URL actually being requested. The profile's ``ssl-verify``
            opt-out only applies when this URL belongs to the profile's hosts.

    Returns:
        The requests ``verify`` value from ``profile_ssl_verify``, or from
        ``build_ssl_verify`` with verification enabled when no profile is configured.
    """
    try:
        from .profiles import get_active_profile

        profile = get_active_profile()
    except (FileNotFoundError, json.JSONDecodeError, KeyError, AttributeError):
        profile = None
    if profile is None:
        return build_ssl_verify(server_uri, enabled=True)
    return profile_ssl_verify(server_uri, profile)


def get_workspace_id_by_name(name: str) -> str:
    """Return the workspace id for a given workspace name (case-sensitive). Raises if not found."""
    ws_map = get_workspace_map()
    for ws_id, ws_name in ws_map.items():
        if ws_name == name:
            return ws_id
    raise ValueError(f"Workspace name '{name}' not found.")


def get_workspace_map() -> Dict[str, str]:
    """Get a mapping of workspace IDs to names.

    Fetches all workspaces using pagination (max 100 per request).

    Returns:
        Dictionary mapping workspace ID to workspace name
    """
    try:
        workspace_map: Dict[str, str] = {}
        skip = 0
        page_size = 100  # API max take is 100

        while True:
            url = f"{get_base_url()}/niuser/v1/workspaces?take={page_size}&skip={skip}"
            resp = make_api_request("GET", url, payload=None, handle_errors=False)
            data = resp.json()
            workspaces = data.get("workspaces", [])

            # Add workspaces from this page to the map
            for ws in workspaces:
                if ws.get("id"):
                    workspace_map[ws.get("id")] = ws.get("name")

            # Check if we got all workspaces
            total_count = data.get("totalCount", 0)
            if skip + len(workspaces) >= total_count:
                break

            skip += page_size

        return workspace_map
    except Exception:
        return {}


# --- File I/O Utilities ---
def load_json_file(filepath: str) -> Any:
    """Load and parse JSON file with consistent error handling.

    Args:
        filepath: Path to JSON file to load

    Returns:
        Parsed JSON data (dict or list or any JSON value)

    Raises:
        click.ClickException: If file cannot be loaded or parsed
    """
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        click.echo(f"✗ File not found: {filepath}", err=True)
        sys.exit(ExitCodes.NOT_FOUND)
    except json.JSONDecodeError as exc:
        click.echo(f"✗ Invalid JSON in file {filepath}: {exc}", err=True)
        sys.exit(ExitCodes.INVALID_INPUT)
    except Exception as exc:
        click.echo(f"✗ Error reading file {filepath}: {exc}", err=True)
        sys.exit(ExitCodes.GENERAL_ERROR)


def save_json_file(
    data: Any, filepath: str, custom_serializer: Optional[Callable[[Any], Any]] = None
) -> None:
    """Save data to JSON file with consistent formatting and error handling.

    Args:
        data: Data to save as JSON
        filepath: Path where to save the JSON file
        custom_serializer: Optional custom JSON serializer function
    """

    def _default_json_serializer(obj: Any) -> Any:
        """Default JSON serializer for common types."""
        if isinstance(obj, (datetime.datetime, datetime.date)):
            return obj.isoformat()
        return str(obj)

    serializer = custom_serializer or _default_json_serializer

    try:
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, default=serializer)
    except Exception as exc:
        click.echo(f"✗ Error writing file {filepath}: {exc}", err=True)
        sys.exit(ExitCodes.GENERAL_ERROR)


# --- API Request Utilities ---
def make_api_request(
    method: str,
    url: str,
    payload: Optional[Union[Dict[str, Any], List[Any]]] = None,
    headers: Optional[Dict[str, str]] = None,
    handle_errors: bool = True,
    files: Optional[Dict[str, Any]] = None,
    data: Optional[Dict[str, Any]] = None,
    stream: bool = False,
    credential: Optional[str] = None,
    auth_scheme: Optional[str] = None,
    timeout: Optional[Union[float, Tuple[float, Optional[float]]]] = (10.0, 60.0),
) -> requests.Response:
    """Make API request with consistent error handling and configuration.

    Args:
        method: HTTP method (GET, POST, etc.)
        url: API endpoint URL
        payload: Request payload for POST/PUT requests (JSON body)
        headers: Additional headers (will be merged with default headers)
        handle_errors: Whether to handle errors with consistent formatting
        files: Files to upload (for multipart form data)
        data: Form data (for multipart requests, used with files)
        stream: Whether to stream the response (for large file downloads)
        credential: Optional explicit credential for this request. When omitted, the active
            credential is resolved from configuration.
        auth_scheme: Authentication scheme for an explicit credential.
        timeout: Socket timeout in seconds, or a (connect, read) pair. Defaults to
            10 seconds to connect and 60 seconds between reads. A None read timeout
            waits indefinitely for response data; None disables both timeouts.

    Returns:
        Response object

    Raises:
        Handled via handle_api_error() if handle_errors=True
    """
    try:
        # Merge provided headers with default headers
        default_headers = (
            get_auth_headers(credential, auth_scheme or "api-key")
            if credential is not None
            else get_headers()
        )
        if headers:
            default_headers.update(headers)

        # For multipart file uploads, remove Content-Type to let requests set it
        if files:
            default_headers.pop("Content-Type", None)

        ssl_verify = active_profile_ssl_verify(url)

        with use_standard_ssl_context(ssl_verify):
            if method.upper() == "GET":
                resp = requests.get(
                    url,
                    headers=default_headers,
                    verify=ssl_verify,
                    stream=stream,
                    timeout=timeout,
                )
            elif method.upper() == "POST":
                if files:
                    # Multipart file upload
                    resp = requests.post(
                        url,
                        headers=default_headers,
                        files=files,
                        data=data,
                        verify=ssl_verify,
                        stream=stream,
                        timeout=timeout,
                    )
                else:
                    resp = requests.post(
                        url,
                        headers=default_headers,
                        json=payload,
                        verify=ssl_verify,
                        stream=stream,
                        timeout=timeout,
                    )
            elif method.upper() == "PUT":
                resp = requests.put(
                    url, headers=default_headers, json=payload, verify=ssl_verify, timeout=timeout
                )
            elif method.upper() == "PATCH":
                resp = requests.patch(
                    url, headers=default_headers, json=payload, verify=ssl_verify, timeout=timeout
                )
            elif method.upper() == "DELETE":
                resp = requests.delete(
                    url, headers=default_headers, verify=ssl_verify, timeout=timeout
                )
            else:
                raise ValueError(f"Unsupported HTTP method: {method}")

        resp.raise_for_status()
        return resp

    except requests.RequestException as exc:
        if handle_errors:
            handle_api_error(exc)
            # This line is never reached due to sys.exit() in handle_api_error(),
            # but is needed for type checking
            return None  # type: ignore
        else:
            raise


def make_web_request(
    method: str,
    path: str,
    payload: Optional[Union[Dict[str, Any], List[Any]]] = None,
    headers: Optional[Dict[str, str]] = None,
    handle_errors: bool = True,
    files: Optional[Dict[str, Any]] = None,
    data: Optional[Dict[str, Any]] = None,
    stream: bool = False,
    credential: Optional[str] = None,
    auth_scheme: Optional[str] = None,
    timeout: Optional[Union[float, Tuple[float, Optional[float]]]] = (10.0, 60.0),
) -> requests.Response:
    """Make a request to a Web Server route using the configured Web URL.

    Args:
        method: HTTP method (GET, POST, etc.)
        path: Web Server route path, such as ``/niauth/v1/auth``.
        payload: Request payload for POST/PUT requests (JSON body)
        headers: Additional headers (will be merged with default headers)
        handle_errors: Whether to handle errors with consistent formatting
        files: Files to upload (for multipart form data)
        data: Form data (for multipart requests, used with files)
        stream: Whether to stream the response (for large file downloads)
        credential: Optional explicit credential for this request.
        auth_scheme: Authentication scheme for an explicit credential.
        timeout: Socket timeout or (connect, read) pair, as in make_api_request.

    Returns:
        Response object.
    """
    return make_api_request(
        method,
        get_route_url(path, target="web"),
        payload=payload,
        headers=headers,
        handle_errors=handle_errors,
        files=files,
        data=data,
        stream=stream,
        credential=credential,
        auth_scheme=auth_scheme,
        timeout=timeout,
    )


# --- Workspace Validation Utilities ---
def get_workspace_id_with_fallback(workspace_name: str) -> str:
    """Get workspace ID by name with fallback to original name if not found.

    This is a common pattern used across commands where workspace parameter
    can be either a name or an ID.

    Args:
        workspace_name: Workspace name or ID

    Returns:
        Workspace ID (validated name converted to ID, or original value as fallback)
    """
    try:
        return get_workspace_id_by_name(workspace_name)
    except (ValueError, Exception):
        # If workspace name lookup fails, use the original value as-is
        # This allows for direct workspace ID usage
        return workspace_name


def validate_workspace_access(workspace_name: str, warn_on_error: bool = True) -> str:
    """Validate workspace access with optional warning on failure.

    Args:
        workspace_name: Workspace name to validate
        warn_on_error: Whether to show warning if workspace not found

    Returns:
        Workspace ID if found, original name if not found
    """
    try:
        ws_id = get_workspace_id_by_name(workspace_name)
        if not isinstance(ws_id, str):
            raise ValueError("Workspace ID must be a string.")
        return ws_id
    except Exception:
        if warn_on_error:
            click.echo(
                f"✗ Warning: Workspace '{workspace_name}' not found, using as-is.",
                err=True,
            )
        return workspace_name


def sanitize_filename(name: str, fallback_prefix: str = "file") -> str:
    """Sanitize a name to create a safe filename.

    Removes invalid characters, converts spaces to hyphens, and makes lowercase.

    Args:
        name: The original name to sanitize
        fallback_prefix: Prefix to use if name is empty after sanitization

    Returns:
        A safe filename string
    """
    if not name:
        return fallback_prefix

    # Keep only alphanumeric characters, spaces, hyphens, and underscores
    safe_name = "".join(c for c in name if c.isalnum() or c in (" ", "-", "_")).rstrip()

    # Replace spaces with hyphens and convert to lowercase
    safe_name = safe_name.replace(" ", "-").lower()

    # Remove multiple consecutive hyphens
    import re

    safe_name = re.sub(r"-+", "-", safe_name)

    # Remove leading/trailing hyphens
    safe_name = safe_name.strip("-")

    # Return fallback if name becomes empty
    return safe_name if safe_name else fallback_prefix


def extract_error_type(error_name: str) -> str:
    """Extract a readable error type from a full class name.

    Args:
        error_name: Full error class name (e.g., "Skyline.WorkOrder.WorkflowNotFoundOrNoAccess")

    Returns:
        Short error type (e.g., "WorkflowNotFoundOrNoAccess")
    """
    if not error_name:
        return ""
    return error_name.split(".")[-1] if "." in error_name else error_name


def parse_inner_errors(inner_errors: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Parse inner errors from API response into a standardized format.

    Args:
        inner_errors: List of inner error objects from API response

    Returns:
        List of parsed error dictionaries with standardized keys
    """
    parsed_errors = []
    for inner_error in inner_errors:
        error_name = inner_error.get("name", "")
        error_message = inner_error.get("message", "Unknown error")
        resource_id = inner_error.get("resourceId", "")
        resource_type = inner_error.get("resourceType", "")

        parsed_errors.append(
            {
                "name": error_name,
                "type": extract_error_type(error_name),
                "message": error_message,
                "resource_id": resource_id,
                "resource_type": resource_type,
            }
        )

    return parsed_errors


def display_api_errors(
    operation_name: str, response_data: Dict[str, Any], detailed: bool = True
) -> None:
    """Display API errors in a consistent format.

    Args:
        operation_name: Name of the operation that failed
        response_data: API response data containing error information
        detailed: Whether to show detailed inner errors
    """
    import sys

    click.echo(f"✗ {operation_name}:", err=True)

    # Check for error structure
    error = response_data.get("error", {})
    if not error:
        # Fallback to simple message if no detailed error structure
        message = response_data.get("message", "Unknown error")
        click.echo(f"  {message}", err=True)
        sys.exit(ExitCodes.GENERAL_ERROR)

    # Display main error message
    main_message = error.get("message", "Unknown error")
    click.echo(f"  {main_message}", err=True)

    # Parse inner errors for detailed validation messages
    if detailed:
        inner_errors = error.get("innerErrors", [])
        if inner_errors:
            click.echo("  Detailed errors:", err=True)
            parsed_errors = parse_inner_errors(inner_errors)
            for parsed_error in parsed_errors:
                error_type = parsed_error["type"]
                error_message = parsed_error["message"]

                if error_type:
                    click.echo(f"    - {error_type}: {error_message}", err=True)
                else:
                    click.echo(f"    - {error_message}", err=True)

    sys.exit(ExitCodes.GENERAL_ERROR)
