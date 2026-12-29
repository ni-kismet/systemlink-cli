"""Tests for TLS verification with certificate files, against real local HTTPS servers."""

import ipaddress
import select
import socket
import ssl
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Generator, List, Optional, Tuple

import pytest
import requests
import requests.adapters
import truststore
import urllib3.util.ssl_ as urllib3_ssl
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from slcli import ssl_trust
from slcli.migration.connection import MigrationConnection
from slcli.ssl_trust import (
    _PYTHON_SSL_CONTEXT,
    get_accepted_certificate_path,
    inspect_server_certificate,
    load_ca_certificate,
    save_accepted_certificate,
)
from slcli.tls_requests import send_request
from slcli.utils import make_api_request

BODY = b"x" * 1_000_000
LOCALHOST = ipaddress.ip_address("127.0.0.1")


def _create_certificate(
    name: str,
    issuer: Optional[Tuple[x509.Certificate, ec.EllipticCurvePrivateKey]] = None,
    key_usage: bool = False,
    valid_for: Optional[x509.GeneralName] = x509.IPAddress(LOCALHOST),
    expired: bool = False,
) -> Tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    """Create a root, or a server certificate when an issuer is given."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    issuer_name, issuer_key = (issuer[0].subject, issuer[1]) if issuer else (subject, key)
    now = datetime.now(timezone.utc)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=2))
        .not_valid_after(now + timedelta(days=-1 if expired else 1))
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), False
        )
        .add_extension(x509.BasicConstraints(not issuer, None if issuer else 0), True)
    )
    if issuer and valid_for:
        builder = builder.add_extension(x509.SubjectAlternativeName([valid_for]), False)
    if key_usage:
        builder = builder.add_extension(
            x509.KeyUsage(False, False, False, False, False, True, True, False, False), True
        )
    return builder.sign(issuer_key, hashes.SHA256()), key


def _pem(certificate: x509.Certificate) -> bytes:
    return certificate.public_bytes(serialization.Encoding.PEM)


@dataclass
class TlsServer:
    """A local HTTPS server whose certificate is issued by its own private root.

    As on SystemLink Server, the root has a path length but no key usage, which
    Python's strict checks reject, unless it is started with ``strict=True``.
    """

    url: str
    certificate: x509.Certificate
    root_path: Path
    requests: List[str] = field(default_factory=list)
    on_request: Callable[[], None] = lambda: None

    def accept_certificate(self) -> str:
        """Trust the server's own certificate, as accepting it at login does."""
        save_accepted_certificate(inspect_server_certificate(self.url))
        return str(get_accepted_certificate_path(self.url))

    def import_root(self) -> str:
        """Trust the server's root for this server, as ``config trust add`` does."""
        return str(save_accepted_certificate(load_ca_certificate(self.url, self.root_path)))


StartServer = Callable[..., TlsServer]
Get = Callable[..., int]


@pytest.fixture(autouse=True)
def mock_network_calls() -> None:
    """Replace the unit-test network stubs: these tests need real connections."""


