"""Apply one planned feed: batch-wise reconciliation, feed creation, and package uploads."""

import logging
import time
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from typing import Callable, Dict, Iterator, List, Optional, Protocol, Sequence, Tuple

import requests

from slcli.migration.feeds.client import SourcePackageError
from slcli.migration.feeds.destination_client import (
    DestinationFeed,
    DestinationPackage,
    FeedApiError,
)
from slcli.migration.feeds.models import (
    DiscoveredFeed,
    DiscoveredPackage,
    FeedConflict,
    FeedOutcome,
    FeedReconciliation,
    FeedStatus,
    PackageAction,
    PackageOutcome,
    PackageReconciliation,
)
from slcli.migration.feeds.reconciliation import (
    reconcile_feed,
    reconcile_package,
    reconcile_packages,
)
from slcli.migration.interrupt import raise_if_interrupted
from slcli.migration.streaming import FileContent

_logger = logging.getLogger(__name__)
UPLOAD_ATTEMPTS = 2
DESTINATION_FEED_MISSING = "DestinationFeedMissing"
_DUPLICATE_FEED = "DuplicateFeedNameError"
_DUPLICATE_PACKAGE = frozenset({"DuplicatePackageError", "PackageAlreadyExistsError"})


class PackageSource(Protocol):
    """Source package downloads needed by feed apply."""

    def download_package(self, package: DiscoveredPackage) -> AbstractContextManager[FileContent]:
        """Stream one source package."""
        ...


class FeedDestination(Protocol):
    """Destination feed reads and writes needed by feed apply."""

    def list_feeds(self, workspace_id: Optional[str]) -> Sequence[DestinationFeed]:
        """Return the feeds in one workspace."""
        ...

    def list_packages(self, feed_id: str) -> Sequence[DestinationPackage]:
        """Return the packages in one feed."""
        ...

    def create_feed(
        self, name: str, description: Optional[str], platform: str, workspace_id: str
    ) -> DestinationFeed:
        """Create a feed."""
        ...

    def upload_package(
        self,
        feed_id: str,
        file_name: str,
        open_content: Callable[[], AbstractContextManager[FileContent]],
    ) -> DestinationPackage:
        """Upload one package without overwriting."""
        ...


class _FeedStopped(Exception):
    """The feed step cannot continue; the outcome records why."""

    def __init__(
        self,
        status: FeedStatus,
        error_type: Optional[str] = None,
        request_id: Optional[str] = None,
        conflicts: Tuple[FeedConflict, ...] = (),
        matching_feed_ids: Tuple[str, ...] = (),
    ) -> None:
        super().__init__(status)
        self.status = status
        self.error_type = error_type
        self.request_id = request_id
        self.conflicts = conflicts
        self.matching_feed_ids = matching_feed_ids


@dataclass
class _Batch:
    """Mutable state of one feed step."""

    feed: DiscoveredFeed
    plan: FeedReconciliation
    destination_workspace_id: str
    generation: int
    previous_packages: Dict[str, PackageOutcome]
    created: bool
    destination_feed_id: Optional[str] = None


