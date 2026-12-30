"""HTTP requests that verify servers against a certificate file.

``slcli`` normally verifies servers with the operating system's certificate store
(see ``inject_os_trust``). When ``verify`` is a path, the file is used instead: each
session gets its own TLS context, so other connections are unaffected.
"""

import ssl
from typing import Any, Optional, Union

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .ssl_trust import (
    create_certificate_file_context,
    get_accepted_certificate_origin,
    get_ssl_server_origin,
)


class _TlsContextAdapter(HTTPAdapter):
    """Adapter that connects with a given TLS context, directly or through a proxy."""

    def __init__(self, tls_context: Optional[ssl.SSLContext], retry: Union[Retry, int]) -> None:
        self._tls_context = tls_context
        super().__init__(max_retries=retry)

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        kwargs["ssl_context"] = self._tls_context
        super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, proxy: str, **proxy_kwargs: Any) -> Any:
        proxy_kwargs["ssl_context"] = self._tls_context
        return super().proxy_manager_for(proxy, **proxy_kwargs)


class TlsSession(requests.Session):
    """Session with one fixed ``verify`` setting, safe to use alongside others.

    The user accepts a certificate for one server, so a session using one refuses to
    contact, or be redirected to, any other server.
    """

    def __init__(self, verify: Union[bool, str]) -> None:
        """Create a session.

        Args:
            verify: True for the default trust, False for none, or a certificate file path.
        """
        super().__init__()
        self.verify = verify
        self._only_origin: Optional[str] = None
        self._tls_context: Optional[ssl.SSLContext] = None
        if isinstance(verify, str):
            self._only_origin = get_accepted_certificate_origin(verify)
            self._tls_context = create_certificate_file_context(verify)
        self.mount_retry("https://", 0)

    def mount_retry(self, prefix: str, retry: Union[Retry, int]) -> None:
        """Use a retry policy for URLs under a prefix, keeping this session's TLS."""
        self.mount(prefix, _TlsContextAdapter(self._tls_context, retry))

    def request(self, *args: Any, **kwargs: Any) -> requests.Response:  # type: ignore[override]
        """Send a request with the session's ``verify`` setting."""
        # Without an explicit value, requests prefers REQUESTS_CA_BUNDLE to session.verify.
        kwargs.setdefault("verify", self.verify)
        return super().request(*args, **kwargs)

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        """Send one request; ``requests`` also calls this for every redirect."""
        if self._only_origin is not None:
            _require_origin(request.url or "", self._only_origin)
        return super().send(request, **kwargs)


def send_request(
    method: str, url: str, *, verify: Union[bool, str], **kwargs: Any
) -> requests.Response:
    """Send one request, like ``requests.request``, honoring a certificate file.

    Args:
        method: HTTP method.
        url: URL to request.
        verify: True for the default trust, False for none, or a certificate file path.
        **kwargs: Other ``requests.request`` arguments.
    """
    if isinstance(verify, str):
        with TlsSession(verify) as session:
            return session.request(method, url, **kwargs)
    response: requests.Response = getattr(requests, method.lower())(url, verify=verify, **kwargs)
    return response


def _require_origin(url: str, origin: str) -> None:
    try:
        url_origin = get_ssl_server_origin(url)
    except ValueError:
        url_origin = None
    if url_origin != origin:
        raise requests.exceptions.SSLError(
            f"Managed certificate trust is restricted to {origin}; "
            "cross-origin redirects are not allowed."
        )
