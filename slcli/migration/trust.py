"""Non-secret evidence that a run's profiles still identify the same servers."""

import hashlib
import socket
import ssl
from typing import Optional
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

_DEFAULT_PORTS = {"http": 80, "https": 443}
_TLS_TIMEOUT_SECONDS = 10.0


class ServerEvidence(BaseModel):
    """A server's normalized URL and, for HTTPS, its TLS leaf certificate fingerprint."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, frozen=True)

    url: str
    certificate_sha256: Optional[str] = None
    """None for HTTP or when the certificate could not be read."""


class ServerChangedError(Exception):
    """A profile now identifies a different server than when the run started."""


def normalize_url(url: str) -> str:
    """Return ``url`` with a lowercase scheme and host, no default port, and no trailing slash."""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if ":" in host:
        host = f"[{host}]"
    port = parts.port
    netloc = host if port is None or port == _DEFAULT_PORTS.get(scheme) else f"{host}:{port}"
    return f"{scheme}://{netloc}{parts.path.rstrip('/')}"


def certificate_sha256(url: str) -> Optional[str]:
    """Return the SHA-256 of the server's TLS leaf certificate, or None if unavailable.

    The certificate is read without validation: it is only compared with the one
    seen when the run started. Normal requests still validate TLS.
    """
    parts = urlsplit(url)
    if parts.scheme.lower() != "https" or not parts.hostname:
        return None
    address = (parts.hostname, parts.port or _DEFAULT_PORTS["https"])
    try:
        pem = ssl.get_server_certificate(address, timeout=_TLS_TIMEOUT_SECONDS)
    except (OSError, ssl.SSLError, socket.timeout):
        return None
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()


def collect_evidence(url: str) -> ServerEvidence:
    """Return the current evidence for the server at ``url``."""
    return ServerEvidence(url=normalize_url(url), certificate_sha256=certificate_sha256(url))


def verify_url(role: str, saved: ServerEvidence, url: str) -> None:
    """Require a profile to still point at the URL a run started against.

    Raises:
        ServerChangedError: If the profile now points at a different URL.
    """
    current = normalize_url(url)
    if saved.url != current:
        raise ServerChangedError(
            f"The {role} profile now points to {current}, but this run started "
            f"against {saved.url}. Restore the profile or start a new migration."
        )


def certificate_change(saved: ServerEvidence, current_sha256: Optional[str]) -> Optional[str]:
    """Describe a changed TLS certificate for the log, or return None if unchanged or unknown.

    A changed certificate at the same URL is expected after renewal, and TLS
    verification already decides whether it is trusted, so this is diagnostic only.
    """
    before = saved.certificate_sha256
    if before is None or current_sha256 is None or before == current_sha256:
        return None
    return f"SHA-256 {before[:16]}... -> {current_sha256[:16]}..."
