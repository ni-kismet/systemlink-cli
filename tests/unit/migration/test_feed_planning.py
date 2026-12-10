"""Tests for destination-constraint planning of discovered feeds."""

import logging
from typing import Optional

import pytest

from slcli.migration.feeds.models import (
    DiscoveredFeed,
    DiscoveredPackage,
    FeedDiscovery,
    FeedExclusionReason,
    FeedWarning,
    PackageIssue,
)
from slcli.migration.feeds.planning import plan_feeds


def _package(
    package_id: str, file_name: str = "a.nipkg", size: Optional[int] = 1, md5: Optional[str] = "a"
) -> DiscoveredPackage:
    return DiscoveredPackage(id=package_id, file_name=file_name, size_bytes=size, md5=md5)


def _feed(
    feed_id: str,
    name: Optional[str] = None,
    *packages: DiscoveredPackage,
    workspace: str = "Lab",
    destination: Optional[str] = "Lab",
    platform: str = "windows",
) -> DiscoveredFeed:
    return DiscoveredFeed(
        id=feed_id,
        name=name or f"Feed {feed_id}",
        platform=platform,
        source_workspace=workspace,
        destination_workspace=destination,
        packages=packages,
        decision="include",
    )


def _plan(*feeds: DiscoveredFeed) -> FeedDiscovery:
    return plan_feeds(FeedDiscovery(feeds=feeds))


def test_valid_feed_gets_destination_values() -> None:
    """A valid feed is included with its destination configuration."""
    [feed] = _plan(
        _feed("1", "Drivers", _package("p")).model_copy(update={"description": "d"})
    ).feeds

    assert feed.decision == "include"
    assert (feed.destination_name, feed.destination_description) == ("Drivers", "d")
    assert feed.destination_platform == "WINDOWS"
    assert (feed.warnings, feed.exclusion_reasons, feed.detail) == ((), (), None)


def test_one_bad_package_excludes_the_feed() -> None:
    """Any package issue excludes the whole feed with readable detail."""
    [feed] = _plan(_feed("1", "Drivers", _package("p1"), _package("p2", "b.deb"))).feeds

    assert feed.decision == "exclude"
    assert feed.exclusion_reasons == (FeedExclusionReason.INVALID_PACKAGES,)
    assert feed.packages[0].issues == ()
    assert feed.packages[1].issues == (PackageIssue.INCOMPATIBLE_EXTENSION,)
    assert feed.detail == "invalid packages: b.deb (incompatible_extension)"


def test_invalid_name_and_unsupported_platform_exclude() -> None:
    """A name without letters keeps its source name; unknown platforms skip extensions."""
    [feed] = _plan(_feed("1", "123", _package("p", "a.exe"), platform="vxworks")).feeds

    assert feed.exclusion_reasons == (
        FeedExclusionReason.INVALID_NAME,
        FeedExclusionReason.UNSUPPORTED_PLATFORM,
    )
    assert feed.destination_name == "123"
    assert feed.packages[0].issues == ()
    assert feed.detail == 'invalid name "123"; unsupported platform "vxworks"'


def test_warnings_do_not_exclude() -> None:
    """Each warning is recorded while the feed stays included."""
    feed = _feed(
        "1", ".NET", _package("p1", md5=None), _package("p2", "b.nipkg", size=None)
    ).model_copy(
        update={"description": "x" * 501, "package_sources": ("http://up",), "ready": False}
    )

    [planned] = _plan(feed).feeds

    assert planned.decision == "include"
    assert planned.destination_description == "x" * 500
    assert planned.warnings == (
        FeedWarning.NAME_CHANGED,
        FeedWarning.DESCRIPTION_TRUNCATED,
        FeedWarning.PACKAGES_WITHOUT_MD5,
        FeedWarning.PACKAGES_WITHOUT_SIZE,
        FeedWarning.PACKAGE_SOURCES_NOT_MIGRATED,
        FeedWarning.FEED_NOT_READY,
    )


def test_shared_packages_count_only_included_feeds() -> None:
    """A package shared with an excluded feed is not a shared-package warning."""
    plan = _plan(
        _feed("1", "A", _package("shared")),
        _feed("2", "B", _package("shared")),
        _feed("3", "C", _package("other")),
        _feed("4", "D", _package("other"), _package("bad", "b.deb")),
    )

    assert [FeedWarning.SHARED_PACKAGES in f.warnings for f in plan.feeds] == [
        True,
        True,
        False,
        False,
    ]


