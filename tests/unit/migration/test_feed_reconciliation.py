"""Tests for destination feed reconciliation and its read client."""

import json
import logging
import uuid
from typing import Any, Dict, List, Literal, Optional, Sequence

import pytest
import requests

from slcli.migration.connection import MigrationConnection
from slcli.migration.feeds import reconciliation_task as reconciliation_task_module
from slcli.migration.feeds.destination_client import (
    DestinationFeed,
    DestinationFeedClient,
    DestinationPackage,
)
from slcli.migration.feeds.models import (
    DiscoveredFeed,
    DiscoveredPackage,
    FeedConflict,
    FeedDiscovery,
    FeedReconciliation,
    PackageConflict,
    PackageReconciliation,
)
from slcli.migration.feeds.reconciliation import reconcile_feed, reconcile_feeds
from slcli.migration.feeds.reconciliation_task import reconcile_feeds_task
from slcli.migration.workspace_client import Workspace

CONNECTION = MigrationConnection("destination", "https://destination", {"x-ni-api-key": "secret"})


def _response(body: Any, status: int = 200) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode("utf-8")
    return response


class FakeSession:
    """Record destination GETs and return configured responses."""

    def __init__(self, *responses: Any) -> None:
        """Store responses to return in order."""
        self.responses = list(responses)
        self.calls: List[Dict[str, Any]] = []

    def get(self, url: str, **kwargs: Any) -> requests.Response:
        self.calls.append({"url": url, **kwargs})
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeDestination:
    """Configurable destination reads for reconciliation tests."""

    def __init__(
        self,
        feeds: Optional[Dict[str, Sequence[DestinationFeed]]] = None,
        packages: Optional[Dict[str, Sequence[DestinationPackage]]] = None,
        errors: Optional[Dict[str, requests.HTTPError]] = None,
    ) -> None:
        """Configure destination lists, package lists, and injected HTTP failures."""
        self.feeds = feeds or {}
        self.packages = packages or {}
        self.errors = errors or {}
        self.feed_calls: List[Optional[str]] = []
        self.package_calls: List[str] = []

    def list_feeds(self, workspace_id: Optional[str]) -> Sequence[DestinationFeed]:
        self.feed_calls.append(workspace_id)
        if f"feeds:{workspace_id}" in self.errors:
            raise self.errors[f"feeds:{workspace_id}"]
        return self.feeds.get(workspace_id or "", ())

    def list_packages(self, feed_id: str) -> Sequence[DestinationPackage]:
        self.package_calls.append(feed_id)
        if f"packages:{feed_id}" in self.errors:
            raise self.errors[f"packages:{feed_id}"]
        return self.packages.get(feed_id, ())


def _planned_feed(
    feed_id: str = "source-feed",
    name: str = "Feed",
    workspace: str = "Lab",
    *,
    packages: Sequence[DiscoveredPackage] = (),
    description: Optional[str] = None,
) -> DiscoveredFeed:
    return DiscoveredFeed(
        id=feed_id,
        name=name,
        description=description,
        platform="windows",
        source_workspace=workspace,
        destination_workspace="Dest",
        destination_name=name,
        destination_description=description,
        destination_platform="WINDOWS",
        packages=tuple(packages),
        decision="include",
    )


def _destination_feed(
    feed_id: str = "destination-feed",
    name: str = "Feed",
    *,
    description: Optional[str] = None,
    platform: str = "WINDOWS",
) -> DestinationFeed:
    return DestinationFeed(
        id=feed_id,
        name=name,
        description=description,
        platform=platform,
        workspace="destination-workspace",
    )


def _http_error(status: int, request_id: str = "request-id") -> requests.HTTPError:
    response = _response({}, status)
    request = requests.Request("GET", "https://destination", headers={"X-Request-Id": request_id})
    response.request = request.prepare()
    error = requests.HTTPError(response=response)
    return error


