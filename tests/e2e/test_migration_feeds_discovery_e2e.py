"""Source feed discovery and planning, replayed from a tape recorded against SLS.

A module fixture creates feeds in two fixture-owned source workspaces, covering a
Windows feed, an NI Linux RT feed whose name needs sanitizing, two feeds whose
names collide after sanitizing, and a feed in an unmapped workspace. It deletes
the feeds afterward, so the tape can be recorded against any SystemLink Server.
"""

import hashlib
import os
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from slcli.migration.connection import resolve_migration_connection
from slcli.migration.feeds.client import SourceFeedClient
from slcli.migration.feeds.discovery import discover_feeds
from slcli.migration.feeds.models import (
    DiscoveredFeed,
    DiscoveredPackage,
    FeedExclusionReason,
    FeedWarning,
)
from slcli.migration.feeds.planning import plan_feeds
from slcli.ssl_trust import inject_os_trust
from tests.e2e.feed_service import FeedServiceClient
from tests.e2e.migration_endpoints import SOURCE_PROFILE_ENV, get_or_create_workspace
from tests.e2e.workspaces import E2EWorkspace

pytestmark = [pytest.mark.e2e_migration]

PACKAGES_DIR = Path(__file__).parent / "packages"
NIPKG = PACKAGES_DIR / "eula-ni-standard.nipkg"
IPK = PACKAGES_DIR / "slcli-e2e-dummy_20.7.0.1-0+d1_all.ipk"
OTHER_IPK = PACKAGES_DIR / "slcli-e2e-dummy-notices_20.7.0.1-0+d1_all.ipk"
DESTINATION_WORKSPACE = E2EWorkspace.DESTINATION.value


@dataclass(frozen=True)
class FeedSpec:
    """A fixture feed to create on the source server."""

    name: str
    platform: str
    workspace: E2EWorkspace
    packages: List[Path]


WINDOWS = FeedSpec("e2e-slcli-discovery-windows", "windows", E2EWorkspace.SOURCE, [NIPKG])
RENAMED = FeedSpec(".NET e2e-slcli-discovery", "ni-linux-rt", E2EWorkspace.SOURCE, [IPK])
COLLIDING_PLUS = FeedSpec("e2e-slcli-discovery+dup", "ni-linux-rt", E2EWorkspace.SOURCE, [])
COLLIDING_UNDERSCORE = FeedSpec("e2e-slcli-discovery_dup", "ni-linux-rt", E2EWorkspace.SOURCE, [])
UNMAPPED = FeedSpec(
    "e2e-slcli-discovery-other", "ni-linux-rt", E2EWorkspace.SOURCE_OTHER, [OTHER_IPK]
)
FEEDS = [WINDOWS, RENAMED, COLLIDING_PLUS, COLLIDING_UNDERSCORE, UNMAPPED]


@dataclass(frozen=True)
class SeededFeeds:
    """The fixture feeds, the selected source workspaces, and the packages each feed lists."""

    client: SourceFeedClient
    workspaces: Dict[str, str]
    """Selected source workspace name by ID."""
    feed_ids: Dict[str, str]
    """Feed ID by fixture feed name."""
    packages: Dict[str, List[Dict[str, Any]]]
    """The feed package listing by fixture feed name."""


@pytest.fixture(scope="module")
def seeded(migration_limits: str) -> Generator[SeededFeeds, None, None]:
    """Create the fixture feeds and upload their packages, then delete the feeds afterward."""
    profile = os.getenv(SOURCE_PROFILE_ENV)
    if not profile:
        pytest.skip(f"{SOURCE_PROFILE_ENV} is not configured")
    inject_os_trust()
    connection = resolve_migration_connection(profile)
    workspace_ids = {
        workspace: get_or_create_workspace(connection, workspace)
        for workspace in (E2EWorkspace.SOURCE, E2EWorkspace.SOURCE_OTHER)
    }

    with connection.create_session() as session:
        client = FeedServiceClient(connection.base_url, session)
        names = {spec.name for spec in FEEDS}
        # A failed earlier run may have left fixture feeds behind.
        for workspace_id in workspace_ids.values():
            for feed in client.list_feeds(workspace_id):
                if feed.get("feedName") in names and feed.get("workspace") == workspace_id:
                    client.delete_feed(feed["id"])

        feed_ids: Dict[str, str] = {}
        try:
            packages: Dict[str, List[Dict[str, Any]]] = {}
            for spec in FEEDS:
                feed_id = client.create_feed(
                    spec.name, spec.platform, workspace_ids[spec.workspace]
                )
                feed_ids[spec.name] = feed_id
                packages[spec.name] = (
                    client.add_packages(feed_id, spec.packages) if spec.packages else []
                )
            yield SeededFeeds(
                SourceFeedClient(connection, session),
                {workspace_id: ws.value for ws, workspace_id in workspace_ids.items()},
                feed_ids,
                packages,
            )
        finally:
            for feed_id in feed_ids.values():
                client.delete_feed(feed_id)


