"""Destination-constraint planning over persisted feed discovery results."""

import logging
from collections import Counter, defaultdict
from typing import Dict, List, Optional, Tuple

from slcli.migration.feeds.models import (
    DiscoveredFeed,
    FeedDiscovery,
    FeedExclusionReason,
    FeedWarning,
)
from slcli.migration.feeds.validation import (
    destination_feed_name,
    destination_platform,
    package_issues,
    truncate_description,
)

_logger = logging.getLogger(__name__)


def _validate(feed: DiscoveredFeed) -> DiscoveredFeed:
    reasons: List[FeedExclusionReason] = [
        reason
        for reason in feed.exclusion_reasons
        if reason == FeedExclusionReason.NO_WORKSPACE_MAPPING
    ]
    warnings: List[FeedWarning] = []

    name = destination_feed_name(feed.name)
    if name is None:
        reasons.append(FeedExclusionReason.INVALID_NAME)
        name = feed.name
    elif name != feed.name:
        warnings.append(FeedWarning.NAME_CHANGED)

    description, truncated = truncate_description(feed.description)
    if truncated:
        warnings.append(FeedWarning.DESCRIPTION_TRUNCATED)

    platform = destination_platform(feed.platform)
    if platform is None:
        reasons.append(FeedExclusionReason.UNSUPPORTED_PLATFORM)

    packages = tuple(
        package.model_copy(
            update={"issues": package_issues(package.file_name, package.size_bytes, platform)}
        )
        for package in feed.packages
    )
    if any(package.issues for package in packages):
        reasons.append(FeedExclusionReason.INVALID_PACKAGES)
    if any(package.md5 is None for package in packages):
        warnings.append(FeedWarning.PACKAGES_WITHOUT_MD5)
    if any(package.size_bytes is None for package in packages):
        warnings.append(FeedWarning.PACKAGES_WITHOUT_SIZE)
    if feed.package_sources:
        warnings.append(FeedWarning.PACKAGE_SOURCES_NOT_MIGRATED)
    if feed.ready is False:
        warnings.append(FeedWarning.FEED_NOT_READY)

    return feed.model_copy(
        update={
            "destination_name": name,
            "destination_description": description,
            "destination_platform": platform,
            "packages": packages,
            "warnings": tuple(warnings),
            "exclusion_reasons": tuple(reasons),
        }
    )


def _duplicate_ids(feeds: List[DiscoveredFeed]) -> Dict[str, Tuple[str, ...]]:
    groups: Dict[Tuple[Optional[str], Optional[str]], List[str]] = defaultdict(list)
    for feed in feeds:
        if not feed.exclusion_reasons:
            groups[(feed.destination_workspace, feed.destination_name)].append(feed.id)
    return {
        feed_id: tuple(other for other in ids if other != feed_id)
        for ids in groups.values()
        if len(ids) > 1
        for feed_id in ids
    }


def _detail(feed: DiscoveredFeed) -> Optional[str]:
    parts = []
    for reason in feed.exclusion_reasons:
        if reason == FeedExclusionReason.NO_WORKSPACE_MAPPING:
            parts.append(f'no destination workspace mapping for "{feed.source_workspace}"')
        elif reason == FeedExclusionReason.INVALID_NAME:
            parts.append(f'invalid name "{feed.name}"')
        elif reason == FeedExclusionReason.UNSUPPORTED_PLATFORM:
            parts.append(f'unsupported platform "{feed.platform}"')
        elif reason == FeedExclusionReason.INVALID_PACKAGES:
            invalid = ", ".join(
                f"{package.file_name} ({', '.join(issue.value for issue in package.issues)})"
                for package in feed.packages
                if package.issues
            )
            parts.append(f"invalid packages: {invalid}")
        elif reason == FeedExclusionReason.DUPLICATE_DESTINATION_NAME:
            parts.append(
                f'duplicate destination name "{feed.destination_name}" in '
                f'"{feed.destination_workspace}" with feed '
                f"{', '.join(feed.duplicate_name_feed_ids)}"
            )
    return "; ".join(parts) or None


def _log(feed: DiscoveredFeed) -> None:
    if feed.decision == "exclude":
        _logger.info(
            "Feed excluded: feed=%s workspace=%s reasons=%s package_issues=%s "
            "duplicate_name_feeds=%s",
            feed.id,
            feed.source_workspace,
            ",".join(reason.value for reason in feed.exclusion_reasons),
            ",".join(
                f"{package.id}:{'|'.join(issue.value for issue in package.issues)}"
                for package in feed.packages
                if package.issues
            ),
            ",".join(feed.duplicate_name_feed_ids),
        )
        return
    if FeedWarning.NAME_CHANGED in feed.warnings:
        _logger.warning(
            'Feed "%s/%s" will be created as "%s" (feed=%s)',
            feed.source_workspace,
            feed.name,
            feed.destination_name,
            feed.id,
        )
    other_warnings = [w.value for w in feed.warnings if w != FeedWarning.NAME_CHANGED]
    if other_warnings:
        _logger.debug("Feed warnings: feed=%s warnings=%s", feed.id, ",".join(other_warnings))


def plan_feeds(discovery: FeedDiscovery) -> FeedDiscovery:
    """Apply destination constraints to discovered feeds without any server calls.

    Fills in each feed's destination name, description, and platform, package
    issues, warnings, exclusion reasons, and final decision. Feeds that would
    collide on a destination name in one workspace are all excluded.

    Args:
        discovery: The persisted source discovery result.

    Returns:
        A copy of the discovery with the planning fields filled in.
    """
    validated = [_validate(feed) for feed in discovery.feeds]
    duplicates = _duplicate_ids(validated)
    decided: List[DiscoveredFeed] = []
    for feed in validated:
        reasons = feed.exclusion_reasons
        others = duplicates.get(feed.id, ())
        if others:
            reasons = reasons + (FeedExclusionReason.DUPLICATE_DESTINATION_NAME,)
        decided.append(
            feed.model_copy(
                update={
                    "exclusion_reasons": reasons,
                    "duplicate_name_feed_ids": others,
                    "decision": "exclude" if reasons else "include",
                }
            )
        )

    package_feed_counts = Counter(
        package.id
        for feed in decided
        if feed.decision == "include"
        for package in {p.id: p for p in feed.packages}.values()
    )
    planned: List[DiscoveredFeed] = []
    for feed in decided:
        update: Dict[str, object] = {}
        if feed.decision == "include" and any(
            package_feed_counts[package.id] > 1 for package in feed.packages
        ):
            update["warnings"] = feed.warnings + (FeedWarning.SHARED_PACKAGES,)
        feed = feed.model_copy(update=update)
        feed = feed.model_copy(update={"detail": _detail(feed)})
        _log(feed)
        planned.append(feed)

    result = discovery.model_copy(update={"feeds": tuple(planned)})
    excluded = Counter(reason.value for feed in result.feeds for reason in feed.exclusion_reasons)
    _logger.info(
        "Feed planning finished: included=%d excluded=%d excluded_by_reason=%s "
        "packages=%d bytes=%d",
        len(result.included),
        len(result.feeds) - len(result.included),
        ",".join(f"{reason}:{count}" for reason, count in sorted(excluded.items())),
        result.package_count,
        result.total_bytes,
    )
    return result
