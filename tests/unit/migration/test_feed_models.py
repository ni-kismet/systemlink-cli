"""Tests for persisted feed discovery models."""

import json
from typing import Optional

from slcli.migration.feeds.models import (
    DiscoveredFeed,
    DiscoveredPackage,
    FeedDecision,
    FeedDiscovery,
    FeedExclusionReason,
    FeedWarning,
    PackageIssue,
)


def _feed(
    feed_id: str, *sizes: Optional[int], decision: FeedDecision = "include"
) -> DiscoveredFeed:
    return DiscoveredFeed(
        id=feed_id,
        name=feed_id,
        platform="windows",
        source_workspace="Lab",
        packages=tuple(
            DiscoveredPackage(id=f"{feed_id}-{i}", file_name=f"{i}.nipkg", size_bytes=size)
            for i, size in enumerate(sizes)
        ),
        decision=decision,
    )


def test_batching_metadata_counts_known_sizes_and_included_feeds() -> None:
    """Totals count known sizes per feed, and only included feeds overall."""
    discovery = FeedDiscovery(
        feeds=(_feed("a", 10, None, 5), _feed("b", 7), _feed("c", 100, None, decision="exclude"))
    )

    assert (discovery.feeds[0].package_count, discovery.feeds[0].total_bytes) == (3, 15)
    assert discovery.feeds[0].unknown_size_count == 1
    assert [feed.id for feed in discovery.included] == ["a", "b"]
    assert (discovery.package_count, discovery.total_bytes, discovery.unknown_size_count) == (
        4,
        22,
        1,
    )


def test_json_includes_computed_and_planning_fields_and_round_trips() -> None:
    """Persisted JSON carries batching metadata and planning fields and loads back equal."""
    feed = _feed("a", 10).model_copy(
        update={
            "destination_name": "a",
            "destination_platform": "WINDOWS",
            "warnings": (FeedWarning.PACKAGES_WITHOUT_MD5,),
            "exclusion_reasons": (FeedExclusionReason.INVALID_PACKAGES,),
            "decision": "exclude",
            "packages": (
                DiscoveredPackage(
                    id="p", file_name="p.deb", issues=(PackageIssue.INCOMPATIBLE_EXTENSION,)
                ),
            ),
        }
    )
    discovery = FeedDiscovery(feeds=(feed,), out_of_scope_count=3)

    serialized = discovery.model_dump_json()
    body = json.loads(serialized)

    assert (body["package_count"], body["out_of_scope_count"]) == (0, 3)
    assert body["feeds"][0]["package_count"] == 1
    assert body["feeds"][0]["unknown_size_count"] == 1
    assert body["feeds"][0]["exclusion_reasons"] == ["invalid_packages"]
    assert body["feeds"][0]["packages"][0]["issues"] == ["incompatible_extension"]
    assert body["feeds"][0]["warnings"] == ["packages_without_md5"]
    assert FeedDiscovery.model_validate_json(serialized) == discovery