def apply_feed(
    source: PackageSource,
    destination: FeedDestination,
    feed: DiscoveredFeed,
    destination_workspace_id: str,
    generation: int,
    previous: Optional[FeedOutcome] = None,
) -> FeedOutcome:
    """Apply one planned ``create`` or ``reuse`` feed and return its outcome.

    Batch-wise reconciliation first finds what an earlier attempt of this feed
    wrote. The feed is created if it is still missing, then missing packages are
    uploaded one at a time, in planned order. Failures are recorded in the
    outcome rather than raised.

    Args:
        source: Source package downloads.
        destination: Destination feed reads and writes.
        feed: An included feed whose planned action is ``create`` or ``reuse``.
        destination_workspace_id: The mapped destination workspace ID.
        generation: 0 for the original batch, n for the n-th recovery.
        previous: The outcome of the previous generation, if any.

    Raises:
        ValueError: If the feed's planned action is not ``create`` or ``reuse``.
        MigrationInterruptedError: If the migration is interrupted between packages.
    """
    plan = feed.reconciliation
    if plan is None or plan.action not in ("create", "reuse"):
        raise ValueError(f"Feed {feed.id} has no create or reuse plan")
    started = time.monotonic()
    batch = _Batch(
        feed=feed,
        plan=plan,
        destination_workspace_id=destination_workspace_id,
        generation=generation,
        previous_packages=(
            {package.package_id: package for package in previous.packages}
            if previous is not None
            else {}
        ),
        created=previous.created if previous is not None else False,
        destination_feed_id=plan.destination_feed_id,
    )
    planned_uploads = len(feed.packages) if plan.action == "create" else plan.upload_count
    _logger.info(
        "Feed apply started: feed=%s workspace=%s planned_action=%s generation=%d "
        "packages_to_upload=%d",
        feed.id,
        feed.source_workspace,
        plan.action,
        generation,
        planned_uploads,
    )
    packages: List[PackageOutcome] = []
    reconciled = False
    try:
        results = _reconcile_batch(destination, batch)
        reconciled = True
        to_upload: List[DiscoveredPackage] = []
        for package, result in zip(feed.packages, results):
            if result.action == "upload":
                to_upload.append(package)
            else:
                packages.append(_found_package(batch, package, result))
        _logger.info(
            "Batch reconciled: feed=%s planned_action=%s destination_feed=%s found_feed=%s "
            "found_packages=%d to_upload=%d conflicts=%d generation=%d",
            feed.id,
            plan.action,
            batch.destination_feed_id,
            batch.created if plan.action == "create" else None,
            sum(package.status == "migrated" for package in packages),
            len(to_upload),
            sum(package.status == "conflict" for package in packages),
            generation,
        )
        assert batch.destination_feed_id is not None
        for package in to_upload:
            raise_if_interrupted()
            packages.append(_upload(source, destination, batch, batch.destination_feed_id, package))
    except _FeedStopped as stop:
        if not reconciled:
            # No new package evidence; keep the earlier generation's results.
            packages = list(batch.previous_packages.values())
        return _finish(batch, started, packages, stop)
    return _finish(batch, started, packages)


def outcome_from_plan(
    feed: DiscoveredFeed, destination_workspace_id: Optional[str] = None
) -> FeedOutcome:
    """Return the outcome of a planned ``accept_existing`` or ``skip`` feed without a batch.

    Raises:
        ValueError: If the feed's planned action is not ``accept_existing`` or ``skip``.
    """
    plan = feed.reconciliation
    if plan is None or plan.action not in ("accept_existing", "skip"):
        raise ValueError(f"Feed {feed.id} has no accept_existing or skip plan")
    _logger.debug("Feed not scheduled: feed=%s planned_action=%s", feed.id, plan.action)
    workspace_id = destination_workspace_id or plan.destination_workspace_id
    if plan.action == "skip":
        return FeedOutcome(
            feed_id=feed.id,
            source_workspace=feed.source_workspace,
            planned_action=plan.action,
            destination_workspace_id=workspace_id,
            status="conflict",
            conflicts=plan.conflicts,
            matching_feed_ids=plan.matching_feed_ids,
        )
    destination_ids = {
        package.package_id: package.destination_package_id for package in plan.packages
    }
    return FeedOutcome(
        feed_id=feed.id,
        source_workspace=feed.source_workspace,
        planned_action=plan.action,
        destination_workspace_id=workspace_id,
        destination_feed_id=plan.destination_feed_id,
        status="accepted_existing",
        packages=tuple(
            PackageOutcome(
                package_id=package.id,
                file_name=package.file_name,
                status="accepted_existing",
                destination_package_id=destination_ids.get(package.id),
            )
            for package in feed.packages
        ),
    )


def feed_status(
    packages: Sequence[PackageOutcome],
    created: bool,
    stopped: Optional[FeedStatus] = None,
) -> FeedStatus:
    """Return a feed's status from its packages and any feed-level stop.

    The first matching rule wins: conflict, failed, retryable, incomplete,
    accepted_existing, migrated.
    """
    if stopped in ("conflict", "failed"):
        return stopped
    if stopped == "retryable" or any(package.status == "retryable" for package in packages):
        return "retryable"
    if any(package.status in ("conflict", "failed") for package in packages):
        return "incomplete"
    if not created and all(package.status == "accepted_existing" for package in packages):
        return "accepted_existing"
    return "migrated"


