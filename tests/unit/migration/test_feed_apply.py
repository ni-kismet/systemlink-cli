"""Tests for applying one planned feed to the destination."""

import hashlib
from contextlib import AbstractContextManager, contextmanager
from typing import Callable, Dict, Iterator, List, Optional, Sequence

import pytest
import requests

from slcli.migration.feeds.apply import apply_feed, outcome_from_plan
from slcli.migration.feeds.client import SOURCE_MISSING, SourcePackageError
from slcli.migration.feeds.destination_client import (
    DestinationFeed,
    DestinationPackage,
    FeedApiError,
)
from slcli.migration.feeds.models import DiscoveredFeed, DiscoveredPackage
from slcli.migration.feeds.reconciliation import reconcile_feed
from slcli.migration.streaming import FileContent

WORKSPACE = "destination-workspace"


def _package(name: str, content: bytes = b"data") -> DiscoveredPackage:
    return DiscoveredPackage(
        id=f"id-{name}",
        file_name=name,
        size_bytes=len(content),
        md5=hashlib.md5(content).hexdigest(),
    )


class FakeSource:
    """Serve package bytes by file name, or raise a configured error."""

    def __init__(self, errors: Optional[Dict[str, SourcePackageError]] = None) -> None:
        """Initialize the fake."""
        self.errors = errors or {}
        self.downloads: List[str] = []

    @contextmanager
    def _download(self, package: DiscoveredPackage) -> Iterator[FileContent]:
        self.downloads.append(package.file_name)
        if package.file_name in self.errors:
            raise self.errors[package.file_name]
        yield FileContent(chunks=[b"data"], length=4)

    def download_package(self, package: DiscoveredPackage) -> AbstractContextManager[FileContent]:
        return self._download(package)


class FakeDestination:
    """In-memory destination feeds with scripted upload failures."""

    def __init__(self) -> None:
        """Initialize the fake."""
        self.feeds: List[DestinationFeed] = []
        self.packages: Dict[str, List[DestinationPackage]] = {}
        self.upload_errors: List[FeedApiError] = []
        self.store_before_error = False
        self.uploads: List[str] = []
        self.created: List[str] = []
        self.list_error: Optional[requests.RequestException] = None

    def list_feeds(self, workspace_id: Optional[str]) -> Sequence[DestinationFeed]:
        if self.list_error is not None:
            raise self.list_error
        return [feed for feed in self.feeds if feed.workspace == workspace_id]

    def list_packages(self, feed_id: str) -> Sequence[DestinationPackage]:
        if feed_id not in self.packages:
            response = requests.Response()
            response.status_code = 404
            raise requests.HTTPError(response=response)
        return list(self.packages[feed_id])

    def add_feed(self, name: str) -> DestinationFeed:
        feed = DestinationFeed(
            id=f"destination-{len(self.feeds)}",
            name=name,
            platform="WINDOWS",
            workspace=WORKSPACE,
        )
        self.feeds.append(feed)
        self.packages[feed.id] = []
        return feed

    def create_feed(
        self, name: str, description: Optional[str], platform: str, workspace_id: str
    ) -> DestinationFeed:
        self.created.append(name)
        return self.add_feed(name)

    def store(self, feed_id: str, file_name: str) -> DestinationPackage:
        package = DestinationPackage(
            id=f"package-{file_name}",
            file_name=file_name,
            size=4,
            md5=hashlib.md5(b"data").hexdigest(),
        )
        self.packages[feed_id].append(package)
        return package

    def upload_package(
        self,
        feed_id: str,
        file_name: str,
        open_content: Callable[[], AbstractContextManager[FileContent]],
    ) -> DestinationPackage:
        self.uploads.append(file_name)
        with open_content() as content:
            b"".join(content.chunks)
        if self.upload_errors:
            if self.store_before_error:
                self.store(feed_id, file_name)
            raise self.upload_errors.pop(0)
        return self.store(feed_id, file_name)


def _planned(destination: FakeDestination, *packages: DiscoveredPackage) -> DiscoveredFeed:
    feed = DiscoveredFeed(
        id="source-feed",
        name="Feed",
        platform="windows",
        source_workspace="Lab",
        destination_workspace="Dest",
        destination_name="Feed",
        destination_platform="WINDOWS",
        packages=packages,
        decision="include",
    )
    plan = reconcile_feed(
        feed, WORKSPACE, destination.list_feeds(WORKSPACE), destination.list_packages
    )
    return feed.model_copy(update={"reconciliation": plan})