def test_unmapped_feed_keeps_its_decision() -> None:
    """Feeds without a workspace mapping stay excluded and still get destination values."""
    feed = _feed("1", ".NET", destination=None).model_copy(
        update={
            "decision": "exclude",
            "exclusion_reasons": (FeedExclusionReason.NO_WORKSPACE_MAPPING,),
        }
    )

    [planned] = _plan(feed).feeds

    assert planned.decision == "exclude"
    assert planned.exclusion_reasons == (FeedExclusionReason.NO_WORKSPACE_MAPPING,)
    assert planned.destination_name == "NET"
    assert planned.detail == 'no destination workspace mapping for "Lab"'


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (_feed("1", "Same"), _feed("2", "Same")),
        (_feed("1", "a/b"), _feed("2", "a_b")),
        (_feed("1", "a" * 100 + "x"), _feed("2", "a" * 100 + "y")),
        (_feed("1", "Same", workspace="Lab"), _feed("2", "Same", workspace="Ops")),
    ],
    ids=["same-name", "sanitized", "truncated", "many-to-one-mapping"],
)
def test_duplicate_destination_names_exclude_every_member(
    first: DiscoveredFeed, second: DiscoveredFeed
) -> None:
    """All feeds that would share a destination name in one workspace are excluded."""
    plan = _plan(first, second)

    assert [f.exclusion_reasons for f in plan.feeds] == [
        (FeedExclusionReason.DUPLICATE_DESTINATION_NAME,)
    ] * 2
    assert [f.duplicate_name_feed_ids for f in plan.feeds] == [("2",), ("1",)]
    name = plan.feeds[0].destination_name
    assert plan.feeds[0].detail == f'duplicate destination name "{name}" in "Lab" with feed 2'


def test_already_excluded_feed_does_not_collide() -> None:
    """A feed excluded for another reason can't take a valid feed's name."""
    plan = _plan(_feed("1", "Same", _package("p", "b.deb")), _feed("2", "Same"))

    assert plan.feeds[0].exclusion_reasons == (FeedExclusionReason.INVALID_PACKAGES,)
    assert plan.feeds[1].decision == "include"


def test_names_differing_in_case_are_not_duplicates() -> None:
    """Destination name matching is case-sensitive."""
    plan = _plan(_feed("1", "Same"), _feed("2", "same"))

    assert [f.decision for f in plan.feeds] == ["include", "include"]


def test_result_does_not_depend_on_input_order_or_change_input() -> None:
    """Planning is a pure function of the feeds."""
    feeds = (_feed("1", "Same"), _feed("2", "Same"), _feed("3", "Other"))
    discovery = FeedDiscovery(feeds=feeds)
    reversed_discovery = FeedDiscovery(feeds=feeds[::-1])

    plan = plan_feeds(discovery)

    assert discovery.feeds == feeds
    assert sorted(plan.feeds, key=lambda f: f.id) == sorted(
        plan_feeds(reversed_discovery).feeds, key=lambda f: f.id
    )


def test_planning_log_lines(caplog: pytest.LogCaptureFixture) -> None:
    """Exclusions, renames, other warnings, and the totals are logged."""
    with caplog.at_level(logging.DEBUG, logger="slcli.migration.feeds.planning"):
        _plan(
            _feed("1", ".NET packages", _package("p1", md5=None)),
            _feed("2", "Bad", _package("p2", "b.deb")),
            _feed("3", "123"),
            _feed("4", "Unchanged", _package("p3")),
        )

    assert [(r.levelname, r.getMessage()) for r in caplog.records] == [
        ("WARNING", 'Feed "Lab/.NET packages" will be created as "NET packages" (feed=1)'),
        ("DEBUG", "Feed warnings: feed=1 warnings=packages_without_md5"),
        (
            "INFO",
            "Feed excluded: feed=2 workspace=Lab reasons=invalid_packages "
            "package_issues=p2:incompatible_extension duplicate_name_feeds=",
        ),
        (
            "INFO",
            "Feed excluded: feed=3 workspace=Lab reasons=invalid_name package_issues= "
            "duplicate_name_feeds=",
        ),
        (
            "INFO",
            "Feed planning finished: included=2 excluded=2 "
            "excluded_by_reason=invalid_name:1,invalid_packages:1 packages=2 bytes=2",
        ),
    ]
