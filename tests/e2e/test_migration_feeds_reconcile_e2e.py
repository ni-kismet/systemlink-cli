"""Exercise feed reconciliation against fixture-owned destination feeds."""

import hashlib
import os
import uuid
from pathlib import Path
from typing import Dict, List, Optional

import pytest
import requests

from slcli.migration.connection import MigrationConnection, resolve_migration_connection
from slcli.migration.feeds.destination_client import DestinationFeedClient
from slcli.migration.feeds.models import (
    DiscoveredFeed,
    DiscoveredPackage,
    FeedConflict,
    FeedDiscovery,
)
from slcli.migration.feeds.reconciliation import reconcile_feeds
from slcli.ssl_trust import inject_os_trust
from tests.e2e.migration_endpoints import DESTINATION_PROFILE_ENV, get_or_create_workspace
from tests.e2e.workspaces import E2EWorkspace
from tests.replay.server import Deck

pytestmark = [pytest.mark.e2e_migration]

PACKAGES_DIR = Path(__file__).parent / "packages"
MATCHING_PACKAGE = PACKAGES_DIR / "eula-ni-standard.nipkg"
CONFLICT_PACKAGE = PACKAGES_DIR / "slcli-e2e-dummy_20.7.0.1-0+d1_all.ipk"
DIFFERENT_PACKAGE = PACKAGES_DIR / "slcli-e2e-dummy-notices_20.7.0.1-0+d1_all.ipk"


@pytest.fixture
def unique_id(replay_decks: Dict[str, Deck]) -> str:
    """Return a fresh feed-name identifier, or the recorded one on destination replay."""
    destination_deck = replay_decks.get("destination")
    return (
        destination_deck.generated("feedUniqueId", lambda: uuid.uuid4().hex[:8])
        if destination_deck
        else uuid.uuid4().hex[:8]
    )


def _create_feed(
    session: requests.Session,
    connection: MigrationConnection,
    name: str,
    platform: str,
    workspace_id: str,
    description: Optional[str] = None,
) -> str:
    response = session.post(
        f"{connection.base_url}/nifeed/v1/feeds",
        json={
            "name": name,
            "description": description,
            "platform": platform,
            "workspace": workspace_id,
        },
        timeout=30,
    )
    response.raise_for_status()
    return str(response.json()["id"])


def _upload_package(
    session: requests.Session,
    connection: MigrationConnection,
    feed_id: str,
    file_name: str,
    content: bytes,
) -> None:
    response = session.post(
        f"{connection.base_url}/nifeed/v1/feeds/{feed_id}/packages",
        params={"shouldOverwrite": "false"},
        files={"package": (file_name, content, "application/octet-stream")},
        timeout=300,
    )
    response.raise_for_status()


def _delete_feed(session: requests.Session, connection: MigrationConnection, feed_id: str) -> None:
    response = session.delete(
        f"{connection.base_url}/nifeed/v1/feeds/{feed_id}",
        timeout=30,
    )
    response.raise_for_status()


def _discovered_feed(
    source_id: str,
    name: str,
    destination_name: str,
    platform: str,
    package: Optional[DiscoveredPackage] = None,
) -> DiscoveredFeed:
    return DiscoveredFeed(
        id=source_id,
        name=name,
        platform=platform.lower(),
        source_workspace="source-workspace",
        destination_workspace=E2EWorkspace.DESTINATION.value,
        destination_name=destination_name,
        destination_description=None,
        destination_platform=platform,
        packages=(package,) if package else (),
        decision="include",
    )


def test_feed_reconciliation_matches_configuration_and_package_content(
    unique_id: str, migration_limits: str
) -> None:
    """Matching feeds are reused; configuration and content conflicts are preserved."""
    profile = os.getenv(DESTINATION_PROFILE_ENV)
    if not profile:
        pytest.skip(f"{DESTINATION_PROFILE_ENV} is not configured")
    inject_os_trust()
    connection = resolve_migration_connection(profile)
    workspace_id = get_or_create_workspace(connection, E2EWorkspace.DESTINATION)
    names = {
        kind: f"e2e-slcli-reconcile-{unique_id}-{kind}"
        for kind in ("matching", "description", "content")
    }

    matching_content = MATCHING_PACKAGE.read_bytes()
    source_content = CONFLICT_PACKAGE.read_bytes()
    package_conflict_content = DIFFERENT_PACKAGE.read_bytes()
    matching_package = DiscoveredPackage(
        id="source-package-matching",
        file_name=MATCHING_PACKAGE.name,
        size_bytes=len(matching_content),
        md5=hashlib.md5(matching_content, usedforsecurity=False).hexdigest(),
    )
    conflicting_package = DiscoveredPackage(
        id="source-package-conflicting",
        file_name=CONFLICT_PACKAGE.name,
        size_bytes=len(source_content),
        md5=hashlib.md5(source_content, usedforsecurity=False).hexdigest(),
    )
    discovery = FeedDiscovery(
        feeds=(
            _discovered_feed(
                "source-feed-matching",
                "Matching source feed",
                names["matching"],
                "WINDOWS",
                matching_package,
            ),
            _discovered_feed(
                "source-feed-description",
                "Description source feed",
                names["description"],
                "NI_LINUX_RT",
            ),
            _discovered_feed(
                "source-feed-content",
                "Content source feed",
                names["content"],
                "NI_LINUX_RT",
                conflicting_package,
            ),
        )
    )

    cleanup_failures: List[str] = []
    with connection.create_session() as session:
        feed_ids: List[str] = []
        try:
            matching_id = _create_feed(
                session, connection, names["matching"], "WINDOWS", workspace_id
            )
            feed_ids.append(matching_id)
            _upload_package(
                session,
                connection,
                matching_id,
                MATCHING_PACKAGE.name,
                matching_content,
            )

            description_id = _create_feed(
                session,
                connection,
                names["description"],
                "NI_LINUX_RT",
                workspace_id,
                description="destination-only description",
            )
            feed_ids.append(description_id)

            content_id = _create_feed(
                session, connection, names["content"], "NI_LINUX_RT", workspace_id
            )
            feed_ids.append(content_id)
            _upload_package(
                session,
                connection,
                content_id,
                CONFLICT_PACKAGE.name,
                package_conflict_content,
            )

            reconciled = reconcile_feeds(
                DestinationFeedClient(connection, session),
                discovery,
                {E2EWorkspace.DESTINATION.value: workspace_id},
            )
        finally:
            for feed_id in feed_ids:
                try:
                    _delete_feed(session, connection, feed_id)
                except requests.RequestException as exc:
                    cleanup_failures.append(f"{feed_id}: {exc}")

    assert not cleanup_failures, f"Destination feeds were not deleted: {cleanup_failures}"

    matching, description, content = [feed.reconciliation for feed in reconciled.feeds]
    assert matching is not None
    assert description is not None
    assert content is not None
    assert [matching.action, description.action, content.action] == [
        "accept_existing",
        "skip",
        "reuse",
    ]
    assert matching.accepted_count == 1
    assert description.matching_feed_ids == (description_id,)
    assert description.conflicts == (FeedConflict.DESCRIPTION,)
    package_conflict = content.packages[0]
    assert package_conflict.conflict is not None
    assert package_conflict.conflict.value == "md5_mismatch"
    assert package_conflict.destination_package_id