@pytest.fixture(autouse=True)
def injected_os_trust(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Run as the CLI does, with OS trust injected and an isolated trust store."""
    monkeypatch.setenv("SLCLI_CONFIG", str(tmp_path / "config.json"))
    for name in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "SSL_CERT_FILE", "SLCLI_SSL_VERIFY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    for module, name in (
        (ssl, "SSLContext"),
        (urllib3_ssl, "SSLContext"),
        (requests.adapters, "_preloaded_ssl_context"),
    ):
        monkeypatch.setattr(module, name, getattr(module, name, None), raising=False)
    truststore.inject_into_ssl()


class _QuietHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def start_server(tmp_path: Path) -> Generator[StartServer, None, None]:
    """Start local HTTPS servers, each with its own root."""
    running: List[ThreadingHTTPServer] = []

    def start(
        strict: bool = False, forged: bool = False, host: str = "127.0.0.1", **options: Any
    ) -> TlsServer:
        number = len(running)
        root = _create_certificate(f"root {number}", key_usage=strict)
        issuer = _create_certificate(f"root {number}", key_usage=strict) if forged else root
        name = f"server {number}" if host == "127.0.0.1" else host
        certificate, key = _create_certificate(name, issuer, **options)
        root_path = tmp_path / f"root-{number}.pem"
        root_path.write_bytes(_pem(root[0]))
        chain_path = tmp_path / f"chain-{number}.pem"
        chain_path.write_bytes(
            _pem(certificate)
            + _pem(root[0])
            + key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )

        class Handler(_QuietHandler):
            def respond(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                server.requests.append(f"{self.command} {self.path}")
                server.on_request()
                redirect = self.path.partition("?to=")[2]
                self.send_response(302 if redirect else 200)
                if redirect:
                    self.send_header("Location", redirect)
                self.send_header("Content-Length", str(len(BODY)))
                self.end_headers()
                self.wfile.write(BODY)

            def __getattr__(self, name: str) -> Any:
                if name.startswith("do_"):
                    return self.respond
                raise AttributeError(name)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        tls = ssl_trust._NonOsTlsContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.load_cert_chain(chain_path)
        httpd.socket = tls.wrap_socket(
            httpd.socket, server_side=True, do_handshake_on_connect=False
        )
        httpd.handle_error = lambda *_args: None  # type: ignore[method-assign]
        server = TlsServer(f"https://{host}:{httpd.server_port}", certificate, root_path)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        running.append(httpd)
        return server

    yield start
    for httpd in running:
        httpd.shutdown()
        httpd.server_close()


@pytest.fixture
def proxied_hosts(monkeypatch: pytest.MonkeyPatch) -> Generator[List[str], None, None]:
    """Send HTTPS requests through a local proxy, recording where it connects."""
    hosts: List[str] = []

    class Proxy(_QuietHandler):
        def do_CONNECT(self) -> None:  # noqa: N802
            hosts.append(self.path)
            host, port = self.path.split(":")
            self.send_response(200)
            self.end_headers()
            with socket.create_connection((host, int(port))) as upstream:
                peers = {self.connection: upstream, upstream: self.connection}
                while ready := select.select(list(peers), [], [], 5)[0]:
                    for source in ready:
                        if not (data := source.recv(65536)):
                            return
                        peers[source].sendall(data)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.delenv("NO_PROXY")
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{httpd.server_port}")
    yield hosts
    httpd.shutdown()
    httpd.server_close()


def _get_once(server: TlsServer, verify: Any, path: str = "/") -> int:
    return send_request("GET", server.url + path, verify=verify, timeout=10).status_code


def _get_in_migration(server: TlsServer, verify: Any, path: str = "/") -> int:
    session = MigrationConnection("source", server.url, {}, verify).create_session()
    with session:
        return session.get(server.url + path, timeout=10).status_code


@pytest.fixture(params=[_get_once, _get_in_migration])
def get(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Get:
    """Send a GET request as ordinary commands and as migrations do."""
    monkeypatch.setattr("slcli.migration.connection._DEFAULT_RETRY.backoff_factor", 0)
    sender: Get = request.param
    return sender


@pytest.mark.parametrize("trust", [TlsServer.accept_certificate, TlsServer.import_root])
def test_accepted_certificate_verifies_only_its_server(
    get: Get, start_server: StartServer, trust: Callable[[TlsServer], str]
) -> None:
    """A server is reachable once its certificate or root is trusted, and not before."""
    server = start_server()

    with pytest.raises(requests.exceptions.SSLError, match="CERTIFICATE_VERIFY_FAILED|trust"):
        get(server, True)
    assert server.requests == []
    assert get(server, trust(server)) == 200


def test_replaced_server_certificate_is_rejected(get: Get, start_server: StartServer) -> None:
    """An accepted certificate does not cover a different one at the same address."""
    server, impostor = start_server(), start_server()
    accepted = Path(server.accept_certificate())
    impostor_trust = Path(impostor.accept_certificate())
    for suffix in (".pem", ".json"):
        contents = accepted.with_suffix(suffix).read_text(encoding="utf-8")
        impostor_trust.with_suffix(suffix).write_text(
            contents.replace(server.url, impostor.url), encoding="utf-8"
        )

    with pytest.raises(requests.exceptions.SSLError, match="CERTIFICATE_VERIFY_FAILED"):
        get(impostor, str(impostor_trust))
    assert impostor.requests == []


@pytest.mark.parametrize(
    "defect,reason",
    [
        ({"expired": True}, "certificate has expired"),
        ({"valid_for": x509.DNSName("other.example")}, "IP address mismatch"),
        ({"valid_for": None, "host": "localhost"}, "Hostname mismatch"),
        ({"forged": True}, "certificate signature failure|unable to get local issuer"),
    ],
    ids=["expired", "wrong host", "host only in common name", "forged issuer"],
)
@pytest.mark.parametrize(
    "trust",
    [TlsServer.accept_certificate, TlsServer.import_root, lambda server: str(server.root_path)],
    ids=["accepted certificate", "accepted root", "CA bundle"],
)
def test_invalid_server_certificate_is_rejected(
    get: Get,
    start_server: StartServer,
    trust: Callable[[TlsServer], str],
    defect: Any,
    reason: str,
) -> None:
    """Accepting a certificate waives strict checks on its form, and no other check."""
    if "forged" in defect and trust is TlsServer.accept_certificate:
        pytest.skip("Accepting this exact certificate does not depend on its issuer")
    server = start_server(strict=True, **defect)

    with pytest.raises(requests.exceptions.SSLError, match=reason):
        get(server, trust(server))
    assert server.requests == []


def _tls_settings(context: ssl.SSLContext) -> Dict[str, Any]:
    settings = {name: getattr(context, name) for name in dir(context) if name[0] != "_"}
    settings = {name: value for name, value in settings.items() if not callable(value)}
    return {**settings, "ciphers": context.get_ciphers()}


@pytest.fixture
def urllib3_settings(monkeypatch: pytest.MonkeyPatch) -> Dict[str, Any]:
    """Every setting urllib3 chooses when it verifies without the OS store."""
    with monkeypatch.context() as without_os_trust:
        without_os_trust.setattr(ssl, "SSLContext", _PYTHON_SSL_CONTEXT)
        without_os_trust.setattr(urllib3_ssl, "SSLContext", _PYTHON_SSL_CONTEXT)
        return _tls_settings(urllib3_ssl.create_urllib3_context())


def test_ca_bundle_settings_match_urllib3(
    start_server: StartServer, urllib3_settings: Dict[str, Any]
) -> None:
    """Building our own context must not weaken, or miss, anything urllib3 sets."""
    context = ssl_trust.create_certificate_file_context(str(start_server().root_path))

    assert _tls_settings(context) == urllib3_settings


@pytest.mark.parametrize("trust", [TlsServer.accept_certificate, TlsServer.import_root])
def test_accepted_certificate_settings_only_bypass_strict_checks(
    start_server: StartServer,
    urllib3_settings: Dict[str, Any],
    trust: Callable[[TlsServer], str],
) -> None:
    """The strict-check bypass is the only difference from urllib3's settings."""
    context = ssl_trust.create_certificate_file_context(trust(start_server()))

    flags = urllib3_settings["verify_flags"] & ~ssl.VERIFY_X509_STRICT
    flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    assert _tls_settings(context) == {**urllib3_settings, "verify_flags": flags}


def test_old_tls_versions_are_refused_whatever_python_allows(
    start_server: StartServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TLS 1.2 is required even if this build of Python defaults to older versions."""

    class PermissiveContext(ssl_trust._NonOsTlsContext):
        def __new__(cls, *args: Any) -> "PermissiveContext":
            context = super().__new__(cls, *args)
            context.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
            return context

    monkeypatch.setattr(ssl_trust, "_NonOsTlsContext", PermissiveContext)
    context = ssl_trust.create_certificate_file_context(str(start_server().root_path))

    assert context.minimum_version == ssl.TLSVersion.TLSv1_2


def test_disabled_verification_accepts_any_server(get: Get, start_server: StartServer) -> None:
    """Verification can still be turned off."""
    assert get(start_server(), False) == 200


def test_requests_overlap_without_changing_global_tls(get: Get, start_server: StartServer) -> None:
    """Requests run at the same time and leave other connections' TLS settings alone."""
    server = start_server()
    verify = server.accept_certificate()
    both_in_flight = threading.Barrier(2, timeout=5)
    seen: List[object] = []

    def on_request() -> None:
        both_in_flight.wait()
        seen.extend((ssl.SSLContext, urllib3_ssl.SSLContext))

    server.on_request = on_request

    with ThreadPoolExecutor(2) as executor:
        statuses = list(executor.map(lambda _: get(server, verify), range(2)))

    assert statuses == [200, 200]
    assert seen == [truststore.SSLContext] * 4


def test_ca_bundle_covers_every_server_in_it(
    get: Get, start_server: StartServer, tmp_path: Path
) -> None:
    """A CA bundle, unlike an accepted certificate, is not limited to one server."""
    server, other, outsider = (start_server(strict=True) for _ in range(3))
    bundle = tmp_path / "bundle.pem"
    bundle.write_bytes(server.root_path.read_bytes() + other.root_path.read_bytes())

    assert get(server, str(bundle), f"/?to={other.url}/next") == 200
    assert other.requests == ["GET /next"]
    with pytest.raises(requests.exceptions.SSLError, match="CERTIFICATE_VERIFY_FAILED"):
        get(outsider, str(bundle))


def test_accepted_certificate_takes_precedence_over_environment_bundle(
    get: Get, start_server: StartServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """REQUESTS_CA_BUNDLE does not replace the certificate accepted for a server."""
    server, other = start_server(), start_server()
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(other.root_path))

    assert get(server, server.accept_certificate()) == 200


def test_accepted_certificate_rejects_redirect_to_another_server(
    get: Get, start_server: StartServer
) -> None:
    """Redirects stay on the server whose certificate was accepted."""
    server, other = start_server(), start_server()
    verify = server.accept_certificate()

    assert get(server, verify, "/?to=/next") == 200
    with pytest.raises(requests.exceptions.SSLError, match="cross-origin"):
        get(server, verify, f"/?to={other.url}/next")
    assert other.requests == []


def test_accepted_certificate_applies_through_a_proxy(
    get: Get, start_server: StartServer, proxied_hosts: List[str]
) -> None:
    """A proxied connection verifies the server with the same certificate."""
    server = start_server()

    assert get(server, server.accept_certificate()) == 200
    assert proxied_hosts == [server.url.removeprefix("https://")]


def test_streamed_body_is_readable_after_the_request_returns(start_server: StartServer) -> None:
    """Downloads still stream even though the request's session is already closed."""
    server = start_server()

    response = send_request(
        "GET", server.url, verify=server.accept_certificate(), stream=True, timeout=10
    )

    assert b"".join(response.iter_content(1024)) == BODY


@pytest.mark.parametrize(
    "method,options",
    [
        ("GET", {}),
        ("POST", {"payload": {}}),
        ("POST", {"files": {"file": b"content"}}),
        ("PUT", {"payload": {}}),
        ("PATCH", {"payload": {}}),
        ("DELETE", {}),
    ],
)
def test_api_requests_use_the_accepted_certificate(
    start_server: StartServer, method: str, options: Any
) -> None:
    """Every method of the shared API helper verifies with the accepted certificate."""
    server = start_server()
    server.accept_certificate()

    response = make_api_request(
        method, f"{server.url}/api", credential="key", handle_errors=False, **options
    )

    assert response.status_code == 200
    assert server.requests == [f"{method} /api"]


def test_inspection_reports_an_untrusted_servers_certificate(start_server: StartServer) -> None:
    """Certificate details are available before the server is trusted."""
    server = start_server()

    details = inspect_server_certificate(server.url)

    assert details.fingerprint == server.certificate.fingerprint(hashes.SHA256()).hex().upper()
    assert (details.subject, details.issuer) == ("commonName=server 0", "commonName=root 0")
    assert not details.self_signed
    assert details.pem == _pem(server.certificate)


def test_concurrent_first_use_of_an_accepted_certificate(start_server: StartServer) -> None:
    """Threads together find, and trim, a certificate saved with its issuer."""
    server = start_server()
    details = inspect_server_certificate(server.url)
    details = replace(details, pem=details.pem + server.root_path.read_bytes())

    with ThreadPoolExecutor(16) as executor:
        for _ in range(20):
            path = save_accepted_certificate(details)
            found = list(
                executor.map(lambda _: get_accepted_certificate_path(server.url), range(16))
            )
            assert found == [path] * 16
    assert x509.load_pem_x509_certificates(path.read_bytes()) == [server.certificate]
