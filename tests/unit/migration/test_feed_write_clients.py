"""Tests for feed write and download clients and the feed request limits."""

import io
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from typing import Any, Iterator, List, Tuple
from unittest.mock import MagicMock

import pytest
import requests

from slcli.migration import limits
from slcli.migration.connection import MigrationConnection
from slcli.migration.feeds import destination_client as destination_module
from slcli.migration.feeds.client import (
    SOURCE_MISSING,
    UNKNOWN_LENGTH,
    SourceFeedClient,
    SourcePackageError,
)
from slcli.migration.feeds.destination_client import DestinationFeedClient, FeedApiError
from slcli.migration.feeds.models import DiscoveredPackage
from slcli.migration.streaming import FileContent


def _response(status: int, body: bytes = b"{}", headers: Any = None) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response.raw = io.BytesIO(body)
    response.headers.update(headers or {})
    return response


def _connection(readonly: bool = False) -> MigrationConnection:
    return MigrationConnection("profile", "https://server", {}, readonly=readonly)


@pytest.fixture
def slots(monkeypatch: pytest.MonkeyPatch) -> List[str]:
    taken: List[str] = []

    @contextmanager
    def concurrency(name: str, **_kwargs: object) -> Iterator[None]:
        taken.append(name)
        yield
        taken.append("released")

    monkeypatch.setattr(destination_module, "concurrency", concurrency)
    return taken


