"""Tests for migration sessions against real TLS servers."""

import ipaddress
import ssl
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Generator, List

import pytest
import requests
import requests.adapters
import truststore
import urllib3.util.ssl_ as urllib3_ssl
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from slcli.migration.connection import MigrationConnection
from slcli.ssl_trust import _STANDARD_SSL_CONTEXT, ServerCertificate, save_managed_certificate

LOCALHOST = ipaddress.ip_address("127.0.0.1")


@dataclass
class TlsServer:
    """A local HTTPS server with its own self-signed certificate."""

    url: str
    certificate: x509.Certificate
    pem_path: Path
    paths: List[str] = field(default_factory=list)
    on_request: Callable[[], None] = lambda: None

    def trust(self) -> str:
        """Accept this server's certificate as slcli does, returning the managed PEM."""
        fingerprint = self.certificate.fingerprint(hashes.SHA256()).hex().upper()
        pem = self.pem_path.read_bytes()
        accepted = ServerCertificate(self.url, pem, fingerprint, "", "", [], "", "", True)
        return str(save_managed_certificate(accepted))


@pytest.fixture(autouse=True)
def injected_os_trust(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Run as the CLI does, with OS trust injected and an isolated trust store."""
    monkeypatch.setenv("SLCLI_CONFIG", str(tmp_path / "config.json"))
    for name in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "SSL_CERT_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    for module, name in (
        (ssl, "SSLContext"),
        (urllib3_ssl, "SSLContext"),
        (requests.adapters, "_preloaded_ssl_context"),
    ):
        monkeypatch.setattr(module, name, getattr(module, name, None), raising=False)
    truststore.inject_into_ssl()


@pytest.fixture
def start_server(tmp_path: Path) -> Generator[Callable[[], TlsServer], None, None]:
    """Start local HTTPS servers, each trusted only through its own certificate."""
    running: List[ThreadingHTTPServer] = []

    def start() -> TlsServer:
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"server {len(running)}")])
        now = datetime.now(timezone.utc)
        certificate = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(LOCALHOST)]), False)
            .sign(key, hashes.SHA256())
        )
        pem_path = tmp_path / f"server-{len(running)}.pem"
        key_path = pem_path.with_suffix(".key")
        pem_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                server.paths.append(self.path)
                server.on_request()
                redirect = self.path.partition("?to=")[2]
                self.send_response(302 if redirect else 200)
                if redirect:
                    self.send_header("Location", redirect)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                pass

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        tls = _STANDARD_SSL_CONTEXT(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(pem_path, key_path)
        httpd.socket = tls.wrap_socket(
            httpd.socket, server_side=True, do_handshake_on_connect=False
        )
        server = TlsServer(f"https://127.0.0.1:{httpd.server_port}", certificate, pem_path)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        running.append(httpd)
        return server

    yield start
    for httpd in running:
        httpd.shutdown()
        httpd.server_close()


def _get(server: TlsServer, ssl_verify: str, path: str = "/") -> int:
    session = MigrationConnection("source", server.url, {}, ssl_verify).create_session()
    with session:
        return session.get(server.url + path, timeout=10).status_code


def test_custom_certificate_requests_overlap_without_changing_global_tls(
    start_server: Callable[[], TlsServer],
) -> None:
    """Requests run at the same time and leave other connections' TLS settings alone."""
    server = start_server()
    ssl_verify = server.trust()
    both_in_flight = threading.Barrier(2, timeout=5)
    seen: List[object] = []

    def on_request() -> None:
        both_in_flight.wait()
        seen.extend((ssl.SSLContext, urllib3_ssl.SSLContext))

    server.on_request = on_request

    with ThreadPoolExecutor(2) as executor:
        statuses = list(executor.map(lambda _: _get(server, ssl_verify), range(2)))

    assert statuses == [200, 200]
    assert seen == [truststore.SSLContext] * 4


def test_custom_certificate_does_not_trust_other_servers(
    start_server: Callable[[], TlsServer], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A CA bundle verifies only the servers it covers."""
    monkeypatch.setattr("slcli.migration.connection._DEFAULT_RETRY.backoff_factor", 0)
    server, other = start_server(), start_server()

    with pytest.raises(requests.exceptions.SSLError):
        _get(other, str(server.pem_path))
    assert other.paths == []


def test_managed_certificate_takes_precedence_over_environment_bundle(
    start_server: Callable[[], TlsServer], monkeypatch: pytest.MonkeyPatch
) -> None:
    """REQUESTS_CA_BUNDLE does not replace the certificate accepted for a server."""
    server, other = start_server(), start_server()
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(other.pem_path))

    assert _get(server, server.trust()) == 200


def test_managed_certificate_rejects_redirect_to_another_server(
    start_server: Callable[[], TlsServer],
) -> None:
    """Redirects stay on the server whose certificate was accepted."""
    server, other = start_server(), start_server()
    ssl_verify = server.trust()

    assert _get(server, ssl_verify, "/?to=/next") == 200
    with pytest.raises(requests.exceptions.SSLError, match="cross-origin"):
        _get(server, ssl_verify, f"/?to={other.url}/next")
    assert other.paths == []


def test_custom_certificate_applies_through_a_proxy() -> None:
    """Proxied connections verify with the session's TLS context too."""
    session = MigrationConnection("source", "https://source", {}, "ca.pem").create_session()
    adapter = session.get_adapter("https://source")
    assert isinstance(adapter, requests.adapters.HTTPAdapter)

    direct = adapter.poolmanager.connection_pool_kw["ssl_context"]
    proxied = adapter.proxy_manager_for("http://proxy").connection_pool_kw["ssl_context"]

    assert proxied is direct
