"""Local HTTPS login tests without external services or credential-store access.

These run the real CLI in subprocesses against a loopback self-signed server. They
need no SystemLink environment; they live under e2e only because they are slow.
"""

import ipaddress
import json
import os
import ssl
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Iterator, NamedTuple, Optional

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from slcli.utils import ExitCodes


class _ServiceHandler(BaseHTTPRequestHandler):
    """Return synthetic successful SystemLink service responses."""

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler interface
        """Respond to a service probe."""
        payload = json.dumps({"v1": {}, "version": "1"}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler interface
        """Consume a query body and respond to a service probe."""
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.do_GET()

    def log_message(self, format: str, *args: object) -> None:
        """Suppress routine HTTP access logs."""
        pass


class _TlsServer(NamedTuple):
    """A running self-signed HTTPS server."""

    url: str
    fingerprint: str
    certificate_pem: bytes


@pytest.fixture
def self_signed_server(tmp_path: Path) -> Iterator[_TlsServer]:
    """Serve synthetic SystemLink endpoints over real self-signed TLS on loopback."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    certificate_pem = certificate.public_bytes(serialization.Encoding.PEM)
    with _serve_tls(tmp_path, key, certificate_pem) as url:
        yield _TlsServer(
            url, certificate.fingerprint(hashes.SHA256()).hex().upper(), certificate_pem
        )


@pytest.fixture
def sls_generated_ca_server(tmp_path: Path) -> Iterator[_TlsServer]:
    """Serve a leaf issued by a CA shaped like SystemLink Server's generated root.

    The root has Basic Constraints with a path length but no Key Usage extension,
    which Python 3.13+ strict X.509 verification rejects.
    """
    now = datetime.now(timezone.utc)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "slcli-test-self-signed")])
    ca_certificate = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    leaf_certificate = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")]))
        .issuer_name(ca_name)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False
        )
        .sign(ca_key, hashes.SHA256())
    )
    leaf_pem = leaf_certificate.public_bytes(serialization.Encoding.PEM)
    chain_pem = leaf_pem + ca_certificate.public_bytes(serialization.Encoding.PEM)
    with _serve_tls(tmp_path, leaf_key, chain_pem) as url:
        yield _TlsServer(url, leaf_certificate.fingerprint(hashes.SHA256()).hex().upper(), leaf_pem)


@contextmanager
def _serve_tls(
    tmp_path: Path, key: ec.EllipticCurvePrivateKey, certificate_chain_pem: bytes
) -> Iterator[str]:
    """Run the synthetic service handler over TLS and yield its URL."""
    certificate_file = tmp_path / "certificate.pem"
    key_file = tmp_path / "key.pem"
    certificate_file.write_bytes(certificate_chain_pem)
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certificate_file, key_file)
    with ThreadingHTTPServer(("127.0.0.1", 0), _ServiceHandler) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield f"https://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(timeout=10)
            assert not thread.is_alive(), "Local TLS server did not stop."


def _cli_environment(config_file: Path) -> dict[str, str]:
    """Return an environment that isolates the CLI to a temporary config."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("SLCLI_")}
    for name in ("REQUESTS_CA_BUNDLE", "SSL_CERT_FILE"):
        env.pop(name, None)
    env.update(SLCLI_CONFIG=str(config_file), PYTHONIOENCODING="utf-8", NO_PROXY="127.0.0.1")
    return env


def _run_cli(
    env: dict[str, str], *args: str, input: Optional[str] = None
) -> subprocess.CompletedProcess[str]:
    """Run the CLI in a subprocess, optionally answering prompts."""
    return subprocess.run(
        [sys.executable, "-m", "slcli", *args],
        env=env,
        input=input,
        stdin=None if input is not None else subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )


@pytest.mark.e2e
@pytest.mark.e2e_no_server
@pytest.mark.parametrize("command", [["login"], ["config", "add"]])
@pytest.mark.parametrize("trust_certificate", [False, True])
def test_login_self_signed_tls(
    command: list[str], trust_certificate: bool, self_signed_server: _TlsServer, tmp_path: Path
) -> None:
    """Reject untrusted TLS despite an insecure active profile, then opt out or trust."""
    server = self_signed_server
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    config_file = config_dir / "config.json"
    old_profile = {"server": server.url, "web-url": server.url, "ssl-verify": False}
    config_file.write_text(
        json.dumps({"current-profile": "old", "profiles": {"old": old_profile}}),
        encoding="utf-8",
    )
    env = _cli_environment(config_file)
    args = [
        *command,
        "--profile",
        "new",
        "--url",
        server.url,
        "--web-url",
        server.url,
        "--api-key",
        "a" * 42,
        "--workspace",
        "",
        "--credential-store",
        "file",
    ]

    def run(*extra: str) -> subprocess.CompletedProcess[str]:
        return _run_cli(env, *args, *extra)

    def profiles() -> dict[str, dict[str, object]]:
        return json.loads(config_file.read_text(encoding="utf-8"))["profiles"]

    # A fingerprint mismatch is only reachable after real certificate verification fails,
    # so it proves the insecure active profile did not leak into this login.
    rejected = run("--trust-fingerprint", "0" * 64)
    assert rejected.returncode == ExitCodes.INVALID_INPUT, rejected.stdout + rejected.stderr
    assert "new" not in profiles()

    option = (
        ("--trust-fingerprint", server.fingerprint) if trust_certificate else ("--no-ssl-verify",)
    )
    accepted = run(*option)
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    saved = profiles()
    assert saved["old"]["ssl-verify"] is False
    assert saved["new"].get("ssl-verify", True) is trust_certificate
    trusted = list((config_dir / "trust").glob("*.pem"))
    if trust_certificate:
        assert [path.read_bytes() for path in trusted] == [server.certificate_pem]
    else:
        assert trusted == []


@pytest.mark.e2e
@pytest.mark.e2e_no_server
def test_login_no_strict_x509_accepts_sls_generated_ca(
    sls_generated_ca_server: _TlsServer, tmp_path: Path
) -> None:
    """Strict X.509 rejects an SLS-style CA; --no-strict-x509 trusts it for the profile."""
    server = sls_generated_ca_server
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    config_file = config_dir / "config.json"
    env = _cli_environment(config_file)
    login = [
        "login",
        "--profile",
        "sls",
        "--url",
        server.url,
        "--web-url",
        server.url,
        "--api-key",
        "a" * 42,
        "--workspace",
        "",
        "--credential-store",
        "file",
        "--trust-fingerprint",
        server.fingerprint,
    ]

    strict = _run_cli(env, *login)
    if sys.version_info >= (3, 13):
        assert strict.returncode == ExitCodes.NETWORK_ERROR, strict.stdout + strict.stderr
        assert "--no-strict-x509" in strict.stdout + strict.stderr
        assert not config_file.exists()
        assert list((config_dir / "trust").glob("*.pem")) == []

    relaxed = _run_cli(env, *login, "--no-strict-x509")
    assert relaxed.returncode == 0, relaxed.stdout + relaxed.stderr
    profile = json.loads(config_file.read_text(encoding="utf-8"))["profiles"]["sls"]
    assert profile["x509-strict"] is False
    assert "ssl-verify" not in profile
    trusted = list((config_dir / "trust").glob("*.pem"))
    assert [path.read_bytes() for path in trusted] == [server.certificate_pem]

    info = _run_cli(env, "info", "--format", "json")
    assert info.returncode == 0, info.stdout + info.stderr
    status = json.loads(info.stdout)
    assert (status["server_reachable"], status.get("certificate_error")) == (True, None)


@pytest.mark.e2e
@pytest.mark.e2e_no_server
@pytest.mark.skipif(sys.version_info < (3, 13), reason="strict X.509 is a Python 3.13+ default")
def test_strict_x509_failures_guide_users_to_the_setting(
    sls_generated_ca_server: _TlsServer, tmp_path: Path
) -> None:
    """Login offers the relaxation; strict profiles explain the fix on commands and info."""
    server = sls_generated_ca_server
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    config_file = config_dir / "config.json"
    env = _cli_environment(config_file)
    login = ["login", "--profile", "sls", "--url", server.url, "--web-url", server.url]
    login += ["--api-key", "a" * 42, "--workspace", "", "--credential-store", "file"]

    declined = _run_cli(env, *login, input="y\nn\n")
    assert declined.returncode == ExitCodes.NETWORK_ERROR, declined.stdout + declined.stderr
    assert "--no-strict-x509" in declined.stdout + declined.stderr
    assert not config_file.exists()

    accepted = _run_cli(env, *login, input="y\ny\n")
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    config = json.loads(config_file.read_text(encoding="utf-8"))
    assert config["profiles"]["sls"]["x509-strict"] is False

    config["profiles"]["sls"].pop("x509-strict")
    config_file.write_text(json.dumps(config), encoding="utf-8")
    hint = "slcli login -p sls --no-strict-x509"
    command = _run_cli(env, "workspace", "list", "--format", "json")
    assert command.returncode == ExitCodes.NETWORK_ERROR, command.stdout + command.stderr
    assert hint in command.stderr
    info = _run_cli(env, "info")
    assert "Server unreachable" in info.stdout and hint in info.stderr, info.stdout + info.stderr
