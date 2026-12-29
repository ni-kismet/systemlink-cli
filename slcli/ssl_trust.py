"""Which server certificates slcli trusts.

A server is verified in one of two ways:

- OS store (default): ``inject_os_trust`` runs once at startup and replaces
  ``ssl.SSLContext`` with ``truststore``'s, so all Python code uses the operating
  system's certificates, including corporate roots.
- Certificate file: only the certificates in one PEM file are trusted, not the OS
  store. ``create_certificate_file_context`` builds the TLS context for this, and
  ``tls_requests`` sends requests with it.

There are two kinds of certificate file, and they are trusted for different reasons:

- Accepted certificate: the user was shown its fingerprint and approved it for one server,
  at login or with ``config trust add``. It is the server's own certificate or its CA.
  That approval is the reason to trust it, so it need not be a root or pass strict
  checks. It is never used for another origin (scheme, host, and port). slcli saves it
  in its ``trust`` directory.
- CA bundle: configured with, for example, ``REQUESTS_CA_BUNDLE``. It can vouch for any
  server, none of which the user approved individually, so Python's usual checks apply.

Environment Variables:
    SLCLI_DISABLE_OS_TRUST=1  -> Skip injection entirely (use certifi)
    SLCLI_FORCE_OS_TRUST=1    -> Raise on any injection failure (fail fast)
    SLCLI_DEBUG_OS_TRUST=1    -> Print traceback on injection errors
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import ssl
import sys
import traceback
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import idna
from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization

OS_TRUST_INJECTED: bool = False
OS_TRUST_REASON: str = "not-attempted"
# Python's own class, captured before inject_os_trust replaces ssl.SSLContext.
_PYTHON_SSL_CONTEXT = ssl.SSLContext
_PEM_REWRITE_LOCK = Lock()


@dataclass(frozen=True)
class ServerCertificate:
    """Certificate details captured from a server TLS handshake."""

    origin: str
    pem: bytes
    fingerprint: str
    subject: str
    issuer: str
    sans: List[str]
    not_before: str
    not_after: str
    self_signed: bool
    trust_type: str = "leaf"

    def to_dict(self) -> Dict[str, Any]:
        """Return certificate metadata without including the PEM bytes."""
        return {
            "origin": self.origin,
            "fingerprint": self.fingerprint,
            "subject": self.subject,
            "issuer": self.issuer,
            "sans": self.sans,
            "not-before": self.not_before,
            "not-after": self.not_after,
            "self-signed": self.self_signed,
            "trust-type": self.trust_type,
        }


__all__ = [
    "OS_TRUST_INJECTED",
    "OS_TRUST_REASON",
    "ServerCertificate",
    "create_certificate_file_context",
    "get_accepted_certificate_origin",
    "get_accepted_certificate_path",
    "get_accepted_certificate_records",
    "get_ssl_server_origin",
    "inspect_server_certificate",
    "load_ca_certificate",
    "inject_os_trust",
    "remove_accepted_certificate",
    "save_accepted_certificate",
]


def get_ssl_server_origin(api_url: str) -> str:
    """Return a normalized HTTPS origin for a SystemLink API URL."""
    parsed = urlparse(api_url)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ValueError("Managed certificate trust requires an HTTPS server URL.")

    hostname = parsed.hostname.lower()
    try:
        if not hostname.isascii():
            hostname = idna.encode(hostname, uts46=True).decode("ascii")
    except idna.IDNAError as error:
        raise ValueError("Managed certificate trust requires a valid server hostname.") from error
    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"
    port = parsed.port or 443
    return f"https://{hostname}:{port}"


class _NonOsTlsContext(_PYTHON_SSL_CONTEXT):
    """Python's own TLS context, usable after ``inject_os_trust`` has run.

    Python's property setters look up ``ssl.SSLContext`` by name, so they recurse
    forever once that name is replaced. These call the base setters directly, as
    ``truststore.SSLContext`` does for the context it wraps.
    """

    @property  # type: ignore[override]
    def verify_mode(self) -> ssl.VerifyMode:
        return super().verify_mode

    @verify_mode.setter
    def verify_mode(self, value: ssl.VerifyMode) -> None:
        _PYTHON_SSL_CONTEXT.__base__.verify_mode.__set__(self, value)  # type: ignore

    @property  # type: ignore[override]
    def verify_flags(self) -> ssl.VerifyFlags:
        return super().verify_flags

    @verify_flags.setter
    def verify_flags(self, value: ssl.VerifyFlags) -> None:
        _PYTHON_SSL_CONTEXT.__base__.verify_flags.__set__(self, value)  # type: ignore

    @property  # type: ignore[override]
    def minimum_version(self) -> ssl.TLSVersion:
        return super().minimum_version

    @minimum_version.setter
    def minimum_version(self, value: ssl.TLSVersion) -> None:
        _PYTHON_SSL_CONTEXT.__base__.minimum_version.__set__(self, value)  # type: ignore

    @property  # type: ignore[override]
    def options(self) -> ssl.Options:
        return super().options

    @options.setter
    def options(self, value: ssl.Options) -> None:
        _PYTHON_SSL_CONTEXT.__base__.options.__set__(self, value)  # type: ignore


def create_certificate_file_context(certificate_path: str) -> ssl.SSLContext:
    """Build a TLS context for verifying servers with a certificate file, not the OS store.

    The context trusts nothing until the file is loaded into it. ``requests`` does that
    when the same path is its ``verify`` value; other callers must load it themselves.

    Args:
        certificate_path: Path to an accepted certificate or a CA bundle.
    """
    context = _NonOsTlsContext(ssl.PROTOCOL_TLS_CLIENT)
    _apply_urllib3_defaults(context)
    if get_accepted_certificate_origin(certificate_path) is not None:
        _bypass_strict_checks_for_accepted_certificate(context)
    return context


def _bypass_strict_checks_for_accepted_certificate(context: ssl.SSLContext) -> None:
    """Let the user's acceptance, not the certificate's form, decide whether to trust it.

    Strict checks reject certificates that are not formed exactly as RFC 5280 requires,
    including those SystemLink Server generates. The user has already approved this one,
    by fingerprint, for one server, so its form is no longer a reason to refuse it. For
    the same reason, it need not be a root.

    Nothing else is relaxed: signature, hostname, and expiry checks still apply.
    """
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN


def _apply_urllib3_defaults(context: ssl.SSLContext) -> None:
    """Apply the security settings urllib3 would, had it created this context.

    urllib3 leaves contexts it is given as they are, so a setting missing here is a check
    silently lost. Tests compare every setting with urllib3's.
    """
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.options |= ssl.OP_NO_TICKET
    # A certificate must list its hostnames; do not fall back to its common name.
    context.hostname_checks_common_name = False
    context.post_handshake_auth = True
    if sys.version_info >= (3, 13):
        context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN | ssl.VERIFY_X509_STRICT


def _get_trust_directory(create: bool = False) -> Path:
    """Return the directory of accepted certificates, optionally creating it for writes."""
    from .profiles import ProfileConfig

    trust_directory = ProfileConfig.get_config_path().parent / "trust"
    if create:
        trust_directory.mkdir(parents=True, exist_ok=True)
        try:
            trust_directory.chmod(0o700)
        except OSError:
            pass
    return trust_directory


def _get_trust_stem(origin: str) -> str:
    """Return a stable, filesystem-safe name for a server origin."""
    return hashlib.sha256(origin.encode("utf-8")).hexdigest()


def _find_acceptance_records(origin: str) -> List[tuple[Path, Path]]:
    """Find metadata and PEM pairs whose stored origin normalizes to the given origin."""
    pairs: List[tuple[Path, Path]] = []
    for metadata_path in sorted(_get_trust_directory().glob("*.json")):
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            stored_origin = metadata.get("origin") if isinstance(metadata, dict) else None
            if (
                not isinstance(stored_origin, str)
                or metadata_path.stem != _get_trust_stem(stored_origin)
                or get_ssl_server_origin(stored_origin) != origin
            ):
                continue
        except (OSError, ValueError):
            continue
        pairs.append((metadata_path.with_suffix(".pem"), metadata_path))
    return pairs


def _remove_acceptance_records(origin: str, keep_metadata_path: Optional[Path] = None) -> bool:
    """Remove all valid trust pairs for an origin except an optional replacement pair."""
    removed = False
    for pem_path, metadata_path in _find_acceptance_records(origin):
        if metadata_path == keep_metadata_path:
            continue
        for path in (pem_path, metadata_path):
            try:
                path.unlink()
                removed = True
            except FileNotFoundError:
                pass
    return removed


def get_accepted_certificate_path(api_url: str) -> Optional[Path]:
    """Return the certificate file the user accepted for a server, if there is one."""
    origin = get_ssl_server_origin(api_url)
    # The first use of a file saved by an older version rewrites it. Other threads must
    # not look for the file meanwhile: on Windows it briefly appears to be missing.
    with _PEM_REWRITE_LOCK:
        return _find_accepted_certificate(origin)


def _find_accepted_certificate(origin: str) -> Optional[Path]:
    trust_directory = _get_trust_directory()
    pem_path = trust_directory / f"{_get_trust_stem(origin)}.pem"
    metadata_path = pem_path.with_suffix(".json")

    if not pem_path.is_file() or not metadata_path.is_file():
        for legacy_pem_path, legacy_metadata_path in _find_acceptance_records(origin):
            if legacy_pem_path.is_file():
                pem_path = legacy_pem_path
                metadata_path = legacy_metadata_path
                break

    if not pem_path.is_file() or not metadata_path.is_file():
        return None
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        stored_origin = metadata.get("origin") if isinstance(metadata, dict) else None
        if not isinstance(stored_origin, str) or get_ssl_server_origin(stored_origin) != origin:
            return None
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    if not _discard_all_but_accepted_certificate(pem_path, metadata):
        return None
    return pem_path


def _discard_all_but_accepted_certificate(pem_path: Path, metadata: Dict[str, Any]) -> bool:
    """Rewrite a saved file to hold only the certificate whose fingerprint was approved.

    Returns:
        False if the file does not contain that certificate, so must not be trusted.
    """
    trust_type = metadata.get("trust-type", "leaf")
    fingerprint = metadata.get("fingerprint")
    if trust_type not in ("leaf", "ca") or not isinstance(fingerprint, str):
        return False

    try:
        original_pem = pem_path.read_bytes()
        certificates = x509.load_pem_x509_certificates(original_pem)
    except (OSError, ValueError):
        return False

    expected_fingerprint = fingerprint.replace(":", "").upper()
    trusted_certificate = next(
        (
            certificate
            for certificate in certificates
            if certificate.fingerprint(hashes.SHA256()).hex().upper() == expected_fingerprint
        ),
        None,
    )
    if trusted_certificate is None:
        return False
    if trust_type == "ca":
        try:
            constraints = trusted_certificate.extensions.get_extension_for_class(
                x509.BasicConstraints
            )
        except x509.ExtensionNotFound:
            return False
        if not constraints.value.ca:
            return False

    trusted_pem = trusted_certificate.public_bytes(serialization.Encoding.PEM)
    if original_pem != trusted_pem:
        temporary_pem = pem_path.with_suffix(".pem.tmp")
        try:
            temporary_pem.write_bytes(trusted_pem)
            temporary_pem.chmod(0o600)
            temporary_pem.replace(pem_path)
        except OSError:
            try:
                temporary_pem.unlink()
            except OSError:
                pass
            return False
    return True


def get_accepted_certificate_origin(pem_path: str) -> Optional[str]:
    """Return the one server the user accepted this certificate for; None for a CA bundle."""
    try:
        path = Path(pem_path)
        metadata = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        origin = metadata.get("origin") if isinstance(metadata, dict) else None
        if isinstance(origin, str) and get_accepted_certificate_path(origin) == path:
            return get_ssl_server_origin(origin)
    except (OSError, ValueError):
        pass
    return None


def _is_self_signed(certificate: x509.Certificate) -> bool:
    """Distinguish self-signed certificates from self-issued rollover certificates."""
    if certificate.subject != certificate.issuer:
        return False
    try:
        certificate.verify_directly_issued_by(certificate)
    except (InvalidSignature, UnsupportedAlgorithm, ValueError):
        return False
    return True


def _certificate_name(name: x509.Name) -> str:
    """Format a certificate distinguished name for user-facing output."""
    return ", ".join(
        f"{attribute.oid._name or attribute.oid.dotted_string}="
        f"{attribute.value.decode('utf-8', errors='replace') if isinstance(attribute.value, bytes) else attribute.value}"
        for attribute in name
    )


def _certificate_validity(certificate: x509.Certificate) -> tuple[str, str]:
    """Read certificate validity dates across supported cryptography versions."""
    not_before = getattr(certificate, "not_valid_before_utc", None)
    not_after = getattr(certificate, "not_valid_after_utc", None)
    if not_before is None:
        not_before = certificate.not_valid_before
    if not_after is None:
        not_after = certificate.not_valid_after
    return not_before.isoformat(), not_after.isoformat()


def inspect_server_certificate(api_url: str, timeout: float = 5) -> ServerCertificate:
    """Inspect a server's leaf certificate without trusting it.

    This function is only for displaying certificate identity before explicit trust
    approval. It does not persist the certificate.
    """
    origin = get_ssl_server_origin(api_url)
    parsed = urlparse(origin)
    assert parsed.hostname is not None
    port = parsed.port or 443
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE

    with socket.create_connection((parsed.hostname, port), timeout=timeout) as tcp_socket:
        with context.wrap_socket(tcp_socket, server_hostname=parsed.hostname) as tls_socket:
            certificate_der = tls_socket.getpeercert(binary_form=True)

    if not certificate_der:
        raise ssl.SSLError("The server did not provide a TLS certificate.")

    certificate = x509.load_der_x509_certificate(certificate_der)
    not_before, not_after = _certificate_validity(certificate)
    sans: List[str] = []
    try:
        san_extension = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        sans = [str(value) for value in san_extension.value]
    except x509.ExtensionNotFound:
        pass

    return ServerCertificate(
        origin=origin,
        pem=certificate.public_bytes(serialization.Encoding.PEM),
        fingerprint=certificate.fingerprint(hashes.SHA256()).hex().upper(),
        subject=_certificate_name(certificate.subject),
        issuer=_certificate_name(certificate.issuer),
        sans=sans,
        not_before=not_before,
        not_after=not_after,
        self_signed=_is_self_signed(certificate),
    )


def load_ca_certificate(api_url: str, certificate_path: Path) -> ServerCertificate:
    """Load one PEM or DER CA certificate for origin-scoped trust.

    Args:
        api_url: HTTPS origin to associate with the CA.
        certificate_path: Public CA certificate file, not a private key or bundle.

    Returns:
        Validated CA certificate and identity metadata.

    Raises:
        ValueError: The file is not a currently valid CA certificate.
        OSError: The certificate file cannot be read.
    """
    origin = get_ssl_server_origin(api_url)
    content = certificate_path.read_bytes()
    if b"-----BEGIN" in content:
        certificates = x509.load_pem_x509_certificates(content)
        if len(certificates) != 1 or b"PRIVATE KEY" in content:
            raise ValueError("Import exactly one public CA certificate, not a bundle or key.")
        certificate = certificates[0]
    else:
        certificate = x509.load_der_x509_certificate(content)
    try:
        extensions = certificate.extensions
    except (x509.DuplicateExtension, x509.UnsupportedGeneralNameType, ValueError) as exc:
        raise ValueError(f"Invalid CA certificate extensions: {exc}") from exc
    try:
        constraints = extensions.get_extension_for_class(x509.BasicConstraints)
    except x509.ExtensionNotFound as exc:
        raise ValueError("The certificate must have CA basic constraints.") from exc
    if not constraints.value.ca:
        raise ValueError("The certificate is not a CA certificate.")
    try:
        usage = extensions.get_extension_for_class(x509.KeyUsage)
    except x509.ExtensionNotFound:
        pass
    else:
        if not usage.value.key_cert_sign:
            raise ValueError("The CA certificate does not permit certificate signing.")
    not_before, not_after = _certificate_validity(certificate)
    now = datetime.now(timezone.utc)
    if not (
        datetime.fromisoformat(not_before).replace(tzinfo=timezone.utc)
        <= now
        <= datetime.fromisoformat(not_after).replace(tzinfo=timezone.utc)
    ):
        raise ValueError("The CA certificate is expired or not yet valid.")
    return ServerCertificate(
        origin=origin,
        pem=certificate.public_bytes(serialization.Encoding.PEM),
        fingerprint=certificate.fingerprint(hashes.SHA256()).hex().upper(),
        subject=_certificate_name(certificate.subject),
        issuer=_certificate_name(certificate.issuer),
        sans=[],
        not_before=not_before,
        not_after=not_after,
        self_signed=_is_self_signed(certificate),
        trust_type="ca",
    )


def save_accepted_certificate(certificate: ServerCertificate) -> Path:
    """Record that the user accepted a certificate for its server.

    Call this only once the user has approved the fingerprint: from then on the
    certificate is trusted for that server without strict checks.
    """
    trust_directory = _get_trust_directory(create=True)
    origin = get_ssl_server_origin(certificate.origin)
    stem = _get_trust_stem(origin)
    pem_path = trust_directory / f"{stem}.pem"
    metadata_path = pem_path.with_suffix(".json")
    metadata = certificate.to_dict()
    metadata["origin"] = origin

    temporary_pem = pem_path.with_suffix(".pem.tmp")
    temporary_metadata = metadata_path.with_suffix(".json.tmp")
    try:
        temporary_pem.write_bytes(certificate.pem)
        temporary_metadata.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        temporary_pem.chmod(0o600)
        temporary_metadata.chmod(0o600)
        temporary_pem.replace(pem_path)
        temporary_metadata.replace(metadata_path)
    except OSError:
        for temporary_path in (temporary_pem, temporary_metadata):
            try:
                temporary_path.unlink()
            except OSError:
                pass
        raise
    _remove_acceptance_records(origin, keep_metadata_path=metadata_path)
    return pem_path


def get_accepted_certificate_records() -> List[Dict[str, Any]]:
    """Describe every certificate the user has accepted, and for which server."""
    records: List[Dict[str, Any]] = []
    for metadata_path in sorted(_get_trust_directory().glob("*.json")):
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            origin = metadata.get("origin") if isinstance(metadata, dict) else None
            if not isinstance(origin, str):
                continue
            metadata["origin"] = get_ssl_server_origin(origin)
        except (OSError, ValueError):
            continue
        metadata.setdefault("trust-type", "leaf")
        records.append(metadata)
    return records


def remove_accepted_certificate(api_url: str) -> bool:
    """Forget the certificate the user accepted for a server."""
    origin = get_ssl_server_origin(api_url)
    trust_directory = _get_trust_directory()
    removed = _remove_acceptance_records(origin)
    for path in (
        trust_directory / f"{_get_trust_stem(origin)}.pem",
        trust_directory / f"{_get_trust_stem(origin)}.json",
    ):
        try:
            path.unlink()
            removed = True
        except FileNotFoundError:
            pass
    return removed


def inject_os_trust() -> None:
    """Inject system certificate store into requests via truststore.

    Steps:
      1. Respect SLCLI_DISABLE_OS_TRUST.
      2. Import truststore and call inject_into_requests().
      3. On failure: if SLCLI_FORCE_OS_TRUST set, re-raise; else log and fall back.

    Silence on success keeps CLI output clean.
    """
    global OS_TRUST_INJECTED, OS_TRUST_REASON
    force = os.environ.get("SLCLI_FORCE_OS_TRUST") == "1"
    if os.environ.get("SLCLI_DISABLE_OS_TRUST") == "1":
        OS_TRUST_INJECTED = False
        OS_TRUST_REASON = "disabled-env"
        return
    try:
        # Attempt OS trust injection using available truststore entry points.
        # Multiple variants are tried in order; exceptions are handled per force/fallback rules.
        import truststore  # type: ignore

        # Attempt known injection entry points in preferred order.
        candidates = [
            ("inject_into_requests", "requests"),  # modern direct requests patch
            ("inject_into_ssl", "ssl"),  # base SSL context patch
            ("inject_into_urllib3", "urllib3"),  # older fallback (affects requests indirectly)
        ]
        injected_variant = None
        injection_errors = (RuntimeError, OSError, ssl.SSLError, ValueError)
        for attr_name, label in candidates:
            if hasattr(truststore, attr_name):
                try:
                    getattr(truststore, attr_name)()  # type: ignore[misc]
                    injected_variant = label
                    break
                except injection_errors:  # pragma: no cover - try next variant
                    if force:
                        # Respect force mode: propagate the first injection failure
                        raise
                    continue
        if injected_variant is None:
            raise AttributeError(
                "No compatible injection function on truststore module (expected one of: "
                + ", ".join(name for name, _ in candidates)
                + ")"
            )
        OS_TRUST_INJECTED = True
        OS_TRUST_REASON = f"injected:{injected_variant}"
    except ImportError as exc:
        if force:
            raise
        sys.stderr.write(
            f"[slcli] Info: system trust store injection skipped: {exc.__class__.__name__}: {exc}.\n"
        )
        if os.environ.get("SLCLI_DEBUG_OS_TRUST") == "1":
            traceback.print_exc()
        OS_TRUST_INJECTED = False
        OS_TRUST_REASON = f"error:{exc.__class__.__name__}"
    except (AttributeError, RuntimeError, OSError, ssl.SSLError, ValueError) as exc:
        if force:
            raise
        sys.stderr.write(
            f"[slcli] Info: system trust store injection skipped: {exc.__class__.__name__}: {exc}.\n"
        )
        if os.environ.get("SLCLI_DEBUG_OS_TRUST") == "1":
            traceback.print_exc()
        OS_TRUST_INJECTED = False
        OS_TRUST_REASON = f"error:{exc.__class__.__name__}"
