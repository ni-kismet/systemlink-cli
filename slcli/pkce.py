"""OAuth authorization-code flow with PKCE for Stratus."""

import base64
import hashlib
import html
import json
import secrets
import threading
import time
import weakref
import webbrowser
from _thread import LockType
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Mapping, Optional, Sequence, Tuple, Union
from urllib.parse import parse_qs, quote, urlencode, urlparse

import requests

from .credentials import CredentialStoreError, delete_credential, get_credential, set_credential
from .ssl_trust import use_standard_ssl_context
from .utils import profile_ssl_verify

if TYPE_CHECKING:
    from .profiles import Profile

TOKEN_SERVICE_PATH = "/nitoken/v1"
DEFAULT_SCOPES = ("openid", "profile", "email", "offline_access")
PKCE_TIMEOUT_SECONDS = 300
PKCE_CALLBACK_PORT = 9876
_refresh_token_locks_guard = threading.Lock()
_refresh_token_locks: "weakref.WeakValueDictionary[Tuple[str, str], LockType]" = (
    weakref.WeakValueDictionary()
)


def _get_refresh_token_lock(credential_id: str, credential_store: str) -> LockType:
    key = (credential_id, credential_store)
    with _refresh_token_locks_guard:
        lock = _refresh_token_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _refresh_token_locks[key] = lock
        return lock


_SYSTEMLINK_LOGO_DATA = base64.b64encode(
    Path(__file__).with_name("systemlink-logo.svg").read_bytes()
).decode("ascii")

_CALLBACK_BACKGROUND_SVG = """
<svg id="Layer_1" data-name="Layer 1" xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 2560 1444">
    <defs>
        <style>
            .cls-1 { fill: url(#linear-gradient); }
            .cls-2 { fill: #00ad7c; opacity: .12; }
        </style>
        <linearGradient id="linear-gradient" x1="-4361" y1="5785" x2="-4361" y2="8345" gradientTransform="translate(-5785 5083) rotate(90) scale(1 -1)" gradientUnits="userSpaceOnUse">
            <stop offset="0" stop-color="#00ad7c" />
            <stop offset=".05" stop-color="#01a479" />
            <stop offset=".37" stop-color="#0c6d68" />
            <stop offset=".65" stop-color="#14465c" />
            <stop offset=".87" stop-color="#192d54" />
            <stop offset="1" stop-color="#1b2552" />
        </linearGradient>
    </defs>
    <rect class="cls-1" width="2560" height="1444" />
    <path class="cls-2" d="M2560,1444c-189.63,0-377.4-37.35-552.59-109.92-175.2-72.57-334.38-178.93-468.47-313.02-134.09-134.09-240.45-293.27-313.02-468.47-72.57-175.19-109.92-362.97-109.92-552.59h1444v1444Z" />
    <path class="cls-2" d="M0,0v916.33c29.86,36.37,61.54,71.33,94.94,104.73,134.09,134.09,293.27,240.45,468.47,313.02 175.19,72.57,362.96,109.92,552.59,109.92s377.4-37.35,552.59-109.92c175.2-72.57,334.38-178.93,468.47-313.02 134.09-134.09,240.45-293.27,313.02-468.47 72.57-175.19 109.92-362.97 109.92-552.59H0Z" />
</svg>
""".strip()

_CALLBACK_PAGE_BACKGROUND = (
    'url("data:image/svg+xml,'
    + quote(_CALLBACK_BACKGROUND_SVG, safe="")
    + '") no-repeat center bottom / cover, '
    "linear-gradient(rgb(241, 241, 242), rgba(241, 241, 242, 0))"
)

