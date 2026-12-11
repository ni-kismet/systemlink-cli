"""Tests for server trust evidence."""

import hashlib
import ssl
from typing import List, Optional, Tuple

import pytest

from slcli.migration import trust
from slcli.migration.trust import (
    ServerChangedError,
    ServerEvidence,
    certificate_sha256,
    certificate_change,
    normalize_url,
    verify_url,
)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("HTTPS://Server.Example/", "https://server.example"),
        ("https://server.example:443/sub/", "https://server.example/sub"),
        ("http://server.example:80", "http://server.example"),
        ("https://server.example:8443", "https://server.example:8443"),
        ("https://[::1]:8443/", "https://[::1]:8443"),
    ],
)
def test_equivalent_urls_normalize_identically(url: str, expected: str) -> None:
    assert normalize_url(url) == expected


def test_certificate_fingerprint_hashes_the_der_certificate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    der = b"certificate"
    requested: List[Tuple[str, int]] = []

    def get_server_certificate(address: Tuple[str, int], timeout: float) -> str:
        requested.append(address)
        return ssl.DER_cert_to_PEM_cert(der)

    monkeypatch.setattr(trust.ssl, "get_server_certificate", get_server_certificate)

    assert certificate_sha256("https://server:8443/x") == hashlib.sha256(der).hexdigest()
    assert requested == [("server", 8443)]


def test_unreachable_or_plain_http_server_has_no_fingerprint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unreachable(address: Tuple[str, int], timeout: float) -> str:
        raise ConnectionRefusedError()

    monkeypatch.setattr(trust.ssl, "get_server_certificate", unreachable)

    assert certificate_sha256("https://server") is None
    assert certificate_sha256("http://server") is None


def test_different_url_rejects_the_run() -> None:
    with pytest.raises(ServerChangedError, match="source profile now points to https://b"):
        verify_url("source", ServerEvidence(url="https://a"), "https://B/")


def test_equivalent_url_is_accepted() -> None:
    verify_url("source", ServerEvidence(url="https://a"), "HTTPS://A:443/")


@pytest.mark.parametrize(
    ("saved", "current", "changed"),
    [
        ("a" * 64, "a" * 64, False),
        ("a" * 64, "b" * 64, True),
        (None, "b" * 64, False),
        ("a" * 64, None, False),
    ],
)
def test_only_a_known_certificate_change_is_reported(
    saved: Optional[str], current: Optional[str], changed: bool
) -> None:
    change = certificate_change(ServerEvidence(url="https://a", certificate_sha256=saved), current)

    assert (change is not None) is changed