def _reconcile_batch(
    destination: FeedDestination, batch: _Batch
) -> Tuple[PackageReconciliation, ...]:
    """Find this batch's earlier writes, creating a planned feed that is still missing."""
    feed = batch.feed
    if batch.plan.action == "reuse":
        feed_id = batch.plan.destination_feed_id
        assert feed_id is not None
        with _destination_reads(batch):
            listed = destination.list_packages(feed_id)
        return reconcile_packages(feed, listed, feed_id)

    found = _reconcile_planned_create(destination, batch)
    if found.action != "create":
        return found.packages
    try:
        created = destination.create_feed(
            feed.destination_name or feed.name,
            feed.destination_description,
            feed.destination_platform or feed.platform,
            batch.destination_workspace_id,
        )
    except FeedApiError as exc:
        if not (exc.error_name == _DUPLICATE_FEED or _ambiguous(exc)):
            _logger.warning(
                "Feed create failed: feed=%s error=%s status=%s request_id=%s",
                feed.id,
                exc.error_name,
                exc.status,
                exc.request_id,
            )
            raise _FeedStopped("failed", exc.error_name, exc.request_id) from exc
        _logger.warning(
            "Ambiguous feed create, reconciling: feed=%s error=%s status=%s request_id=%s",
            feed.id,
            exc.error_name,
            exc.status,
            exc.request_id,
        )
        found = _reconcile_planned_create(destination, batch)
        if found.action == "create":
            raise _FeedStopped("retryable", exc.error_name, exc.request_id) from exc
        return found.packages
    batch.created = True
    batch.destination_feed_id = created.id
    _logger.info(
        "Feed created: feed=%s destination_feed=%s destination_workspace=%s",
        feed.id,
        created.id,
        batch.destination_workspace_id,
    )
    return tuple(PackageReconciliation(package_id=p.id, action="upload") for p in feed.packages)


def _reconcile_planned_create(destination: FeedDestination, batch: _Batch) -> FeedReconciliation:
    """Reconcile a planned ``create`` feed against its workspace's current feeds."""
    feed = batch.feed
    with _destination_reads(batch):
        workspace_feeds = destination.list_feeds(batch.destination_workspace_id)
        found = reconcile_feed(
            feed, batch.destination_workspace_id, workspace_feeds, destination.list_packages
        )
    if found.action == "skip":
        raise _FeedStopped(
            "conflict", conflicts=found.conflicts, matching_feed_ids=found.matching_feed_ids
        )
    if found.action != "create":
        batch.created = True
        batch.destination_feed_id = found.destination_feed_id
        _logger.info(
            "Found feed from an earlier attempt: feed=%s destination_feed=%s "
            "destination_workspace=%s",
            feed.id,
            found.destination_feed_id,
            batch.destination_workspace_id,
        )
    return found


@contextmanager
def _destination_reads(batch: _Batch) -> Iterator[None]:
    """Stop the feed step when a batch-wise reconciliation read fails."""
    try:
        yield
    except requests.RequestException as exc:
        error = _read_error(exc)
        if error.status in (404, 405):
            if batch.plan.action == "reuse":
                raise _FeedStopped("failed", DESTINATION_FEED_MISSING, error.request_id) from exc
            raise _FeedStopped("retryable", error.error_name, error.request_id) from exc
        status: FeedStatus = "retryable" if _ambiguous(error) else "failed"
        raise _FeedStopped(status, error.error_name, error.request_id) from exc


def _found_package(
    batch: _Batch, package: DiscoveredPackage, result: PackageReconciliation
) -> PackageOutcome:
    """Return the outcome of a planned package that batch-wise reconciliation found."""
    previous = batch.previous_packages.get(package.id)
    # An earlier generation's upload stays migrated even if the source MD5 was stale,
    # as long as the destination still holds that same package.
    if (
        previous is not None
        and previous.status in ("migrated", "accepted_existing")
        and (
            result.action != "content_conflict"
            or previous.destination_package_id == result.destination_package_id
        )
    ):
        return previous.model_copy(update={"destination_package_id": result.destination_package_id})
    if result.action == "content_conflict":
        return PackageOutcome(
            package_id=package.id,
            file_name=package.file_name,
            status="conflict",
            destination_package_id=result.destination_package_id,
            conflict=result.conflict,
        )
    planned = _planned_package_action(batch.plan, package.id)
    return PackageOutcome(
        package_id=package.id,
        file_name=package.file_name,
        status="accepted_existing" if planned == "accept_existing" else "migrated",
        destination_package_id=result.destination_package_id,
    )


