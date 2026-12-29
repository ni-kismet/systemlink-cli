"""Profile-explicit SystemLink connections for migration operations."""

import logging
import ssl
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any, Dict, Iterable, Optional, Union
from urllib.parse import urlparse

import click
import requests
from requests.adapters import HTTPAdapter
from urllib3.connectionpool import ConnectionPool
from urllib3.response import BaseHTTPResponse
from urllib3.util.retry import Retry

from slcli.profiles import Profile, ProfileConfig
from slcli.ssl_trust import (
    check_managed_origin,
    create_request_tls_context,
    get_managed_origin,
)
from slcli.utils import get_auth_headers, profile_ssl_verify, resolve_profile_auth

_logger = logging.getLogger(__name__)


class LoggingRetry(Retry):
    """Retry policy that logs every retry decision to the migration log."""

    def increment(
        self,
        method: Optional[str] = None,
        url: Optional[str] = None,
        response: Optional[BaseHTTPResponse] = None,
        error: Optional[Exception] = None,
        _pool: Optional[ConnectionPool] = None,
        _stacktrace: Optional[TracebackType] = None,
    ) -> "LoggingRetry":
        """Log the retry decision, then defer to :class:`Retry`."""
        reason = f"status={response.status}" if response is not None else type(error).__name__
        try:
            retry = super().increment(method, url, response, error, _pool, _stacktrace)
        except Exception:
            _logger.warning(
                "HTTP retry exhausted: %s %s %s",
                method,
                url,
                reason,
            )
            raise
        _logger.warning(
            "HTTP retry: %s %s %s attempt=%d backoff=%.1fs",
            method,
            url,
            reason,
            len(retry.history),
            retry.get_backoff_time(),
        )
        return retry


_DEFAULT_RETRY = LoggingRetry(
    total=5,
    backoff_factor=0.5,
    status_forcelist=(429, 500, 502, 503, 504),
    allowed_methods=frozenset({"GET"}),
    respect_retry_after_header=True,
    raise_on_status=False,
)
# Policy for read-only queries, including POST query endpoints, which are safe to replay.
_QUERY_RETRY = _DEFAULT_RETRY.new(allowed_methods=frozenset({"GET", "POST"}))

# Policy for destination writes. Only failures where the server did not process the
# request are retried: refused connections and explicit 429/503 back-pressure. Read
# timeouts and other 5xx responses are ambiguous and are never replayed.
_WRITE_RETRY = LoggingRetry(
    total=5,
    connect=5,
    read=0,
    other=0,
    backoff_factor=1.0,
    status_forcelist=(429, 503),
    allowed_methods=None,
    respect_retry_after_header=True,
    raise_on_status=False,
)


class _ConnectionAdapter(HTTPAdapter):
    """Adapter that connects with its session's TLS context, directly or by proxy."""

    def __init__(self, retry: Retry, tls_context: Optional[ssl.SSLContext]) -> None:
        self._tls_options: Dict[str, Any] = (
            {} if tls_context is None else {"ssl_context": tls_context}
        )
        super().__init__(max_retries=retry)

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        kwargs.update(self._tls_options)
        super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, proxy: str, **proxy_kwargs: Any) -> Any:
        proxy_kwargs.update(self._tls_options)
        return super().proxy_manager_for(proxy, **proxy_kwargs)


class _ProfileSession(requests.Session):
    """Session bound to one TLS verification setting, safe to use alongside others."""

    def __init__(self, ssl_verify: Union[bool, str]) -> None:
        """Bind the session, giving an explicit CA bundle its own TLS context."""
        super().__init__()
        self.verify = ssl_verify
        self._managed_origin: Optional[str] = None
        self._tls_context: Optional[ssl.SSLContext] = None
        if isinstance(ssl_verify, str):
            self._managed_origin = get_managed_origin(ssl_verify)
            self._tls_context = create_request_tls_context(self._managed_origin)

    def mount_retry(self, prefix: str, retry: Retry) -> None:
        """Send URLs under a prefix with a retry policy and this session's TLS."""
        self.mount(prefix, _ConnectionAdapter(retry, self._tls_context))

    def request(self, *args: Any, **kwargs: Any) -> requests.Response:  # type: ignore[override]
        """Send a request with the session's verification setting."""
        # Without an explicit value, requests prefers REQUESTS_CA_BUNDLE to session.verify.
        kwargs.setdefault("verify", self.verify)
        return super().request(*args, **kwargs)

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        """Send one request or redirect, keeping managed trust within its origin."""
        if self._managed_origin is not None:
            check_managed_origin(self._managed_origin, request.url or "")
        return super().send(request, **kwargs)


