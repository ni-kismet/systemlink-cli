"""Tests for source-only SLS feed discovery."""

import logging
from typing import Dict, List, Optional

import pytest

from slcli.migration.feeds.client import SourceFeed, SourcePackage
from slcli.migration.feeds.discovery import discover_feeds
from slcli.migration.feeds.models import DiscoveredPackage, FeedExclusionReason

SELECTED = {"lab-id": "Lab", "ops-id": "Ops"}
SAME_NAMES = {"Lab": "Lab", "Ops": "Ops"}


class FakeFeeds:
    """Serve configured feeds and packages and record package queries."""

    def __init__(
        self,
        feeds: List[SourceFeed],
        packages: Optional[Dict[str, List[SourcePackage]]] = None,
        fail: Optional[str] = None,
    ) -> None:
        """Store feeds, packages by feed ID, and a feed whose packages fail."""
        self._feeds = feeds
        self._packages = packages or {}
        self._fail = fail
        self.package_calls: List[str] = []

    def list_feeds(self) -> List[SourceFeed]:
        """Return the configured feeds."""
        return self._feeds

    def list_packages(self, feed_id: str) -> List[SourcePackage]:
        """Record and return the packages of one feed."""
        self.package_calls.append(feed_id)
        if feed_id == self._fail:
            raise RuntimeError("source unavailable")
        return self._packages.get(feed_id, [])


def _feed(feed_id: str, workspace: Optional[str], name: Optional[str] = None) -> SourceFeed:
    return SourceFeed.model_validate(
        {
            "id": feed_id,
            "name": name or feed_id,
            "platform": "windows",
            "workspace": workspace,
        }
    )


def _package(package_id: str, file_name: str, size: Optional[int] = 1) -> SourcePackage:
    return SourcePackage.model_validate(
        {
            "id": package_id,
            "fileUri": f"/nirepo/v1/files/packages/{file_name}",
            "metadata": {"fileName": file_name, "size": size, "attributes": {"MD5sum": "AB"}},
        }
    )


def test_out_of_scope_feeds_are_only_counted() -> None:
    """Feeds in unselected, unknown, or no workspace get no record and no package call."""
    client = FakeFeeds(
        [_feed("a", "lab-id"), _feed("b", "other-id"), _feed("c", None), _feed("d", "gone")]
    )

    discovery = discover_feeds(client, SELECTED, SAME_NAMES)

    assert [feed.id for feed in discovery.feeds] == ["a"]
    assert discovery.out_of_scope_count == 3
    assert client.package_calls == ["a"]


def test_records_source_values_unchanged_and_packages() -> None:
    """Discovery keeps source values and package metadata for planning."""
    source = SourceFeed.model_validate(
        {
            "id": "a",
            "name": ".NET packages",
            "description": None,
            "platform": "NI-Linux-RT",
            "workspace": "lab-id",
            "packageSources": ["http://upstream"],
            "ready": False,
        }
    )
    client = FakeFeeds([source], {"a": [_package("p2", "b.ipk", None), _package("p1", "a.ipk")]})

    [feed] = discover_feeds(client, SELECTED, SAME_NAMES).feeds

    assert (feed.name, feed.description, feed.platform) == (".NET packages", None, "NI-Linux-RT")
    assert (feed.source_workspace, feed.destination_workspace) == ("Lab", "Lab")
    assert (feed.ready, feed.package_sources) == (False, ("http://upstream",))
    assert feed.decision == "include"
    assert feed.destination_name is None
    assert feed.packages == (
        DiscoveredPackage(
            id="p1",
            file_name="a.ipk",
            download_path="/nirepo/v1/files/packages/a.ipk",
            size_bytes=1,
            md5="ab",
        ),
        DiscoveredPackage(
            id="p2",
            file_name="b.ipk",
            download_path="/nirepo/v1/files/packages/b.ipk",
            md5="ab",
        ),
    )


def test_workspace_mappings_set_destination_workspace() -> None:
    """Mapped workspaces use the destination name."""
    client = FakeFeeds([_feed("a", "lab-id")])

    [feed] = discover_feeds(client, SELECTED, {"Lab": "Destination", "Ops": "Ops"}).feeds

    assert feed.destination_workspace == "Destination"


def test_unmapped_workspace_is_excluded_without_package_call(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A selected workspace missing from given mappings excludes its feeds."""
    client = FakeFeeds([_feed("a", "lab-id"), _feed("b", "ops-id")], {"a": [_package("p", "p")]})

    with caplog.at_level(logging.INFO, logger="slcli.migration.feeds.discovery"):
        discovery = discover_feeds(client, SELECTED, {"Lab": "Lab"})

    unmapped = discovery.feeds[1]
    assert unmapped.id == "b"
    assert unmapped.decision == "exclude"
    assert unmapped.exclusion_reasons == (FeedExclusionReason.NO_WORKSPACE_MAPPING,)
    assert unmapped.destination_workspace is None
    assert unmapped.packages == ()
    assert client.package_calls == ["a"]
    assert "Feed excluded: feed=b workspace=Ops reason=no_workspace_mapping" in caplog.text


def test_package_error_is_logged_and_propagates(caplog: pytest.LogCaptureFixture) -> None:
    """A package-listing failure names the feed and fails discovery."""
    client = FakeFeeds([_feed("a", "lab-id")], fail="a")

    with caplog.at_level(logging.INFO, logger="slcli.migration.feeds.discovery"):
        with pytest.raises(RuntimeError, match="source unavailable"):
            discover_feeds(client, SELECTED, SAME_NAMES)

    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert errors == ["Feed package listing failed: feed=a workspace=Lab error=RuntimeError"]


def test_logs_batch_outcomes(caplog: pytest.LogCaptureFixture) -> None:
    """Listing, per-feed package batches, and the final counts are logged at INFO."""
    client = FakeFeeds(
        [_feed("a", "lab-id"), _feed("x", None)],
        {"a": [_package("p1", "a.nipkg", 5), _package("p2", "b.nipkg", None)]},
    )

    with caplog.at_level(logging.INFO, logger="slcli.migration.feeds.discovery"):
        discover_feeds(client, SELECTED, SAME_NAMES)

    assert [r.getMessage() for r in caplog.records] == [
        "Feeds listed: returned=2 in_selected_workspaces=1 out_of_scope=1",
        "Feed packages listed: feed=a workspace=Lab packages=2 bytes=5 unknown_size=1 "
        "missing_md5=0",
        "Feed discovery finished: included=1 excluded=0 out_of_scope=1 packages=2 bytes=5",
    ]


def test_output_is_sorted_deterministically() -> None:
    """Feeds sort by workspace, name, and ID; packages by file name and ID."""
    feeds = [
        _feed("3", "ops-id", "A"),
        _feed("2", "lab-id", "B"),
        _feed("1", "lab-id", "B"),
        _feed("4", "lab-id", "A"),
    ]
    packages = {"4": [_package("z", "b.nipkg"), _package("y", "a.nipkg"), _package("x", "a.nipkg")]}

    discovery = discover_feeds(FakeFeeds(feeds, packages), SELECTED, SAME_NAMES)
    reversed_discovery = discover_feeds(FakeFeeds(feeds[::-1], packages), SELECTED, SAME_NAMES)

    assert [feed.id for feed in discovery.feeds] == ["4", "1", "2", "3"]
    assert [p.id for p in discovery.feeds[0].packages] == ["x", "y", "z"]
    assert reversed_discovery == discovery