_CALLBACK_PAGE_CSS = """
:root {
    color: #161617;
    font-family: "Source Sans Pro", "Source Sans Pro Fallback", Arial, sans-serif;
    font-size: 14px;
    font-weight: 400;
}

* {
    box-sizing: border-box;
}

html,
body {
    min-height: 100%;
    margin: 0;
}

body {
    background: #1b2552;
}

.page-shell {
    align-items: center;
    display: flex;
    justify-content: center;
    min-height: 100vh;
    padding: 32px;
}

.card {
    align-items: center;
    background: #ffffff;
    border: 1px solid #d9d9da;
    display: flex;
    flex-direction: column;
    justify-content: center;
    max-width: 480px;
    min-height: 376px;
    padding: 32px;
    text-align: center;
    width: 100%;
}

.brand-logo {
    display: block;
    height: 72px;
    margin-bottom: 26px;
    object-fit: contain;
    width: 144px;
}

.status-icon {
    border: 2px solid;
    border-radius: 50%;
    height: 48px;
    margin-bottom: 18px;
    position: relative;
    width: 48px;
}

.status-icon.success {
    border-color: #00844a;
}

.status-icon.success span {
    border-bottom: 3px solid #00844a;
    border-left: 3px solid #00844a;
    height: 11px;
    left: 13px;
    position: absolute;
    top: 12px;
    transform: rotate(-45deg);
    width: 19px;
}

.status-icon.error {
    border-color: #c62828;
}

.status-icon.error::before,
.status-icon.error::after {
    background: #c62828;
    content: "";
    height: 3px;
    left: 11px;
    position: absolute;
    top: 20px;
    transform: rotate(45deg);
    width: 22px;
}

.status-icon.error::after {
    transform: rotate(-45deg);
}

h1 {
    font-size: 24px;
    font-weight: 400;
    line-height: 1.2;
    margin: 0 0 10px;
}

.message {
    color: #434445;
    font-size: 16px;
    line-height: 1.45;
    margin: 0;
    max-width: 340px;
}

.close-hint {
    border-top: 1px solid #d9d9da;
    color: #606162;
    font-size: 14px;
    line-height: 1.4;
    margin: 26px 0 0;
    padding-top: 18px;
    width: 100%;
}

@media (max-width: 560px) {
    .page-shell {
        padding: 16px;
    }

    .card {
        min-height: 344px;
        padding: 28px 24px;
    }
}
"""


def _render_callback_page(message: str, success: bool) -> bytes:
    """Render the self-contained browser page shown after the PKCE callback."""
    status_class = "success" if success else "error"
    heading = "Login complete" if success else "Login callback unavailable"
    icon = f'<div class="status-icon {status_class}" aria-hidden="true"><span></span></div>'
    close_hint = (
        '<p class="close-hint">You can close this browser tab and return to slcli.</p>'
        if success
        else ""
    )
    return f"""<!doctype html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="color-scheme" content="light">
    <title>{heading} | SystemLink</title>
    <style>{_CALLBACK_PAGE_CSS}</style>
</head>
<body>
    <main class="page-shell" style='background: {_CALLBACK_PAGE_BACKGROUND};'>
        <section class="card" aria-labelledby="page-title">
            <img
                class="brand-logo"
                src="data:image/svg+xml;base64,{_SYSTEMLINK_LOGO_DATA}"
                alt="SystemLink"
            >
            {icon}
            <h1 id="page-title">{heading}</h1>
            <p class="message" role="status">{html.escape(message)}</p>
            {close_hint}
        </section>
    </main>
</body>
</html>""".encode("utf-8")


class PkceError(RuntimeError):
    """Raised when the prototype PKCE flow cannot complete."""


@dataclass(frozen=True)
class PkceLoginResult:
    """Credentials returned by a successful PKCE login."""

    access_token: str
    refresh_token: Optional[str]
    expires_at: Optional[float] = None


@dataclass(frozen=True)
class PkceTokenResolution:
    """A usable bearer token and its credential-store provenance."""

    access_token: str
    source: str


class _CallbackServer(HTTPServer):
    callback_params: Optional[Dict[str, list[str]]] = None
    expected_state: Optional[str] = None


class _CallbackHandler(BaseHTTPRequestHandler):
    """Receive one OAuth callback without logging its query string."""

    def do_GET(self) -> None:  # noqa: N802
        """Capture callback parameters and display a completion page."""
        parsed = urlparse(self.path)
        if parsed.path != "/callback":
            self._respond(404, "The login callback path was not found.")
            return

        callback_params = parse_qs(parsed.query, keep_blank_values=True)
        self.server.callback_params = callback_params  # type: ignore[attr-defined]
        expected_state = self.server.expected_state  # type: ignore[attr-defined]
        status, message = _callback_response(callback_params, expected_state)
        self._respond(status, message)

    def log_message(self, format: str, *args: Any) -> None:
        """Keep authorization codes and errors out of stderr logs."""

    def _respond(self, status: int, message: str) -> None:
        body = _render_callback_page(message, status == 200)
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; img-src data:",
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)