def test_destination_client_reads_feeds_and_normalizes_package_metadata() -> None:
    """The client passes workspace filters and maps the Valinor package shape."""
    session = FakeSession(
        _response(
            {
                "feeds": [
                    {
                        "id": "feed-1",
                        "name": "Feed",
                        "description": None,
                        "platform": "WINDOWS",
                        "workspace": "workspace-1",
                    }
                ]
            }
        ),
        _response(
            {
                "packages": [
                    {
                        "id": "package-1",
                        "fileName": "a.nipkg",
                        "metadata": {
                            "size": 42,
                            "attributes": {"MD5sum": "ABCDEF"},
                        },
                    },
                    {"id": "package-2", "fileName": "b.nipkg", "metadata": {}},
                ]
            }
        ),
        _response({"feeds": []}),
    )
    client = DestinationFeedClient(CONNECTION, session)  # type: ignore[arg-type]

    feeds = client.list_feeds("workspace-1")
    packages = client.list_packages("feed/1")
    client.list_feeds(None)

    assert feeds == [
        DestinationFeed(
            id="feed-1",
            name="Feed",
            description=None,
            platform="WINDOWS",
            workspace="workspace-1",
        )
    ]
    assert packages == [
        DestinationPackage(id="package-1", file_name="a.nipkg", size=42, md5="abcdef"),
        DestinationPackage(id="package-2", file_name="b.nipkg"),
    ]
    assert session.calls[0]["params"] == {"workspace": "workspace-1"}
    assert session.calls[1]["url"] == ("https://destination/nifeed/v1/feeds/feed%2F1/packages")
    assert session.calls[2]["params"] == {}
    request_ids = [call["headers"]["X-Request-Id"] for call in session.calls]
    assert len(set(request_ids)) == len(request_ids)
    assert all(uuid.UUID(request_id) for request_id in request_ids)