def test_create_feed_uploads_every_package() -> None:
    """A planned create makes the feed and uploads its packages in order."""
    destination = FakeDestination()
    feed = _planned(destination, _package("a.nipkg"), _package("b.nipkg"))

    outcome = apply_feed(FakeSource(), destination, feed, WORKSPACE, 0)

    assert (outcome.status, outcome.created, outcome.final) == ("migrated", True, True)
    assert destination.created == ["Feed"]
    assert destination.uploads == ["a.nipkg", "b.nipkg"]
    assert [p.status for p in outcome.packages] == ["migrated", "migrated"]
    assert outcome.bytes_transferred == 8


def test_rerun_finds_the_created_feed_and_skips_uploaded_packages() -> None:
    """Batch-wise reconciliation finds what a previous attempt already wrote."""
    destination = FakeDestination()
    feed = _planned(destination, _package("a.nipkg"), _package("b.nipkg"))
    written = destination.add_feed("Feed")
    destination.store(written.id, "a.nipkg")

    outcome = apply_feed(FakeSource(), destination, feed, WORKSPACE, 1)

    assert destination.created == []
    assert destination.uploads == ["b.nipkg"]
    assert outcome.status == "migrated"
    assert outcome.destination_feed_id == written.id


def test_duplicate_upload_is_accepted_as_existing() -> None:
    """A 409 duplicate on the first attempt means another writer already uploaded it."""
    destination = FakeDestination()
    destination.add_feed("Feed")
    feed = _planned(destination, _package("a.nipkg"))
    destination.upload_errors = [FeedApiError(409, "DuplicatePackageError", "request-id")]
    destination.store_before_error = True

    outcome = apply_feed(FakeSource(), destination, feed, WORKSPACE, 0)

    assert [p.status for p in outcome.packages] == ["accepted_existing"]


def test_ambiguous_upload_reconciles_before_retrying() -> None:
    """A package written before a lost response is found, not uploaded twice."""
    destination = FakeDestination()
    destination.add_feed("Feed")
    feed = _planned(destination, _package("a.nipkg"))
    destination.upload_errors = [FeedApiError(None, "Timeout", "request-id")]
    destination.store_before_error = True

    outcome = apply_feed(FakeSource(), destination, feed, WORKSPACE, 0)

    assert destination.uploads == ["a.nipkg"]
    assert [p.status for p in outcome.packages] == ["migrated"]


def test_repeated_ambiguous_upload_is_retryable() -> None:
    """Exhausting upload attempts leaves the feed for recovery."""
    destination = FakeDestination()
    destination.add_feed("Feed")
    feed = _planned(destination, _package("a.nipkg"))
    destination.upload_errors = [FeedApiError(503, "ServiceUnavailable", "r")] * 2

    outcome = apply_feed(FakeSource(), destination, feed, WORKSPACE, 0)

    assert len(destination.uploads) == 2
    assert [p.status for p in outcome.packages] == ["retryable"]
    assert outcome.retryable and not outcome.final


@pytest.mark.parametrize("status", [429, 503])
def test_throttled_upload_retries_with_a_fresh_download(status: int) -> None:
    """Apply reconciles back-pressure responses and opens a new source stream."""
    destination = FakeDestination()
    feed = _planned(destination, _package("a.nipkg"))
    source = FakeSource()
    destination.upload_errors = [FeedApiError(status, "BackPressure", "r")]

    outcome = apply_feed(source, destination, feed, WORKSPACE, 0)

    assert outcome.status == "migrated"
    assert outcome.bytes_transferred == 4
    assert source.downloads == ["a.nipkg", "a.nipkg"]