@pytest.fixture
def upload_server() -> Iterator[Tuple[str, List[bytes], List[int]]]:
    """Serve one back-pressure response followed by successful uploads."""
    bodies: List[bytes] = []
    statuses = [503, 200]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler naming
            length = int(self.headers["Content-Length"])
            self.connection.settimeout(0.5)
            body = bytearray()
            try:
                while len(body) < length:
                    chunk = self.rfile.read1(length - len(body))
                    if not chunk:
                        break
                    body.extend(chunk)
            except TimeoutError:
                pass
            bodies.append(bytes(body))
            self.send_response(statuses[min(len(bodies) - 1, len(statuses) - 1)])
            self.send_header("Retry-After", "0")
            response = b'{"id": "p", "fileName": "a.nipkg"}'
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", bodies, statuses
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize("status", [429, 503])
def test_upload_surfaces_back_pressure_without_replaying_body(
    status: int,
    upload_server: Tuple[str, List[bytes], List[int]],
    slots: List[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even Retry-After responses reach apply without replaying the consumed body."""
    url, bodies, statuses = upload_server
    statuses[0] = status
    monkeypatch.setattr(limits, "rate_limit", lambda *args, **kwargs: None)
    client = DestinationFeedClient(MigrationConnection("destination", url, {}))

    @contextmanager
    def open_content() -> Iterator[FileContent]:
        yield FileContent(chunks=iter([b"package-content"]), length=15)

    with pytest.raises(FeedApiError) as raised:
        client.upload_package("feed", "a.nipkg", open_content)

    assert raised.value.status == status
    assert len(bodies) == 1
    assert client.upload_package("feed", "a.nipkg", open_content).id == "p"
    assert len(bodies) == 2
    assert all(b"package-content" in body for body in bodies)


def test_create_feed_posts_mapped_values_and_omits_empty_description() -> None:
    """A feed is created in the mapped workspace; empty descriptions are left out."""
    write = MagicMock()
    write.post.return_value = _response(
        201,
        b'{"id": "f", "name": "Feed", "platform": "WINDOWS", "workspace": "w"}',
    )
    client = DestinationFeedClient(_connection(), MagicMock(), write)

    feed = client.create_feed("Feed", "", "WINDOWS", "w")

    assert feed.id == "f"
    assert write.post.call_args.kwargs["json"] == {
        "name": "Feed",
        "platform": "WINDOWS",
        "workspace": "w",
    }


def test_create_feed_reports_error_name_and_status() -> None:
    """A rejected create surfaces the service error name for reconciliation."""
    write = MagicMock()
    write.post.return_value = _response(400, b'{"error": {"name": "DuplicateFeedNameError"}}')
    client = DestinationFeedClient(_connection(), MagicMock(), write)

    with pytest.raises(FeedApiError) as raised:
        client.create_feed("Feed", None, "WINDOWS", "w")

    assert (raised.value.status, raised.value.error_name) == (400, "DuplicateFeedNameError")


def test_write_refuses_readonly_profile() -> None:
    """A readonly destination profile never sends a write."""
    write = MagicMock()
    client = DestinationFeedClient(_connection(readonly=True), MagicMock(), write)

    with pytest.raises(ValueError, match="readonly"):
        client.create_feed("Feed", None, "WINDOWS", "w")
    write.post.assert_not_called()


def test_upload_streams_package_field_inside_an_upload_slot(slots: List[str]) -> None:
    """The source opens only after a slot is held, and never overwrites."""
    write = MagicMock()

    def post(*_args: object, **kwargs: Any) -> requests.Response:
        body = b"".join(kwargs["data"])
        assert b'name="package"; filename="a.nipkg"' in body
        assert b"data" in body
        return _response(200, b'{"id": "p", "fileName": "a.nipkg"}')

    write.post.side_effect = post

    @contextmanager
    def open_content() -> Iterator[FileContent]:
        slots.append("opened")
        yield FileContent(chunks=[b"data"], length=4)

    client = DestinationFeedClient(_connection(), MagicMock(), write)
    package = client.upload_package("feed", "a.nipkg", open_content)

    assert package.id == "p"
    assert slots == [limits.FEED_UPLOAD_CONCURRENCY_LIMIT, "opened", "released"]
    assert write.post.call_args.kwargs["params"] == {"shouldOverwrite": "false"}


def test_upload_without_response_has_no_status(slots: List[str]) -> None:
    """A connection failure is reported as an ambiguous error with no status."""
    write = MagicMock()
    write.post.side_effect = requests.ConnectionError()

    @contextmanager
    def open_content() -> Iterator[FileContent]:
        yield FileContent(chunks=[b"data"], length=4)

    client = DestinationFeedClient(_connection(), MagicMock(), write)
    with pytest.raises(FeedApiError) as raised:
        client.upload_package("feed", "a.nipkg", open_content)

    assert raised.value.status is None


@pytest.mark.parametrize(
    ("status", "headers", "size", "expected"),
    [
        (404, {}, 4, (SOURCE_MISSING, True)),
        (403, {}, 4, ("HTTP403", True)),
        (503, {}, 4, ("HTTP503", False)),
        (200, {}, None, (UNKNOWN_LENGTH, True)),
    ],
)
def test_download_classifies_failures(status: int, headers: Any, size: Any, expected: Any) -> None:
    """Missing packages and client errors are terminal; server errors are retryable."""
    session = MagicMock()
    session.get.return_value = _response(status, b"", headers)
    client = SourceFeedClient(_connection(), session)
    package = DiscoveredPackage(id="id", file_name="a.nipkg", size_bytes=size)

    with pytest.raises(SourcePackageError) as raised:
        with client.download_package(package):
            pass

    assert (raised.value.error_type, raised.value.terminal) == expected


def test_download_streams_with_identity_encoding_and_planned_size() -> None:
    """Without Content-Length, the planned size gives the streamed length."""
    session = MagicMock()
    session.get.return_value = _response(200, b"data")
    client = SourceFeedClient(_connection(), session)
    package = DiscoveredPackage(
        id="id", file_name="a.nipkg", size_bytes=4, download_path="/nirepo/v1/files/x"
    )

    with client.download_package(package) as content:
        assert (b"".join(content.chunks), content.length) == (b"data", 4)

    call = session.get.call_args
    assert call.args[0] == "https://server/nirepo/v1/files/x"
    assert call.kwargs["headers"]["Accept-Encoding"] == "identity"
    assert call.kwargs["stream"] is True


def test_feed_requests_take_a_rate_limit_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every destination feed request through a connection session is rate limited."""
    taken: List[str] = []
    monkeypatch.setattr(limits, "rate_limit", lambda name, **_: taken.append(name))
    sent: List[str] = []

    def send(_self: object, request: requests.PreparedRequest, *_a: Any, **_k: Any) -> Any:
        sent.append(str(request.url))
        return _response(200)

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    session = _connection().create_session()

    session.get("https://server/nifeed/v1/feeds")
    session.get("https://server/niuser/v1/users")

    assert taken == [limits.FEED_REQUEST_RATE_LIMIT]
    assert len(sent) == 2


def test_ensure_migration_limits_upserts_rate_and_upload_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The run's Prefect server gets both feed limits before a flow starts."""
    client = MagicMock()
    client.__enter__.return_value = client
    monkeypatch.setattr(limits, "get_client", lambda **_: client)

    limits.ensure_migration_limits()

    calls = client.upsert_global_concurrency_limit_by_name.call_args_list
    assert [call.args for call in calls] == [
        (limits.FEED_REQUEST_RATE_LIMIT, limits.FEED_REQUEST_RATE),
        (limits.FEED_UPLOAD_CONCURRENCY_LIMIT, limits.FEED_UPLOAD_CONCURRENCY),
    ]
    assert calls[0].kwargs == {"slot_decay_per_second": float(limits.FEED_REQUEST_RATE)}