def _expected_packages(seeded: SeededFeeds, spec: FeedSpec) -> tuple[DiscoveredPackage, ...]:
    listed = {p["metadata"]["fileName"]: p for p in seeded.packages[spec.name]}
    return tuple(
        DiscoveredPackage(
            id=listed[path.name]["id"],
            file_name=path.name,
            download_path=listed[path.name]["fileUri"],
            size_bytes=len(path.read_bytes()),
            md5=hashlib.md5(path.read_bytes(), usedforsecurity=False).hexdigest(),
        )
        for path in sorted(spec.packages, key=lambda p: p.name)
    )


def _expected(
    seeded: SeededFeeds,
    spec: FeedSpec,
    *,
    destination_name: str,
    destination_platform: str,
    mapped: bool = True,
    warnings: tuple[FeedWarning, ...] = (),
    reasons: tuple[FeedExclusionReason, ...] = (),
    duplicates: tuple[str, ...] = (),
    detail: Optional[str] = None,
) -> DiscoveredFeed:
    return DiscoveredFeed(
        id=seeded.feed_ids[spec.name],
        name=spec.name,
        platform=spec.platform,
        source_workspace=spec.workspace.value,
        destination_workspace=DESTINATION_WORKSPACE if mapped else None,
        ready=True,
        packages=_expected_packages(seeded, spec) if mapped else (),
        destination_name=destination_name,
        destination_platform=destination_platform,
        duplicate_name_feed_ids=duplicates,
        detail=detail,
        warnings=warnings,
        decision="exclude" if reasons else "include",
        exclusion_reasons=reasons,
    )


def test_discovered_feeds_are_planned_against_destination_constraints(
    seeded: SeededFeeds,
) -> None:
    """Discovery lists the fixture feeds and packages, and planning decides each one."""
    discovery = discover_feeds(
        seeded.client,
        seeded.workspaces,
        {E2EWorkspace.SOURCE.value: DESTINATION_WORKSPACE},
    )
    planned = plan_feeds(discovery)

    plus_id = seeded.feed_ids[COLLIDING_PLUS.name]
    underscore_id = seeded.feed_ids[COLLIDING_UNDERSCORE.name]
    collision = (
        f'duplicate destination name "e2e-slcli-discovery_dup" in "{DESTINATION_WORKSPACE}" '
        "with feed "
    )
    expected = [
        _expected(seeded, WINDOWS, destination_name=WINDOWS.name, destination_platform="WINDOWS"),
        _expected(
            seeded,
            RENAMED,
            destination_name="NET e2e-slcli-discovery",
            destination_platform="NI_LINUX_RT",
            warnings=(FeedWarning.NAME_CHANGED,),
        ),
        _expected(
            seeded,
            COLLIDING_PLUS,
            destination_name="e2e-slcli-discovery_dup",
            destination_platform="NI_LINUX_RT",
            warnings=(FeedWarning.NAME_CHANGED,),
            reasons=(FeedExclusionReason.DUPLICATE_DESTINATION_NAME,),
            duplicates=(underscore_id,),
            detail=collision + underscore_id,
        ),
        _expected(
            seeded,
            COLLIDING_UNDERSCORE,
            destination_name="e2e-slcli-discovery_dup",
            destination_platform="NI_LINUX_RT",
            reasons=(FeedExclusionReason.DUPLICATE_DESTINATION_NAME,),
            duplicates=(plus_id,),
            detail=collision + plus_id,
        ),
        _expected(
            seeded,
            UNMAPPED,
            destination_name=UNMAPPED.name,
            destination_platform="NI_LINUX_RT",
            mapped=False,
            reasons=(FeedExclusionReason.NO_WORKSPACE_MAPPING,),
            detail=f'no destination workspace mapping for "{E2EWorkspace.SOURCE_OTHER.value}"',
        ),
    ]
    fixture_ids = set(seeded.feed_ids.values())
    actual = {
        feed.id: feed.model_dump(mode="json") for feed in planned.feeds if feed.id in fixture_ids
    }
    assert actual == {feed.id: feed.model_dump(mode="json") for feed in expected}
