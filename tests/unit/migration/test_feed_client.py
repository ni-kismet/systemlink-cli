"""Contract tests for the SLS feed client used by migration discovery."""

import json
import logging
import uuid
from typing import Any, Dict, List, Optional

import pytest
import requests

from slcli.migration.connection import MigrationConnection
from slcli.migration.feeds.client import (
    REQUEST_ID_HEADER,
    SourceFeed,
    SourceFeedClient,
    SourcePackage,
)

CONNECTION = MigrationConnection("source", "https://source", {"x-ni-api-key": "secret-key"})


def _response(body: Any, status: int = 200) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode("utf-8")
    return response


class FakeSession:
    """Record GET requests and return configured responses or raise errors."""

    def __init__(self, *responses: Any) -> None:
        """Store the pending responses; an exception instance is raised instead."""
        self._responses = list(responses)
        self.calls: List[Dict[str, Any]] = []

    def get(self, url: str, **kwargs: Any) -> requests.Response:
        """Record a request and return the next response."""
        self.calls.append({"url": url, **kwargs})
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _client(session: FakeSession) -> SourceFeedClient:
    return SourceFeedClient(CONNECTION, session)  # type: ignore[arg-type]


def test_list_feeds_omits_package_references_and_parses_fields() -> None:
    """Feeds keep source values; ``feedName`` is used when ``name`` is missing."""
    session = FakeSession(
        _response(
            {
                "feeds": [
                    {
                        "id": "f1",
                        "feedName": "Drivers",
                        "description": None,
                        "platform": "ni-linux-rt",
                        "workspace": "ws",
                        "packageSources": ["http://upstream"],
                        "ready": False,
                        "unknown": 1,
                    },
                    {"id": "f2", "name": "Tools", "feedName": "Tools", "platform": "windows"},
                ]
            }
        )
    )

    feeds = _client(session).list_feeds()

    assert session.calls[0]["url"] == "https://source/nirepo/v1/feeds"
    assert session.calls[0]["params"] == {"omitPackageReferences": "true"}
    assert feeds == [
        SourceFeed(
            id="f1",
            name="Drivers",
            description=None,
            platform="ni-linux-rt",
            workspace="ws",
            package_sources=["http://upstream"],
            ready=False,
        ),
        SourceFeed(id="f2", name="Tools", platform="windows"),
    ]


def test_list_packages_requests_one_feed_without_feed_references() -> None:
    """The feed ID is one escaped path segment; feed references are omitted."""
    session = FakeSession(
        _response(
            {
                "packages": [
                    {
                        "id": "p1",
                        "fileUri": "/nirepo/v1/files/packages/a.ipk",
                        "metadata": {"fileName": "a.ipk", "size": 10},
                    }
                ]
            }
        )
    )

    [package] = _client(session).list_packages("a/b")

    assert session.calls[0]["url"] == "https://source/nirepo/v1/feeds/a%2Fb/packages"
    assert session.calls[0]["params"] == {"omitFeedReferences": "true"}
    assert (package.id, package.file_uri, package.metadata.file_name, package.metadata.size) == (
        "p1",
        "/nirepo/v1/files/packages/a.ipk",
        "a.ipk",
        10,
    )


@pytest.mark.parametrize(
    ("attributes", "md5"),
    [
        ({"MD5sum": "ABCDEF"}, "abcdef"),
        ({"MD5Sum": "0123"}, "0123"),
        ({"MD5sum": " "}, None),
        ({}, None),
    ],
)
def test_package_md5_is_comparable_with_computed_digests(
    attributes: Dict[str, str], md5: Optional[str]
) -> None:
    """SLS keeps the checksum a package claims, so read either key and compare lowercase hex."""
    package = SourcePackage.model_validate(
        {"id": "p", "metadata": {"fileName": "a.ipk", "attributes": attributes}}
    )

    assert package.md5 == md5


def test_each_call_sends_a_new_request_id() -> None:
    """Every request carries a distinct UUID ``X-Request-Id``."""
    session = FakeSession(_response({"feeds": []}), _response({"packages": []}))
    client = _client(session)

    client.list_feeds()
    client.list_packages("f1")

    ids = [call["headers"][REQUEST_ID_HEADER] for call in session.calls]
    assert len(set(ids)) == 2
    assert all(uuid.UUID(request_id) for request_id in ids)


def test_successful_call_logs_request_id_at_debug(caplog: pytest.LogCaptureFixture) -> None:
    """A completed call logs its path, status, and request ID."""
    session = FakeSession(_response({"feeds": []}))

    with caplog.at_level(logging.DEBUG, logger="slcli.migration.feeds.client"):
        _client(session).list_feeds()

    request_id = session.calls[0]["headers"][REQUEST_ID_HEADER]
    assert "GET /feeds status=200" in caplog.text
    assert request_id in caplog.text


def test_http_error_is_logged_and_raised(caplog: pytest.LogCaptureFixture) -> None:
    """A failed call logs path, feed, status, and request ID, never the API key."""
    session = FakeSession(_response({"error": "boom"}, status=503))

    with caplog.at_level(logging.DEBUG, logger="slcli.migration.feeds.client"):
        with pytest.raises(requests.HTTPError):
            _client(session).list_packages("f1")

    request_id = session.calls[0]["headers"][REQUEST_ID_HEADER]
    [record] = [r for r in caplog.records if r.levelno == logging.ERROR]
    message = record.getMessage()
    assert "GET /feeds/f1/packages" in message
    assert "feed=f1" in message
    assert "status=503" in message
    assert request_id in message
    assert "secret-key" not in caplog.text
    assert "boom" not in caplog.text


def test_connection_error_is_logged_and_raised(caplog: pytest.LogCaptureFixture) -> None:
    """A connection failure logs the exception type and request ID, then propagates."""
    session = FakeSession(requests.ConnectionError("refused"))

    with caplog.at_level(logging.ERROR, logger="slcli.migration.feeds.client"):
        with pytest.raises(requests.ConnectionError):
            _client(session).list_feeds()

    request_id = session.calls[0]["headers"][REQUEST_ID_HEADER]
    assert "error=ConnectionError" in caplog.text
    assert request_id in caplog.text