@dataclass(frozen=True)
class MigrationConnection:
    """Endpoint, authentication, TLS, and read-only settings from a named profile."""

    profile_name: str
    base_url: str
    headers: Dict[str, str] = field(repr=False)
    ssl_verify: Union[bool, str] = True
    readonly: bool = False

    @property
    def hostname(self) -> str:
        """Return the hostname that identifies this server in migration annotations."""
        return urlparse(self.base_url).hostname or self.base_url

    def create_session(self, query_paths: Iterable[str] = ()) -> requests.Session:
        """Return a session bound to this connection's credentials and TLS.

        Requests are matched to a retry policy by URL prefix. URLs under any
        ``query_paths`` entry use the query policy, which replays POST requests.
        All other URLs use the default policy, which never replays POST requests.

        Args:
            query_paths: Route prefixes relative to ``base_url`` whose POST requests
                are read-only queries, such as ``"nitestmonitor/v2/query-"``.
        """
        session = self._session(_DEFAULT_RETRY)
        base = self.base_url.rstrip("/")
        for path in query_paths:
            session.mount_retry(f"{base}/{path.lstrip('/')}", _QUERY_RETRY)
        return session

    def create_write_session(self) -> requests.Session:
        """Return a session for non-idempotent writes that never replays ambiguous failures."""
        return self._session(_WRITE_RETRY)

    def _session(self, retry: Retry) -> _ProfileSession:
        session = _ProfileSession(self.ssl_verify)
        session.headers.update(self.headers)
        session.mount_retry("https://", retry)
        session.mount_retry("http://", retry)
        return session


def _require(value: Optional[str], profile: Profile, description: str) -> str:
    if not value:
        raise click.ClickException(f"Profile '{profile.name}' does not define {description}")
    return value


def _load_profile(profile_name: str, config: Optional[ProfileConfig]) -> Profile:
    profile = (config or ProfileConfig.load()).get_profile(profile_name)
    if profile is None:
        raise click.ClickException(f"Profile '{profile_name}' not found")
    return profile


def _base_url(profile: Profile) -> str:
    # PKCE bearer tokens are accepted by the Web Server route, not the API route.
    if profile.auth_mode == "pkce":
        return _require(profile.web_url, profile, "a Web UI URL").rstrip("/")
    return _require(profile.server, profile, "a server URL").rstrip("/")


def migration_base_url(profile_name: str, config: Optional[ProfileConfig] = None) -> str:
    """Return the URL a profile's migration requests use, without resolving credentials.

    Args:
        profile_name: Name of the profile to read.
        config: Profile configuration; loaded from the user config when None.
    """
    return _base_url(_load_profile(profile_name, config))


def resolve_migration_connection(
    profile_name: str, config: Optional[ProfileConfig] = None
) -> MigrationConnection:
    """Resolve one named profile as a unit.

    The current profile, ``SLCLI_PROFILE``, and ``SLCLI_API_URL``/``_API_KEY``/
    ``_WEB_URL`` environment overrides are deliberately ignored, including during
    PKCE token refresh. TLS follows normal CLI policy for this profile:
    ``SLCLI_SSL_VERIFY``, the profile's ``ssl-verify``, managed trust, CA bundles.

    Args:
        profile_name: Name of the profile to resolve.
        config: Profile configuration; loaded from the user config when None.
    """
    profile = _load_profile(profile_name, config)
    base_url = _base_url(profile)

    # For PKCE, base_url is the Web URL, so refresh and requests share one TLS setting.
    ssl_verify = profile_ssl_verify(base_url, profile)
    auth = resolve_profile_auth(profile)
    if auth is None:
        raise click.ClickException(f"Profile '{profile.name}' does not define an API key")
    headers = get_auth_headers(auth.value, auth.scheme)
    return MigrationConnection(profile.name, base_url, headers, ssl_verify, profile.readonly)
