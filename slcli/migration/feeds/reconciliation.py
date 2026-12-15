"""Read-only destination reconciliation for planned feeds and packages."""

import logging
from collections import defaultdict
from typing import Callable, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple

import requests

from slcli.migration.feeds.destination_client import DestinationFeed, DestinationPackage
from slcli.migration.feeds.models import (
    DiscoveredFeed,
    DiscoveredPackage,
    FeedAction,
    FeedConflict,
    FeedDiscovery,
    FeedReconciliation,
    PackageConflict,
    PackageReconciliation,
)

_logger = logging.getLogger(__name__)
FEED_LIMIT = 1000


class FeedQueries(Protocol):
    """Destination reads needed for feed reconciliation."""

    def list_feeds(self, workspace_id: Optional[str]) -> Sequence[DestinationFeed]:
        """Return feeds visible in one workspace, or all visible feeds when None."""
        ...

    def list_packages(self, feed_id: str) -> Sequence[DestinationPackage]:
        """Return packages listed by one destination feed."""
        ...


def reconcile_feed(
    feed: DiscoveredFeed,
    destination_workspace_id: Optional[str],
    workspace_feeds: Sequence[DestinationFeed],
    list_packages: Callable[[str], Sequence[DestinationPackage]],
) -> FeedReconciliation:
    """Compare one planned feed and its packages with destination candidates."""
    if destination_workspace_id is None:
        return FeedReconciliation(action="create")

    candidates = [
        candidate for candidate in workspace_feeds if candidate.name == feed.destination_name
    ]
    if not candidates:
        return FeedReconciliation(
            action="create", destination_workspace_id=destination_workspace_id
        )
    matching_ids = tuple(sorted(candidate.id for candidate in candidates))
    if len(candidates) > 1:
        _logger.warning(
            'Feed "%s/%s" skipped: multiple destination feeds match: feed=%s workspace=%s '
            "destination_feeds=%s",
            feed.destination_workspace,
            feed.destination_name,
            feed.id,
            feed.source_workspace,
            ",".join(matching_ids),
        )
        return FeedReconciliation(
            action="skip",
            destination_workspace_id=destination_workspace_id,
            matching_feed_ids=matching_ids,
        )

    candidate = candidates[0]
    conflicts: List[FeedConflict] = []
    if candidate.platform != feed.destination_platform:
        conflicts.append(FeedConflict.PLATFORM)
    if (candidate.description or "") != (feed.destination_description or ""):
        conflicts.append(FeedConflict.DESCRIPTION)
    if conflicts:
        _logger.warning(
            'Feed "%s/%s" skipped: destination feed %s has a different %s; feed=%s '
            "source_platform=%s destination_platform=%s "
            "source_description=%s destination_description=%s",
            feed.destination_workspace,
            feed.destination_name,
            candidate.id,
            ",".join(conflict.value for conflict in conflicts),
            feed.id,
            feed.destination_platform,
            candidate.platform,
            _truncate(feed.destination_description),
            _truncate(candidate.description),
        )
        return FeedReconciliation(
            action="skip",
            destination_workspace_id=destination_workspace_id,
            matching_feed_ids=matching_ids,
            conflicts=tuple(conflicts),
        )

    destination_packages = {package.file_name: package for package in list_packages(candidate.id)}
    package_results: List[PackageReconciliation] = []
    for package in feed.packages:
        destination_package = destination_packages.get(package.file_name)
        package_result = _reconcile_package(package, destination_package)
        package_results.append(package_result)
        if package_result.action == "content_conflict" and destination_package is not None:
            _logger.warning(
                "Feed package content conflict: feed=%s package=%s file_name=%s "
                "destination_feed=%s destination_package=%s reason=%s "
                "source_md5=%s source_size=%s destination_md5=%s destination_size=%s",
                feed.id,
                package.id,
                package.file_name,
                candidate.id,
                destination_package.id,
                package_result.conflict.value if package_result.conflict else None,
                package.md5,
                package.size_bytes,
                destination_package.md5,
                destination_package.size,
            )
    packages = tuple(package_results)
    action: FeedAction = (
        "accept_existing"
        if all(package.action == "accept_existing" for package in packages)
        else "reuse"
    )
    return FeedReconciliation(
        action=action,
        destination_workspace_id=destination_workspace_id,
        destination_feed_id=candidate.id,
        matching_feed_ids=matching_ids,
        packages=packages,
    )


