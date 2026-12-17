"""System certificate store integration utilities.

Configures the `requests` stack to use the operating system trust store via the
`truststore` library. This enables enterprise / corporate roots without modifying
the bundled certifi CA file.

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
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any, Dict, Iterator, List, Optional, Union
from urllib.parse import urlparse

import idna
from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization

OS_TRUST_INJECTED: bool = False
OS_TRUST_REASON: str = "not-attempted"
_STANDARD_SSL_CONTEXT = ssl.SSLContext
_SSL_CONTEXT_LOCK = RLock()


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


STRICT_X509_HELP = (
    "Apply Python's strict X.509 checks to trusted CA certificates for this profile's "
    "servers (default: yes). Use --no-strict-x509 for SystemLink Server generated "
    "certificates that Python 3.13+ rejects"
)


_STRICT_X509_ERROR_MARKERS = ("keyCertSign",)


def is_strict_x509_error(error: BaseException) -> bool:
    """Return whether a TLS failure comes from a strict X.509 check.

    Python 3.13+ strict verification rejects CA certificates that other verifiers
    accept, such as roots with a path length but no Key Usage extension.
    """
    message = str(error)
    return any(marker in message for marker in _STRICT_X509_ERROR_MARKERS)


def strict_x509_hint(profile_name: Optional[str]) -> str:
    """Explain a strict X.509 failure and how to allow it for a profile."""
    profile_option = f" -p {profile_name}" if profile_name else ""
    return (
        "This server's certificate uses a format that Python 3.13+ rejects by default "
        "(common with SystemLink Server generated certificates). To allow it for this "
        f"profile's servers, run: slcli login{profile_option} --no-strict-x509"
    )


def requires_relaxed_x509(api_url: str, cafile: str, timeout: float = 5) -> bool:
    """Check whether a server verifies only after clearing strict X.509 checks.

    Performs TLS handshakes only; no HTTP request or credential is sent. Trust,
    hostname, and validity checks apply to both handshakes.

    Args:
        api_url: HTTPS server URL.
        cafile: Trusted certificate bundle used for verification.
        timeout: Socket timeout in seconds.

    Returns:
        True when strict verification fails with a strict X.509 error and the
        relaxed handshake succeeds.
    """
    parsed = urlparse(get_ssl_server_origin(api_url))
    assert parsed.hostname is not None
    hostname = parsed.hostname.strip("[]")

    def handshake(bundle: str) -> None:
        context = create_explicit_tls_context(bundle)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        with socket.create_connection((hostname, parsed.port or 443), timeout=timeout) as tcp:
            with context.wrap_socket(tcp, server_hostname=hostname):
                pass

    try:
        handshake(str(cafile))
        return False
    except ssl.SSLError as error:
        if not is_strict_x509_error(error):
            return False
    except OSError:
        return False
    try:
        handshake(NonStrictX509Bundle(cafile))
    except (OSError, ssl.SSLError):
        return False
    return True


class NonStrictX509Bundle(str):
    """CA bundle path verified without OpenSSL's strict X.509 checks.

    Python 3.13+ enables ``VERIFY_X509_STRICT``, which rejects some CA
    certificates that other platform verifiers accept, such as SystemLink Server
    generated roots that lack a Key Usage extension. Passing this bundle to
    ``use_standard_ssl_context`` clears only that flag; chain, hostname, and
    validity checks still apply. Requests treats it as an ordinary path.
    """


__all__ = [
    "NonStrictX509Bundle",
    "OS_TRUST_INJECTED",
    "OS_TRUST_REASON",
    "STRICT_X509_HELP",
    "ServerCertificate",
    "create_explicit_tls_context",
    "get_managed_trust_path",
    "get_managed_trust_records",
    "get_ssl_server_origin",
    "inspect_server_certificate",
    "load_ca_certificate",
    "inject_os_trust",
    "is_strict_x509_error",
    "remove_managed_trust",
    "requires_relaxed_x509",
    "strict_x509_hint",
    "save_managed_certificate",
    "use_standard_ssl_context",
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


@contextmanager
def use_standard_ssl_context(ssl_verify: Union[bool, str]) -> Iterator[None]:
    """Use Python's standard SSL context for explicit CA bundle verification.

    The OS trust integration replaces SSL context implementations globally. For
    explicit CA bundle paths, requests must use the standard implementation so
    the supplied bundle is evaluated instead of the platform trust verifier.
    For validated managed bundles, partial-chain verification permits the
    fingerprint-matched leaf or imported CA to act as the trust anchor without
    bypassing hostname or validity checks. ``NonStrictX509Bundle`` paths also
    clear strict X.509 checks. Other bundles retain native defaults.
    Managed bundles reject cross-origin redirects. Explicit contexts are serialized
    so their process-global patches are restored in the correct order.
    """
    if not isinstance(ssl_verify, str):
        yield
        return

    with _SSL_CONTEXT_LOCK:
        with _use_standard_ssl_context(ssl_verify):
            yield


def create_explicit_tls_context(cafile: str) -> ssl.SSLContext:
    """Build a verified TLS client context using an explicit certificate bundle.

    Args:
        cafile: Path to a managed certificate or an ordinary CA bundle.

    Returns:
        A standard TLS context with partial-chain trust enabled for validated
        managed certificates, strict X.509 checks cleared for
        ``NonStrictX509Bundle`` paths, and native defaults otherwise.
    """
    with use_standard_ssl_context(cafile):
        context = ssl.create_default_context(cafile=cafile)
        if _get_managed_origin(cafile) is not None:
            context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        if isinstance(cafile, NonStrictX509Bundle):
            context.verify_flags &= ~ssl.VERIFY_X509_STRICT
        return context


@contextmanager
def _use_standard_ssl_context(ssl_verify: str) -> Iterator[None]:
    """Apply process-global explicit trust patches while holding the context lock."""
    import requests.adapters
    import urllib3.util.ssl_ as urllib3_ssl

    patched_ssl_context = ssl.SSLContext
    patched_urllib3_context = urllib3_ssl.SSLContext
    has_preloaded_context = hasattr(requests.adapters, "_preloaded_ssl_context")
    patched_preloaded_context = getattr(requests.adapters, "_preloaded_ssl_context", None)
    original_send = requests.sessions.Session.send
    managed_origin = _get_managed_origin(ssl_verify)
    strict_x509 = not isinstance(ssl_verify, NonStrictX509Bundle)
    patched_urllib3_strict_flag = urllib3_ssl.VERIFY_X509_STRICT

    def send(
        session: requests.Session, request: requests.PreparedRequest, **kwargs: Any
    ) -> requests.Response:
        if managed_origin and kwargs.get("verify") == ssl_verify:
            try:
                request_origin = get_ssl_server_origin(request.url or "")
            except ValueError:
                request_origin = None
            if request_origin != managed_origin:
                raise requests.exceptions.SSLError(
                    f"Managed certificate trust is restricted to {managed_origin}; "
                    "cross-origin redirects are not allowed."
                )
        return original_send(session, request, **kwargs)

    def create_context(protocol: int) -> ssl.SSLContext:
        context = _STANDARD_SSL_CONTEXT(protocol)
        if managed_origin is not None:
            context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        if not strict_x509:
            context.verify_flags &= ~ssl.VERIFY_X509_STRICT
        return context

    try:
        setattr(ssl, "SSLContext", _STANDARD_SSL_CONTEXT)
        setattr(urllib3_ssl, "SSLContext", create_context)
        if not strict_x509:
            # urllib3 adds this flag after constructing each context on Python 3.13+.
            setattr(urllib3_ssl, "VERIFY_X509_STRICT", 0)
        if managed_origin:
            setattr(requests.sessions.Session, "send", send)
        if has_preloaded_context:
            setattr(
                requests.adapters,
                "_preloaded_ssl_context",
                create_context(ssl.PROTOCOL_TLS_CLIENT),
            )
        yield
    finally:
        setattr(ssl, "SSLContext", patched_ssl_context)
        setattr(urllib3_ssl, "SSLContext", patched_urllib3_context)
        setattr(urllib3_ssl, "VERIFY_X509_STRICT", patched_urllib3_strict_flag)
        if managed_origin:
            setattr(requests.sessions.Session, "send", original_send)
        if has_preloaded_context:
            setattr(requests.adapters, "_preloaded_ssl_context", patched_preloaded_context)


def _get_trust_directory(create: bool = False) -> Path:
    """Return the managed certificate directory, optionally creating it for writes."""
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


def _get_managed_trust_pairs(origin: str) -> List[tuple[Path, Path]]:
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


def _remove_managed_trust_pairs(origin: str, keep_metadata_path: Optional[Path] = None) -> bool:
    """Remove all valid trust pairs for an origin except an optional replacement pair."""
    removed = False
    for pem_path, metadata_path in _get_managed_trust_pairs(origin):
        if metadata_path == keep_metadata_path:
            continue
        for path in (pem_path, metadata_path):
            try:
                path.unlink()
                removed = True
            except FileNotFoundError:
                pass
    return removed


def get_managed_trust_path(api_url: str) -> Optional[Path]:
    """Return the managed PEM path for a URL when a trusted certificate exists."""
    origin = get_ssl_server_origin(api_url)
    trust_directory = _get_trust_directory()
    pem_path = trust_directory / f"{_get_trust_stem(origin)}.pem"
    metadata_path = pem_path.with_suffix(".json")

    if not pem_path.is_file() or not metadata_path.is_file():
        for legacy_pem_path, legacy_metadata_path in _get_managed_trust_pairs(origin):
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
    with _SSL_CONTEXT_LOCK:
        if not _restrict_managed_trust_bundle(pem_path, metadata):
            return None
    return pem_path


def _restrict_managed_trust_bundle(pem_path: Path, metadata: Dict[str, Any]) -> bool:
    """Keep only the metadata-fingerprinted certificate in a managed PEM file."""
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


def _get_managed_origin(pem_path: str) -> Optional[str]:
    """Identify an explicit PEM that belongs to the origin-scoped managed store."""
    try:
        path = Path(pem_path)
        metadata = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        origin = metadata.get("origin") if isinstance(metadata, dict) else None
        if isinstance(origin, str) and get_managed_trust_path(origin) == path:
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
    approval. It does not alter global SSL settings or persist the certificate.
    """
    origin = get_ssl_server_origin(api_url)
    parsed = urlparse(origin)
    assert parsed.hostname is not None
    port = parsed.port or 443
    certificate_chain_pem: Optional[bytes] = None
    with _SSL_CONTEXT_LOCK:
        patched_ssl_context = ssl.SSLContext
        try:
            setattr(ssl, "SSLContext", _STANDARD_SSL_CONTEXT)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE

            with socket.create_connection((parsed.hostname, port), timeout=timeout) as tcp_socket:
                with context.wrap_socket(tcp_socket, server_hostname=parsed.hostname) as tls_socket:
                    certificate_der = tls_socket.getpeercert(binary_form=True)
                    ssl_object = getattr(tls_socket, "_sslobj", None)
                    get_unverified_chain = getattr(ssl_object, "get_unverified_chain", None)
                    if callable(get_unverified_chain):
                        try:
                            chain = get_unverified_chain()
                            chain_pem = b"".join(
                                (pem.encode("ascii") if isinstance(pem, str) else pem)
                                for chain_certificate in chain
                                for pem in (chain_certificate.public_bytes(),)
                            )
                            if chain_pem:
                                certificate_chain_pem = chain_pem
                        except (AttributeError, OSError, ValueError):
                            pass
        finally:
            setattr(ssl, "SSLContext", patched_ssl_context)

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
        pem=certificate_chain_pem or certificate.public_bytes(serialization.Encoding.PEM),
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


def save_managed_certificate(certificate: ServerCertificate) -> Path:
    """Persist a server certificate and metadata in the managed trust directory."""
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
    _remove_managed_trust_pairs(origin, keep_metadata_path=metadata_path)
    return pem_path


def get_managed_trust_records() -> List[Dict[str, Any]]:
    """Return metadata with canonical origins for all managed server certificates."""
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


def remove_managed_trust(api_url: str) -> bool:
    """Remove the managed certificate trust entry for a server URL."""
    origin = get_ssl_server_origin(api_url)
    trust_directory = _get_trust_directory()
    removed = _remove_managed_trust_pairs(origin)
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