def test_destination_client_logs_http_error_without_credentials(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Failed reads include the request ID and status but not API credentials."""
    session = FakeSession(_response({"error": "private body"}, 403))
    client = DestinationFeedClient(CONNECTION, session)  # type: ignore[arg-type]

    with caplog.at_level(logging.ERROR, logger="slcli.migration.feeds.destination_client"):
        with pytest.raises(requests.HTTPError):
            client.list_feeds("workspace-1")

    assert "status=403" in caplog.text
    assert session.calls[0]["headers"]["X-Request-Id"] in caplog.text
    assert "secret" not in caplog.text
    assert "private body" not in caplog.text


def test_reconcile_feed_handles_workspace_and_feed_candidates() -> None:
    """Exact-name candidate matching records conflicts and avoids package reads."""
    feed = _planned_feed()
    package_calls: List[str] = []

    def list_packages(feed_id: str) -> Sequence[DestinationPackage]:
        package_calls.append(feed_id)
        return ()

    assert reconcile_feed(feed, None, (), list_packages) == FeedReconciliation(action="create")
    assert reconcile_feed(feed, "workspace-id", (), list_packages).action == "create"
    assert (
        reconcile_feed(
            feed,
            "workspace-id",
            [_destination_feed(name="feed")],
            list_packages,
        ).action
        == "create"
    )

    conflict = reconcile_feed(
        feed,
        "workspace-id",
        [_destination_feed(description="different", platform="NI_LINUX_RT")],
        list_packages,
    )
    assert conflict == FeedReconciliation(
        action="skip",
        destination_workspace_id="workspace-id",
        matching_feed_ids=("destination-feed",),
        conflicts=(FeedConflict.PLATFORM, FeedConflict.DESCRIPTION),
    )
    multiple = reconcile_feed(
        feed,
        "workspace-id",
        [_destination_feed("z"), _destination_feed("a")],
        list_packages,
    )
    assert multiple.action == "skip"
    assert multiple.matching_feed_ids == ("a", "z")
    assert package_calls == []


def test_reconcile_feed_treats_null_and_empty_descriptions_as_equal() -> None:
    """Valinor's null and empty descriptions have the same configuration meaning."""
    result = reconcile_feed(
        _planned_feed(description=None),
        "workspace-id",
        [_destination_feed(description="")],
        lambda _feed_id: (),
    )

    assert result.action == "accept_existing"


@pytest.mark.parametrize(
    ("source_md5", "source_size", "destination_md5", "destination_size", "action", "conflict"),
    [
        ("abc", 10, "ABC", 99, "accept_existing", None),
        ("abc", 10, "def", 10, "content_conflict", PackageConflict.MD5_MISMATCH),
        (None, 10, "abc", 10, "accept_existing", None),
        (None, 10, "abc", 11, "content_conflict", PackageConflict.SIZE_MISMATCH),
        (None, None, "abc", None, "content_conflict", PackageConflict.UNVERIFIABLE),
        ("abc", None, None, None, "content_conflict", PackageConflict.UNVERIFIABLE),
        ("abc", 10, None, 10, "content_conflict", PackageConflict.UNVERIFIABLE),
    ],
)
def test_reconcile_feed_compares_same_name_packages(
    source_md5: Optional[str],
    source_size: Optional[int],
    destination_md5: Optional[str],
    destination_size: Optional[int],
    action: Literal["accept_existing", "content_conflict"],
    conflict: Optional[PackageConflict],
) -> None:
    """Package content checks use MD5 first and known sizes as the fallback."""
    feed = _planned_feed(
        packages=(
            DiscoveredPackage(
                id="source-package",
                file_name="a.nipkg",
                size_bytes=source_size,
                md5=source_md5,
            ),
        )
    )
    destination = DestinationPackage(
        id="destination-package",
        file_name="a.nipkg",
        size=destination_size,
        md5=destination_md5,
    )

    result = reconcile_feed(
        feed,
        "workspace-id",
        [_destination_feed()],
        lambda _feed_id: [destination],
    )

    assert result.packages == (
        PackageReconciliation(
            package_id="source-package",
            action=action,
            destination_package_id="destination-package",
            conflict=conflict,
        ),
    )


def test_reconcile_feed_uploads_missing_packages_and_ignores_destination_only() -> None:
    """Only planned package names affect the action and each planned package keeps its order."""
    feed = _planned_feed(
        packages=(
            DiscoveredPackage(id="p1", file_name="missing.nipkg"),
            DiscoveredPackage(id="p2", file_name="present.nipkg", md5="abc", size_bytes=1),
        )
    )
    result = reconcile_feed(
        feed,
        "workspace-id",
        [_destination_feed()],
        lambda _feed_id: [
            DestinationPackage(
                id="destination-package",
                file_name="present.nipkg",
                size=999,
                md5="abc",
            ),
            DestinationPackage(id="extra", file_name="destination-only.nipkg"),
        ],
    )

    assert result.action == "reuse"
    assert result.upload_count == 1
    assert result.accepted_count == 1
    assert result.content_conflict_count == 0
    assert result.packages == (
        PackageReconciliation(package_id="p1", action="upload"),
        PackageReconciliation(
            package_id="p2",
            action="accept_existing",
            destination_package_id="destination-package",
        ),
    )


def test_reconcile_feeds_lists_each_workspace_once_and_preserves_exclusions() -> None:
    """Workspace reads are shared and excluded feeds pass through unchanged."""
    accepted = _planned_feed("source-1", "Feed")
    skipped = _planned_feed("source-2", "Other", description="source")
    skipped = skipped.model_copy(update={"destination_workspace": "Dest"})
    skipped_candidate = _destination_feed(name="Other", description="different")
    excluded = _planned_feed("excluded", "Excluded").model_copy(update={"decision": "exclude"})
    destination = FakeDestination(
        feeds={"destination-id": [_destination_feed(), skipped_candidate]},
        packages={"destination-feed": []},
    )

    result = reconcile_feeds(
        destination,
        FeedDiscovery(feeds=(accepted, skipped, excluded)),
        {"Dest": "destination-id"},
    )

    assert destination.feed_calls == ["destination-id"]
    assert destination.package_calls == ["destination-feed"]
    assert [feed.id for feed in result.feeds] == ["source-1", "source-2", "excluded"]
    assert result.feeds[0].reconciliation is not None
    assert result.feeds[0].reconciliation.action == "accept_existing"
    assert result.feeds[1].reconciliation is not None
    assert result.feeds[1].reconciliation.conflicts == (FeedConflict.DESCRIPTION,)
    assert result.feeds[2] == excluded
    assert result.destination_feed_count is None


def test_reconcile_feeds_records_authorization_failures_and_continues(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A workspace-level 403 affects only that workspace's feeds."""
    denied = _planned_feed("denied-1", "Denied", workspace="Denied").model_copy(
        update={"destination_workspace": "Denied"}
    )
    denied_second = _planned_feed("denied-2", "Also denied", workspace="Denied").model_copy(
        update={"destination_workspace": "Denied"}
    )
    allowed = _planned_feed("allowed", "Allowed", workspace="Allowed").model_copy(
        update={"destination_workspace": "Allowed"}
    )
    destination = FakeDestination(
        feeds={"allowed-id": [_destination_feed(name="Allowed")]},
        packages={"destination-feed": []},
        errors={"feeds:denied-id": _http_error(403)},
    )

    with caplog.at_level(logging.WARNING, logger="slcli.migration.feeds.reconciliation"):
        result = reconcile_feeds(
            destination,
            FeedDiscovery(feeds=(denied, denied_second, allowed)),
            {"Denied": "denied-id", "Allowed": "allowed-id"},
        )

    assert destination.feed_calls == ["denied-id", "allowed-id"]
    assert result.feeds[0].reconciliation is None
    assert result.feeds[0].reconciliation_error_status == 403
    assert result.feeds[1].reconciliation_error_status == 403
    assert result.feeds[2].reconciliation is not None
    assert result.feeds[2].reconciliation.action == "accept_existing"
    assert "status=403" in caplog.text
    assert "request-id" in caplog.text


def test_reconcile_feeds_keeps_package_authorization_failure_feed_unchecked() -> None:
    """A package-list 401 leaves the matching feed unchecked without failing its peers."""
    inaccessible = _planned_feed("one", "One")
    accessible = _planned_feed("two", "Two")
    destination = FakeDestination(
        feeds={
            "destination-id": [
                _destination_feed("feed-one", "One"),
                _destination_feed("feed-two", "Two"),
            ]
        },
        errors={"packages:feed-one": _http_error(401)},
    )

    result = reconcile_feeds(
        destination,
        FeedDiscovery(feeds=(inaccessible, accessible)),
        {"Dest": "destination-id"},
    )

    assert result.feeds[0].reconciliation is None
    assert result.feeds[0].reconciliation_error_status == 401
    assert result.feeds[1].reconciliation is not None
    assert result.feeds[1].reconciliation.action == "accept_existing"


def test_reconcile_feeds_logs_decisions_with_source_and_destination_ids(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Each conflict, unchecked feed, decision, and the totals are logged with their IDs."""
    feeds = (
        _planned_feed("conflict", "Conflict", description="source"),
        _planned_feed("multi", "Multi"),
        _planned_feed(
            "content",
            "Content",
            packages=(DiscoveredPackage(id="p", file_name="a.nipkg", size_bytes=1, md5="abc"),),
        ),
        _planned_feed("denied", "Denied"),
    )
    destination = FakeDestination(
        feeds={
            "destination-id": [
                _destination_feed("conflict-dest", "Conflict", description="different"),
                _destination_feed("multi-b", "Multi"),
                _destination_feed("multi-a", "Multi"),
                _destination_feed("content-dest", "Content"),
                _destination_feed("denied-dest", "Denied"),
            ]
        },
        packages={
            "content-dest": [DestinationPackage(id="dp", file_name="a.nipkg", size=1, md5="def")]
        },
        errors={"packages:denied-dest": _http_error(403)},
    )

    with caplog.at_level(logging.INFO, logger="slcli.migration.feeds.reconciliation"):
        reconcile_feeds(destination, FeedDiscovery(feeds=feeds), {"Dest": "destination-id"})

    assert [record.getMessage() for record in caplog.records] == [
        'Feed "Dest/Conflict" skipped: destination feed conflict-dest has a different '
        "description; feed=conflict source_platform=WINDOWS destination_platform=WINDOWS "
        "source_description=source destination_description=different",
        'Feed "Dest/Multi" skipped: multiple destination feeds match: feed=multi workspace=Lab '
        "destination_feeds=multi-a,multi-b",
        "Feed package content conflict: feed=content package=p file_name=a.nipkg "
        "destination_feed=content-dest destination_package=dp reason=md5_mismatch "
        "source_md5=abc source_size=1 destination_md5=def destination_size=1",
        "Feed reconciliation not checked: workspace=Dest feed=denied status=403 "
        "request_id=request-id",
        "Feed reconciled: feed=conflict workspace=Lab action=skip "
        "destination_feed=conflict-dest upload=0 accepted=0 content_conflicts=0",
        "Feed reconciled: feed=multi workspace=Lab action=skip "
        "destination_feed=multi-a,multi-b upload=0 accepted=0 content_conflicts=0",
        "Feed reconciled: feed=content workspace=Lab action=reuse "
        "destination_feed=content-dest upload=0 accepted=0 content_conflicts=1",
        "Feed reconciliation finished: create=0 reuse=1 accept_existing=0 skip=2 "
        "packages_to_upload=0 accepted_packages=0 content_conflicts=1",
    ]


@pytest.mark.parametrize(
    ("visible_count", "warning"),
    [(999, False), (1000, True)],
)
def test_reconcile_feeds_checks_the_feed_limit_only_when_creating(
    visible_count: int, warning: bool, caplog: pytest.LogCaptureFixture
) -> None:
    """The global count is read once for creates and warns only above the limit."""
    feed = _planned_feed("missing", "Missing").model_copy(update={"destination_workspace": None})
    destination = FakeDestination(
        feeds={"": [_destination_feed(f"existing-{i}") for i in range(visible_count)]}
    )

    with caplog.at_level(logging.WARNING, logger="slcli.migration.feeds.reconciliation"):
        result = reconcile_feeds(destination, FeedDiscovery(feeds=(feed,)), {})

    assert destination.feed_calls == [None]
    assert result.destination_feed_count == visible_count
    assert ("may be exceeded" in caplog.text) is warning


def test_reconcile_feeds_does_not_count_when_no_feed_is_created() -> None:
    """The global feed list is not requested when every included feed is reused."""
    feed = _planned_feed()
    destination = FakeDestination(
        feeds={"destination-id": [_destination_feed()]},
        packages={"destination-feed": []},
    )

    result = reconcile_feeds(
        destination,
        FeedDiscovery(feeds=(feed,)),
        {"Dest": "destination-id"},
    )

    assert destination.feed_calls == ["destination-id"]
    assert result.destination_feed_count is None


def test_reconcile_feeds_skips_limit_count_when_global_read_is_forbidden(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A global feed-list 403 skips only the advisory limit count."""
    feed = _planned_feed("missing", "Missing").model_copy(update={"destination_workspace": None})
    destination = FakeDestination(errors={"feeds:None": _http_error(403)})

    with caplog.at_level(logging.WARNING, logger="slcli.migration.feeds.reconciliation"):
        result = reconcile_feeds(destination, FeedDiscovery(feeds=(feed,)), {})

    assert destination.feed_calls == [None]
    assert result.destination_feed_count is None
    assert result.feeds[0].reconciliation is not None
    assert result.feeds[0].reconciliation.action == "create"
    assert "Destination feed limit not checked: status=403" in caplog.text


def test_reconcile_feeds_propagates_non_authorization_http_errors() -> None:
    """Unexpected destination failures fail reconciliation rather than returning partial data."""
    feed = _planned_feed()
    destination = FakeDestination(errors={"feeds:destination-id": _http_error(500)})

    with pytest.raises(requests.HTTPError):
        reconcile_feeds(
            destination,
            FeedDiscovery(feeds=(feed,)),
            {"Dest": "destination-id"},
        )


def test_feed_reconciliation_round_trips_with_computed_counts() -> None:
    """Persisted decisions include package counts and remain JSON-loadable."""
    discovery = FeedDiscovery(
        feeds=(
            _planned_feed(
                packages=(
                    DiscoveredPackage(id="upload", file_name="upload.nipkg"),
                    DiscoveredPackage(id="accepted", file_name="accepted.nipkg"),
                    DiscoveredPackage(id="conflict", file_name="conflict.nipkg"),
                )
            ).model_copy(
                update={
                    "reconciliation": FeedReconciliation(
                        action="reuse",
                        packages=(
                            PackageReconciliation(package_id="upload", action="upload"),
                            PackageReconciliation(package_id="accepted", action="accept_existing"),
                            PackageReconciliation(
                                package_id="conflict",
                                action="content_conflict",
                                conflict=PackageConflict.MD5_MISMATCH,
                            ),
                        ),
                    )
                }
            ),
        ),
        destination_feed_count=1001,
    )

    loaded = FeedDiscovery.model_validate_json(discovery.model_dump_json())

    assert loaded == discovery
    assert loaded.feeds[0].reconciliation is not None
    assert loaded.feeds[0].reconciliation.upload_count == 1
    assert loaded.feeds[0].reconciliation.accepted_count == 1
    assert loaded.feeds[0].reconciliation.content_conflict_count == 1


def test_reconciliation_task_uses_destination_profile_and_finds_workspaces_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The persisted task resolves one profile and passes destination IDs to reconciliation."""
    connection = object()
    destination = object()
    profiles: List[str] = []
    workspace_calls: List[set[str]] = []
    reconcile_calls: List[tuple[object, FeedDiscovery, Dict[str, str]]] = []

    class WorkspaceClientStub:
        def __init__(self, actual_connection: object) -> None:
            assert actual_connection is connection

        def find_workspaces(self, names: set[str]) -> List[Workspace]:
            workspace_calls.append(names)
            return [Workspace(id="destination-id", name="Dest")]

    def reconcile(
        actual_destination: object,
        feeds: FeedDiscovery,
        workspace_ids: Dict[str, str],
    ) -> FeedDiscovery:
        reconcile_calls.append((actual_destination, feeds, workspace_ids))
        return feeds

    def resolve_connection(profile: str) -> object:
        profiles.append(profile)
        return connection

    monkeypatch.setattr(
        reconciliation_task_module,
        "resolve_migration_connection",
        resolve_connection,
    )
    monkeypatch.setattr(reconciliation_task_module, "WorkspaceClient", WorkspaceClientStub)
    monkeypatch.setattr(
        reconciliation_task_module,
        "DestinationFeedClient",
        lambda actual_connection: (
            destination if actual_connection is connection else pytest.fail("unexpected connection")
        ),
    )
    monkeypatch.setattr(reconciliation_task_module, "reconcile_feeds", reconcile)
    feeds = FeedDiscovery(
        feeds=(
            _planned_feed("one", "One"),
            _planned_feed("excluded", "Excluded").model_copy(update={"decision": "exclude"}),
        )
    )

    result = reconcile_feeds_task.fn("migration-id", "destination-profile", feeds)

    assert result is feeds
    assert profiles == ["destination-profile"]
    assert workspace_calls == [{"Dest"}]
    assert reconcile_calls == [(destination, feeds, {"Dest": "destination-id"})]


def _fail_workspace_lookup(monkeypatch: pytest.MonkeyPatch, status: int) -> List[str]:
    class WorkspaceClientStub:
        def __init__(self, _connection: object) -> None:
            pass

        def find_workspaces(self, _names: set[str]) -> List[Workspace]:
            raise _http_error(status)

    feed_clients: List[str] = []
    monkeypatch.setattr(
        reconciliation_task_module, "resolve_migration_connection", lambda _profile: object()
    )
    monkeypatch.setattr(reconciliation_task_module, "WorkspaceClient", WorkspaceClientStub)
    monkeypatch.setattr(
        reconciliation_task_module,
        "DestinationFeedClient",
        lambda _connection: feed_clients.append("created"),
    )
    return feed_clients


def test_reconciliation_task_leaves_feeds_unchecked_when_workspace_lookup_is_denied(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A denied destination workspace lookup leaves included feeds unchecked."""
    feed_clients = _fail_workspace_lookup(monkeypatch, 403)
    excluded = _planned_feed("excluded", "Excluded").model_copy(update={"decision": "exclude"})
    feeds = FeedDiscovery(feeds=(_planned_feed("one", "One"), excluded))

    with caplog.at_level(logging.WARNING, logger="slcli.migration.feeds.reconciliation"):
        result = reconcile_feeds_task.fn("migration-id", "destination-profile", feeds)

    assert result == feeds.model_copy(
        update={
            "feeds": (
                feeds.feeds[0].model_copy(update={"reconciliation_error_status": 403}),
                excluded,
            )
        }
    )
    assert feed_clients == []
    assert "destination workspaces not readable: status=403" in caplog.text


def test_reconciliation_task_propagates_other_workspace_lookup_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Workspace lookup failures other than 401/403 fail the plan."""
    _fail_workspace_lookup(monkeypatch, 500)

    with pytest.raises(requests.HTTPError):
        reconcile_feeds_task.fn(
            "migration-id", "destination-profile", FeedDiscovery(feeds=(_planned_feed(),))
        )