def reconcile_feeds(
    destination: FeedQueries,
    discovery: FeedDiscovery,
    destination_workspace_ids: Mapping[str, str],
) -> FeedDiscovery:
    """Reconcile included feeds while preserving exclusions and original order.

    A 401/403 from a workspace feed list leaves its feeds unchecked. A
    package-list 401/403 leaves only that feed unchecked. Other errors fail the
    task and are not converted into partial results.
    """
    grouped: Dict[str, List[Tuple[int, DiscoveredFeed]]] = defaultdict(list)
    results: Dict[int, FeedReconciliation] = {}
    error_statuses: Dict[int, int] = {}
    for index, feed in enumerate(discovery.feeds):
        if feed.decision != "include":
            continue
        workspace_id = destination_workspace_ids.get(feed.destination_workspace or "")
        if workspace_id is None:
            results[index] = reconcile_feed(feed, None, (), destination.list_packages)
            _logger.debug(
                "Workspace not yet on destination: feed=%s workspace=%s",
                feed.id,
                feed.source_workspace,
            )
        else:
            grouped[workspace_id].append((index, feed))

    for workspace_id, indexed_feeds in grouped.items():
        try:
            workspace_feeds = destination.list_feeds(workspace_id)
        except requests.HTTPError as exc:
            if not is_authorization_error(exc):
                raise
            _log_not_checked(
                indexed_feeds[0][1].destination_workspace or "",
                exc,
            )
            for index, _ in indexed_feeds:
                status = _error_status(exc)
                if status is not None:
                    error_statuses[index] = status
            continue
        for index, feed in indexed_feeds:
            try:
                results[index] = reconcile_feed(
                    feed,
                    workspace_id,
                    workspace_feeds,
                    destination.list_packages,
                )
            except requests.HTTPError as exc:
                if not is_authorization_error(exc):
                    raise
                _log_not_checked(feed.destination_workspace or "", exc, feed.id)
                status = _error_status(exc)
                if status is not None:
                    error_statuses[index] = status

    feeds = tuple(
        (
            feed.model_copy(
                update={
                    "reconciliation": results.get(index),
                    "reconciliation_error_status": error_statuses.get(index),
                }
            )
            if feed.decision == "include"
            else feed
        )
        for index, feed in enumerate(discovery.feeds)
    )
    create_count = sum(
        feed.reconciliation is not None and feed.reconciliation.action == "create"
        for feed in feeds
        if feed.decision == "include"
    )
    destination_feed_count: Optional[int] = None
    if create_count:
        try:
            destination_feed_count = len(destination.list_feeds(None))
        except requests.HTTPError as exc:
            if not is_authorization_error(exc):
                raise
            _logger.warning(
                "Destination feed limit not checked: status=%d request_id=%s",
                _error_status(exc),
                _request_id(exc),
            )
        if (
            destination_feed_count is not None
            and destination_feed_count + create_count > FEED_LIMIT
        ):
            _logger.warning(
                "Destination feed limit may be exceeded: visible_count=%d creates=%d limit=%d",
                destination_feed_count,
                create_count,
                FEED_LIMIT,
            )

    result = discovery.model_copy(
        update={
            "feeds": feeds,
            "destination_feed_count": destination_feed_count,
        }
    )
    _log_summary(result)
    return result


def mark_feeds_unchecked(discovery: FeedDiscovery, exc: requests.HTTPError) -> FeedDiscovery:
    """Leave every included feed unchecked after a destination workspace lookup is denied.

    Args:
        discovery: Planned feed discovery result.
        exc: The 401/403 from the destination workspace lookup.
    """
    _logger.warning(
        "Feed reconciliation not checked: destination workspaces not readable: "
        "status=%s request_id=%s",
        _error_status(exc),
        _request_id(exc),
    )
    status = _error_status(exc)
    result = discovery.model_copy(
        update={
            "feeds": tuple(
                (
                    feed.model_copy(
                        update={"reconciliation": None, "reconciliation_error_status": status}
                    )
                    if feed.decision == "include"
                    else feed
                )
                for feed in discovery.feeds
            ),
            "destination_feed_count": None,
        }
    )
    _log_summary(result)
    return result