def generate_pkce_pair() -> tuple[str, str]:
    """Return a fresh PKCE verifier and its S256 challenge."""
    verifier = secrets.token_urlsafe(32)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def build_authorization_url(
    authorization_url: str,
    client_id: str,
    redirect_uri: str,
    state: str,
    code_challenge: str,
    scopes: Sequence[str],
) -> str:
    """Build a standards-compliant authorization URL."""
    parsed = urlparse(authorization_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise PkceError("Authorization endpoint must be an absolute HTTP(S) URL.")

    query = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": " ".join(scopes),
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    separator = "&" if parsed.query else "?"
    return f"{authorization_url}{separator}{urlencode(query)}"


def _service_url(web_url: str, suffix: str) -> str:
    """Build a Token Service URL proxied by the configured Web UI host."""
    return f"{web_url.rstrip('/')}{TOKEN_SERVICE_PATH}{suffix}"


def _response_json(response: requests.Response, description: str) -> Mapping[str, Any]:
    """Read a JSON object without exposing response credentials in errors."""
    try:
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise PkceError(f"{description} failed: {exc}") from exc
    if not isinstance(payload, dict):
        raise PkceError(f"{description} returned an invalid response.")
    return payload


def _request_token(
    web_url: str, data: Dict[str, str], description: str, ssl_verify: bool | str
) -> Mapping[str, Any]:
    """Request a token using the configured TLS verification policy."""
    try:
        with use_standard_ssl_context(ssl_verify):
            response = requests.post(
                _service_url(web_url, "/token"),
                data=data,
                headers={"Accept": "application/json"},
                verify=ssl_verify,
                timeout=30,
            )
        return _response_json(response, description)
    except requests.RequestException as exc:
        raise PkceError(f"{description} failed: {exc}") from exc


def _token_expiry(payload: Mapping[str, Any]) -> Optional[float]:
    """Convert a token response's lifetime to an absolute expiry time."""
    expires_in = payload.get("expires_in")
    if isinstance(expires_in, (int, float)) and expires_in > 0:
        return time.time() + float(expires_in)
    return None


def _token_result(payload: Mapping[str, Any]) -> PkceLoginResult:
    """Validate a token response for direct bearer authentication."""
    access_token = payload.get("access_token")
    if not isinstance(access_token, str) or not access_token:
        raise PkceError("Token response did not contain an access token.")
    refresh_token = payload.get("refresh_token")
    if refresh_token is not None and (not isinstance(refresh_token, str) or not refresh_token):
        raise PkceError("Token response contained an invalid refresh token.")
    return PkceLoginResult(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=_token_expiry(payload),
    )


def _single_callback_value(params: Mapping[str, list[str]], name: str) -> Optional[str]:
    """Return one callback query value when present."""
    values = params.get(name)
    return values[0] if values else None


def _callback_response(
    params: Mapping[str, list[str]], expected_state: Optional[str]
) -> tuple[int, str]:
    """Return the browser response for a received OAuth callback."""
    if _single_callback_value(params, "state") != expected_state:
        return 400, "The login callback could not be verified."
    if _single_callback_value(params, "error"):
        return 400, "SystemLink sign-in was denied."
    if not _single_callback_value(params, "code"):
        return 400, "The login callback did not contain an authorization code."
    return 200, "Your SystemLink sign-in was successful."


def _wait_for_callback(server: _CallbackServer, timeout_seconds: int) -> Mapping[str, list[str]]:
    """Serve the loopback callback until completion or timeout."""
    deadline = time.monotonic() + timeout_seconds
    server.timeout = 0.5
    while server.callback_params is None and time.monotonic() < deadline:
        server.handle_request()
    if server.callback_params is None:
        raise PkceError("Login timed out waiting for the browser callback.")
    return server.callback_params


def perform_pkce_login(
    web_url: str,
    client_id: str,
    scopes: Sequence[str] = DEFAULT_SCOPES,
    timeout_seconds: int = PKCE_TIMEOUT_SECONDS,
    callback_port: int = PKCE_CALLBACK_PORT,
    *,
    ssl_verify: Union[bool, str],
) -> PkceLoginResult:
    """Run the browser PKCE flow and return credentials for bearer requests.

    Args:
        web_url: SystemLink Web UI base URL.
        client_id: Registered public OAuth client ID.
        scopes: OAuth scopes requested during authorization.
        timeout_seconds: Maximum time to wait for the browser callback.
        callback_port: Loopback callback port; zero selects an ephemeral port.
        ssl_verify: TLS ``verify`` value for the token exchange. Browser TLS policy
            is controlled by the browser.

    Returns:
        Credentials returned by the authorization-code token exchange.

    Raises:
        PkceError: If inputs are invalid, authorization fails, or token exchange fails.
    """
    if not client_id.strip():
        raise PkceError("PKCE client ID cannot be empty.")
    if not scopes:
        raise PkceError("At least one PKCE scope is required.")
    if timeout_seconds <= 0:
        raise PkceError("PKCE timeout must be greater than zero.")
    if not 0 <= callback_port <= 65535:
        raise PkceError("PKCE callback port must be between 0 and 65535.")

    verifier, challenge = generate_pkce_pair()
    state = secrets.token_urlsafe(32)
    try:
        server = _CallbackServer(("127.0.0.1", callback_port), _CallbackHandler)
        server.expected_state = state
    except OSError as exc:
        raise PkceError(f"Could not bind the PKCE callback port {callback_port}: {exc}") from exc
    try:
        port = int(server.server_address[1])
        redirect_uri = f"http://127.0.0.1:{port}/callback"
        authorization_url = build_authorization_url(
            _service_url(web_url, "/authorize"),
            client_id,
            redirect_uri,
            state,
            challenge,
            scopes,
        )
        if not webbrowser.open(authorization_url, new=2):
            raise PkceError("Could not open the default browser for login.")

        callback = _wait_for_callback(server, timeout_seconds)
    finally:
        server.server_close()

    returned_state = _single_callback_value(callback, "state")
    if returned_state != state:
        raise PkceError("Login callback state did not match the request.")

    callback_error = _single_callback_value(callback, "error")
    if callback_error:
        description = _single_callback_value(callback, "error_description")
        suffix = f": {description}" if description else ""
        raise PkceError(f"Authorization was denied ({callback_error}){suffix}.")

    code = _single_callback_value(callback, "code")
    if not code:
        raise PkceError("Login callback did not contain an authorization code.")

    token_payload = _request_token(
        web_url,
        {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
        "Token exchange",
        ssl_verify,
    )
    return _token_result(token_payload)


def save_pkce_credentials(
    profile_id: str,
    access_token: str,
    refresh_token: Optional[str],
    expires_at: Optional[float] = None,
    store: str = "os",
) -> None:
    """Persist a profile's PKCE tokens as one credential-store item."""
    bundle = json.dumps(
        {
            "access-token": access_token,
            "refresh-token": refresh_token,
            "access-expires-at": expires_at,
        }
    )
    try:
        set_credential(profile_id, "pkce", bundle, store)
    except CredentialStoreError as exc:
        raise PkceError(f"Could not store PKCE credentials: {exc}") from exc


def get_pkce_access_token(profile_id: str, store: str = "os") -> Optional[str]:
    """Return a stored, non-expired PKCE access token, if one exists."""
    try:
        bundle_text = get_credential(profile_id, "pkce", store)
    except CredentialStoreError as exc:
        raise PkceError(f"Could not read PKCE credentials: {exc}") from exc
    if not bundle_text:
        return None
    try:
        bundle = json.loads(bundle_text)
        if not isinstance(bundle, dict):
            raise ValueError("PKCE credential bundle must be an object")
        access_token = bundle.get("access-token")
        if access_token is not None and not isinstance(access_token, str):
            raise ValueError("PKCE access token must be a string")
        expires_at = bundle.get("access-expires-at")
        if expires_at is not None:
            import math

            expiry = float(expires_at)
            if isinstance(expires_at, bool) or not math.isfinite(expiry):
                raise ValueError("PKCE expiry must be finite")
            if access_token and expiry <= time.time() + 60:
                return None
        return access_token
    except (TypeError, ValueError, OverflowError, json.JSONDecodeError) as exc:
        raise PkceError(
            "Stored PKCE credentials are invalid. Run 'slcli login --auth pkce'."
        ) from exc


def refresh_pkce_credentials(
    profile_id: str,
    web_url: str,
    client_id: str,
    store: str = "os",
    *,
    ssl_verify: Union[bool, str],
) -> PkceLoginResult:
    """Refresh a profile's bearer credentials and persist rotated tokens.

    Prefer ``resolve_pkce_token``, which derives ``ssl_verify`` from the owning profile.

    Args:
        profile_id: Stable credential identity of the profile.
        web_url: Web Server URL hosting the token service.
        client_id: OAuth client identifier.
        store: Credential store used for reading and persisting tokens.
        ssl_verify: TLS setting for the token request, from
            ``profile_ssl_verify(web_url, profile)`` for the owning profile.

    Returns:
        The refreshed token bundle.

    Raises:
        PkceError: Credentials cannot be read, refreshed, or persisted.
    """
    try:
        bundle_text = get_credential(profile_id, "pkce", store)
    except Exception as exc:
        raise PkceError("Could not read PKCE credentials from the configured store.") from exc
    try:
        bundle = json.loads(bundle_text) if bundle_text else {}
        if not isinstance(bundle, dict):
            raise ValueError("PKCE credential bundle must be an object")
        refresh_token = bundle.get("refresh-token")
        if refresh_token is not None and not isinstance(refresh_token, str):
            raise ValueError("PKCE refresh token must be a string")
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise PkceError(
            "Stored PKCE credentials are invalid. Run 'slcli login --auth pkce'."
        ) from exc
    if not refresh_token:
        raise PkceError("No PKCE refresh token is available.")

    payload = _request_token(
        web_url,
        {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": refresh_token,
        },
        "Token refresh",
        ssl_verify,
    )
    result = _token_result(payload)
    refresh_token_to_save = result.refresh_token or refresh_token
    save_pkce_credentials(
        profile_id, result.access_token, refresh_token_to_save, result.expires_at, store
    )
    return result


def resolve_pkce_token(profile: "Profile", emit_error: bool = True) -> PkceTokenResolution:
    """Resolve a cached bearer token or refresh and persist its replacement.

    Args:
        profile: Profile owning the credentials and refresh configuration.
        emit_error: Include profile-specific login guidance when unavailable.

    Returns:
        A usable access token with its store and cached or refreshed provenance.

    Raises:
        PkceError: Credentials cannot be read or no usable token can be resolved.
    """
    with _get_refresh_token_lock(profile.credential_id, profile.credential_store):
        access_token = get_pkce_access_token(profile.credential_id, profile.credential_store)
        if access_token:
            return PkceTokenResolution(access_token, f"{profile.credential_store}:pkce")
        if profile.web_url and profile.pkce_client_id:
            try:
                refreshed = refresh_pkce_credentials(
                    profile.credential_id,
                    profile.web_url,
                    profile.pkce_client_id,
                    profile.credential_store,
                    ssl_verify=profile_ssl_verify(profile.web_url, profile),
                )
            except PkceError:
                pass
            else:
                return PkceTokenResolution(
                    refreshed.access_token, f"{profile.credential_store}:pkce-refresh"
                )
    if emit_error:
        raise PkceError(
            f"PKCE bearer token for profile '{profile.name}' is unavailable. "
            f"Run 'slcli login --profile {profile.name} --auth pkce' again."
        )
    raise PkceError("PKCE bearer token not found.")


def delete_pkce_credentials(profile_id: str, store: str = "os") -> None:
    """Delete a profile's PKCE credential bundle."""
    try:
        delete_credential(profile_id, "pkce", store)
    except CredentialStoreError as exc:
        raise PkceError(f"Could not delete PKCE credentials: {exc}") from exc