def _planned_package_action(plan: FeedReconciliation, package_id: str) -> PackageAction:
    for package in plan.packages:
        if package.package_id == package_id:
            return package.action
    return "upload"


def _upload(
    source: PackageSource,
    destination: FeedDestination,
    batch: _Batch,
    feed_id: str,
    package: DiscoveredPackage,
) -> PackageOutcome:
    """Upload one package, reconciling a duplicate or ambiguous response before retrying."""
    feed = batch.feed
    for attempt in range(1, UPLOAD_ATTEMPTS + 1):
        lengths: List[Optional[int]] = []

        @contextmanager
        def open_content() -> Iterator[FileContent]:
            with source.download_package(package) as content:
                lengths.append(content.length)
                yield content

        started = time.monotonic()
        try:
            uploaded = destination.upload_package(feed_id, package.file_name, open_content)
        except SourcePackageError as exc:
            return _package_failure(
                feed,
                package,
                "failed" if exc.terminal else "retryable",
                exc.error_type,
                exc.request_id,
            )
        except FeedApiError as exc:
            if exc.status in (404, 405):
                status: FeedStatus = "failed" if batch.plan.action == "reuse" else "retryable"
                error_type = DESTINATION_FEED_MISSING if status == "failed" else exc.error_name
                raise _FeedStopped(status, error_type, exc.request_id) from exc
            duplicate = exc.status == 409 and exc.error_name in _DUPLICATE_PACKAGE
            if not (duplicate or _ambiguous(exc)):
                return _package_failure(feed, package, "failed", exc.error_name, exc.request_id)
            _logger.warning(
                "Ambiguous response, reconciling: feed=%s package=%s attempt=%d error=%s "
                "request_id=%s",
                feed.id,
                package.id,
                attempt,
                exc.error_name,
                exc.request_id,
            )
            try:
                with _destination_reads(batch):
                    listed = destination.list_packages(feed_id)
            except _FeedStopped as stop:
                if stop.error_type == DESTINATION_FEED_MISSING:
                    raise
                return _package_failure(
                    feed, package, "retryable", stop.error_type or "Failed", stop.request_id
                )
            existing = next((p for p in listed if p.file_name == package.file_name), None)
            result = reconcile_package(package, existing)
            if result.action == "upload":
                last = attempt == UPLOAD_ATTEMPTS
                _log_decision(feed, package, "retryable" if last else "retry")
                if last:
                    return _package_failure(
                        feed, package, "retryable", exc.error_name, exc.request_id
                    )
                continue
            if result.action == "content_conflict":
                _log_decision(feed, package, "conflict")
                return _package_conflict(feed, package, result, exc.request_id)
            _log_decision(feed, package, "migrated")
            # A duplicate on the first attempt was already there; anything else is ours.
            accepted = duplicate and attempt == 1
            return PackageOutcome(
                package_id=package.id,
                file_name=package.file_name,
                status="accepted_existing" if accepted else "migrated",
                destination_package_id=result.destination_package_id,
                bytes_transferred=0 if accepted else (lengths[-1] or 0) if lengths else 0,
                request_id=exc.request_id,
            )
        transferred = lengths[-1] if lengths and lengths[-1] is not None else 0
        _logger.debug(
            "Package uploaded: feed=%s package=%s file=%s destination_package=%s bytes=%d "
            "elapsed=%.2fs",
            feed.id,
            package.id,
            package.file_name,
            uploaded.id,
            transferred,
            time.monotonic() - started,
        )
        if package.md5 and uploaded.md5 and package.md5.lower() != uploaded.md5.lower():
            _logger.warning(
                "Package uploaded with stale source MD5: feed=%s package=%s file=%s "
                "source_md5=%s destination_md5=%s",
                feed.id,
                package.id,
                package.file_name,
                package.md5,
                uploaded.md5,
            )
        return PackageOutcome(
            package_id=package.id,
            file_name=package.file_name,
            status="migrated",
            destination_package_id=uploaded.id,
            bytes_transferred=transferred,
        )
    raise AssertionError("unreachable")