def test_recovery_preserves_upload_of_a_planned_existing_package() -> None:
    """A package uploaded after planning retains its attribution across recoveries."""
    destination = FakeDestination()
    existing = destination.add_feed("Feed")
    destination.store(existing.id, "a.nipkg")
    destination.store(existing.id, "existing.nipkg")
    feed = _planned(
        destination, _package("a.nipkg"), _package("existing.nipkg"), _package("b.nipkg")
    )
    destination.packages[existing.id] = [
        p for p in destination.packages[existing.id] if p.file_name != "a.nipkg"
    ]
    source = FakeSource({"b.nipkg": SourcePackageError("Timeout", False, "r")})

    first = apply_feed(source, destination, feed, WORKSPACE, 0)
    second = apply_feed(source, destination, feed, WORKSPACE, 1, first)
    source.errors.clear()
    third = apply_feed(source, destination, feed, WORKSPACE, 2, second)

    assert (first.status, second.status, third.status) == ("retryable", "retryable", "migrated")
    for outcome in (first, second, third):
        packages = {p.file_name: p for p in outcome.packages}
        assert (packages["a.nipkg"].status, packages["a.nipkg"].bytes_transferred) == (
            "migrated",
            4,
        )
        assert (
            packages["existing.nipkg"].status,
            packages["existing.nipkg"].bytes_transferred,
        ) == (
            "accepted_existing",
            0,
        )
    assert third.bytes_transferred == 8
    assert destination.uploads.count("a.nipkg") == 1


def test_recovery_keeps_an_upload_made_with_a_stale_source_md5() -> None:
    """A package uploaded despite stale source MD5 metadata is not a conflict on recovery."""
    destination = FakeDestination()
    feed = _planned(destination, _package("a.nipkg", b"stale"), _package("b.nipkg"))
    source = FakeSource({"b.nipkg": SourcePackageError("Timeout", False, "r")})

    first = apply_feed(source, destination, feed, WORKSPACE, 0)
    source.errors.clear()
    second = apply_feed(source, destination, feed, WORKSPACE, 1, first)

    assert (first.status, second.status) == ("retryable", "migrated")
    assert [(p.file_name, p.status) for p in second.packages] == [
        ("a.nipkg", "migrated"),
        ("b.nipkg", "migrated"),
    ]
    assert second.bytes_transferred == 8


def test_failed_recovery_read_keeps_earlier_package_outcomes() -> None:
    """A recovery that cannot read the destination keeps what earlier generations recorded."""
    destination = FakeDestination()
    feed = _planned(destination, _package("a.nipkg"), _package("b.nipkg"))
    source = FakeSource({"b.nipkg": SourcePackageError("Timeout", False, "r")})
    first = apply_feed(source, destination, feed, WORKSPACE, 0)
    destination.list_error = requests.ConnectionError()

    second = apply_feed(source, destination, feed, WORKSPACE, 1, first)
    destination.list_error = None
    source.errors.clear()
    third = apply_feed(source, destination, feed, WORKSPACE, 2, second)

    assert second.status == "retryable"
    assert second.packages == first.packages
    assert (third.status, third.bytes_transferred) == ("migrated", 8)


def test_missing_source_package_fails_without_stopping_the_feed() -> None:
    """A terminal source error fails one package; later packages still upload."""
    destination = FakeDestination()
    feed = _planned(destination, _package("a.nipkg"), _package("b.nipkg"))
    source = FakeSource({"a.nipkg": SourcePackageError(SOURCE_MISSING, True, "request-id")})

    outcome = apply_feed(source, destination, feed, WORKSPACE, 0)

    assert [(p.status, p.error_type) for p in outcome.packages] == [
        ("failed", SOURCE_MISSING),
        ("migrated", None),
    ]
    assert outcome.failure_count == 1


def test_reused_feed_deleted_before_apply_fails_terminally() -> None:
    """A planned reuse feed that is gone cannot be recovered by retrying."""
    destination = FakeDestination()
    existing = destination.add_feed("Feed")
    feed = _planned(destination, _package("a.nipkg"))
    del destination.packages[existing.id]

    outcome = apply_feed(FakeSource(), destination, feed, WORKSPACE, 0)

    assert outcome.error_type == "DestinationFeedMissing"
    assert outcome.final is False and outcome.retryable is False
    assert destination.uploads == []


def test_outcome_from_plan_rejects_batch_actions() -> None:
    """Only accept_existing and skip feeds have outcomes without a batch."""
    feed = _planned(FakeDestination(), _package("a.nipkg"))

    with pytest.raises(ValueError):
        outcome_from_plan(feed)