def is_authorization_error(exc: requests.HTTPError) -> bool:
    """Return whether a destination read failed with 401 or 403."""
    return _error_status(exc) in (401, 403)


def _reconcile_package(
    source: DiscoveredPackage, destination: Optional[DestinationPackage]
) -> PackageReconciliation:
    if destination is None:
        return PackageReconciliation(package_id=source.id, action="upload")

    if source.md5 and destination.md5:
        if source.md5.lower() == destination.md5.lower():
            return PackageReconciliation(
                package_id=source.id,
                action="accept_existing",
                destination_package_id=destination.id,
            )
        return PackageReconciliation(
            package_id=source.id,
            action="content_conflict",
            destination_package_id=destination.id,
            conflict=PackageConflict.MD5_MISMATCH,
        )

    if not source.md5 and source.size_bytes is not None and destination.size is not None:
        if source.size_bytes == destination.size:
            return PackageReconciliation(
                package_id=source.id,
                action="accept_existing",
                destination_package_id=destination.id,
            )
        return PackageReconciliation(
            package_id=source.id,
            action="content_conflict",
            destination_package_id=destination.id,
            conflict=PackageConflict.SIZE_MISMATCH,
        )
    return PackageReconciliation(
        package_id=source.id,
        action="content_conflict",
        destination_package_id=destination.id,
        conflict=PackageConflict.UNVERIFIABLE,
    )


def _error_status(exc: requests.HTTPError) -> Optional[int]:
    return exc.response.status_code if exc.response is not None else None


def _request_id(exc: requests.HTTPError) -> str:
    if exc.response is None:
        return "unknown"
    request = exc.response.request
    if request is None:
        return exc.response.headers.get("X-Request-Id", "unknown")
    return request.headers.get("X-Request-Id", "unknown")


def _log_not_checked(
    workspace: str, exc: requests.HTTPError, feed_id: Optional[str] = None
) -> None:
    _logger.warning(
        "Feed reconciliation not checked: workspace=%s feed=%s status=%s request_id=%s",
        workspace,
        feed_id or "all",
        _error_status(exc),
        _request_id(exc),
    )


def _truncate(description: Optional[str]) -> str:
    if description is None:
        return "None"
    return description[:100]


def _log_summary(discovery: FeedDiscovery) -> None:
    counts = {
        action: sum(
            feed.reconciliation is not None and feed.reconciliation.action == action
            for feed in discovery.included
        )
        for action in ("create", "reuse", "accept_existing", "skip")
    }
    package_uploads = sum(
        (
            feed.package_count
            if feed.reconciliation is not None and feed.reconciliation.action == "create"
            else feed.reconciliation.upload_count if feed.reconciliation is not None else 0
        )
        for feed in discovery.included
    )
    accepted = sum(
        (
            feed.package_count
            if feed.reconciliation is not None and feed.reconciliation.action == "accept_existing"
            else feed.reconciliation.accepted_count if feed.reconciliation is not None else 0
        )
        for feed in discovery.included
    )
    conflicts = sum(
        feed.reconciliation.content_conflict_count
        for feed in discovery.included
        if feed.reconciliation is not None
    )
    for feed in discovery.included:
        reconciliation = feed.reconciliation
        if reconciliation is None:
            continue
        _logger.info(
            "Feed reconciled: feed=%s workspace=%s action=%s destination_feed=%s "
            "upload=%d accepted=%d content_conflicts=%d",
            feed.id,
            feed.source_workspace,
            reconciliation.action,
            reconciliation.destination_feed_id
            or ",".join(reconciliation.matching_feed_ids)
            or None,
            (
                feed.package_count
                if reconciliation.action == "create"
                else reconciliation.upload_count
            ),
            (
                feed.package_count
                if reconciliation.action == "accept_existing"
                else reconciliation.accepted_count
            ),
            reconciliation.content_conflict_count,
        )
    _logger.info(
        "Feed reconciliation finished: create=%d reuse=%d accept_existing=%d skip=%d "
        "packages_to_upload=%d accepted_packages=%d content_conflicts=%d",
        counts["create"],
        counts["reuse"],
        counts["accept_existing"],
        counts["skip"],
        package_uploads,
        accepted,
        conflicts,
    )