def _package_failure(
    feed: DiscoveredFeed,
    package: DiscoveredPackage,
    status: FeedStatus,
    error_type: str,
    request_id: Optional[str],
) -> PackageOutcome:
    _logger.warning(
        "Package %s: feed=%s package=%s file=%s error_type=%s request_id=%s",
        status,
        feed.id,
        package.id,
        package.file_name,
        error_type,
        request_id,
    )
    return PackageOutcome(
        package_id=package.id,
        file_name=package.file_name,
        status="failed" if status == "failed" else "retryable",
        error_type=error_type,
        request_id=request_id,
    )


def _package_conflict(
    feed: DiscoveredFeed,
    package: DiscoveredPackage,
    result: PackageReconciliation,
    request_id: Optional[str],
) -> PackageOutcome:
    _logger.warning(
        "Package conflict: feed=%s package=%s file=%s conflict=%s destination_package=%s "
        "request_id=%s",
        feed.id,
        package.id,
        package.file_name,
        result.conflict.value if result.conflict else None,
        result.destination_package_id,
        request_id,
    )
    return PackageOutcome(
        package_id=package.id,
        file_name=package.file_name,
        status="conflict",
        destination_package_id=result.destination_package_id,
        conflict=result.conflict,
        request_id=request_id,
    )


def _log_decision(feed: DiscoveredFeed, package: DiscoveredPackage, decision: str) -> None:
    _logger.info(
        "Reconcile-before-retry decision: feed=%s package=%s decision=%s",
        feed.id,
        package.id,
        decision,
    )


def _finish(
    batch: _Batch,
    started: float,
    packages: List[PackageOutcome],
    stop: Optional[_FeedStopped] = None,
) -> FeedOutcome:
    status = feed_status(packages, batch.created, stop.status if stop else None)
    outcome = FeedOutcome(
        feed_id=batch.feed.id,
        source_workspace=batch.feed.source_workspace,
        planned_action=batch.plan.action,
        destination_workspace_id=batch.destination_workspace_id,
        destination_feed_id=batch.destination_feed_id,
        created=batch.created,
        status=status,
        conflicts=stop.conflicts if stop else (),
        matching_feed_ids=stop.matching_feed_ids if stop else (),
        error_type=stop.error_type if stop else None,
        request_id=stop.request_id if stop else None,
        packages=tuple(packages),
        generation=batch.generation,
        elapsed_seconds=time.monotonic() - started,
    )
    level = logging.WARNING if stop is not None and stop.status != "retryable" else logging.INFO
    _logger.log(
        level,
        "Feed apply finished: feed=%s status=%s destination_feed=%s migrated=%d accepted=%d "
        "conflicts=%d failed=%d retryable=%d bytes=%d elapsed=%.2fs generation=%d error=%s",
        outcome.feed_id,
        outcome.status,
        outcome.destination_feed_id,
        sum(package.status == "migrated" for package in packages),
        sum(package.status == "accepted_existing" for package in packages),
        sum(package.status == "conflict" for package in packages),
        sum(package.status == "failed" for package in packages),
        sum(package.status == "retryable" for package in packages),
        outcome.bytes_transferred,
        outcome.elapsed_seconds,
        outcome.generation,
        outcome.error_type,
    )
    return outcome


def _ambiguous(error: FeedApiError) -> bool:
    """Return whether the server may have processed the request."""
    return error.status is None or error.status == 429 or error.status >= 500


def _read_error(exc: requests.RequestException) -> FeedApiError:
    response = exc.response if isinstance(exc, requests.HTTPError) else None
    request = exc.request
    request_id = "unknown"
    if request is not None and request.headers is not None:
        request_id = request.headers.get("X-Request-Id", "unknown")
    if response is None:
        return FeedApiError(None, type(exc).__name__, request_id)
    if response.request is not None:
        request_id = response.request.headers.get("X-Request-Id", request_id)
    return FeedApiError(response.status_code, response.reason or "HTTPError", request_id)
