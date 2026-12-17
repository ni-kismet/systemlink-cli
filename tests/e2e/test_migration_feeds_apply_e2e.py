"""Apply a source SLS feed to the destination, replaying the source from a tape.

A module fixture creates a feed with the small ``.ipk`` packages in
``tests/e2e/packages`` in a fixture-owned source workspace and deletes it
afterward. The test deletes the destination feed it creates.
"""

import hashlib
import os
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List

import pytest
from prefect.settings import PREFECT_API_URL, temporary_settings

from slcli.migration.connection import MigrationConnection, resolve_migration_connection
from slcli.migration.feeds.apply import apply_feed
from slcli.migration.feeds.client import SourceFeedClient
from slcli.migration.feeds.destination_client import DestinationFeedClient
from slcli.migration.feeds.discovery import discover_feeds
from slcli.migration.feeds.planning import plan_feeds
from slcli.migration.feeds.reconciliation import reconcile_feeds
from slcli.migration.limits import ensure_migration_limits
from slcli.ssl_trust import inject_os_trust
from tests.e2e.feed_service import FeedServiceClient
from tests.e2e.migration_endpoints import (
    DESTINATION_PROFILE_ENV,
    SOURCE_PROFILE_ENV,
    get_or_create_workspace,
)
from tests.e2e.workspaces import E2EWorkspace

pytestmark = [pytest.mark.e2e_migration]

FEED_NAME = "e2e-slcli-feeds-apply"
PACKAGES = sorted((Path(__file__).parent / "packages").glob("*.ipk"))
DESTINATION_WORKSPACE = E2EWorkspace.DESTINATION.value


@dataclass(frozen=True)
class SeededFeed:
    """The source connection, its fixture workspace, and the seeded feed."""

    connection: MigrationConnection
    workspace_id: str
    feed_id: str


@pytest.fixture(scope="module")
def seeded() -> Generator[SeededFeed, None, None]:
    """Create the source feed and upload the packages, then delete the feed afterward."""
    profile = os.getenv(SOURCE_PROFILE_ENV)
    if not profile:
        pytest.skip(f"{SOURCE_PROFILE_ENV} is not configured")
    assert PACKAGES, "tests/e2e/packages has no .ipk files"
    inject_os_trust()
    connection = resolve_migration_connection(profile)
    workspace_id = get_or_create_workspace(connection, E2EWorkspace.SOURCE)

    with connection.create_session() as session:
        client = FeedServiceClient(connection.base_url, session)
        # A failed earlier run may have left the feed behind.
        for feed in client.list_feeds(workspace_id):
            if feed.get("feedName") == FEED_NAME and feed.get("workspace") == workspace_id:
                client.delete_feed(feed["id"])
        feed_id = client.create_feed(FEED_NAME, "ni-linux-rt", workspace_id)
        try:
            client.add_packages(feed_id, PACKAGES)
            yield SeededFeed(connection, workspace_id, feed_id)
        finally:
            client.delete_feed(feed_id)


def _delete_destination_feeds(
    connection: MigrationConnection, client: DestinationFeedClient, workspace_id: str
) -> None:
    with connection.create_write_session() as session:
        for feed in client.list_feeds(workspace_id):
            if feed.name == FEED_NAME:
                response = session.delete(
                    f"{connection.base_url}/nifeed/v1/feeds/{feed.id}", timeout=30
                )
                response.raise_for_status()


def test_planned_feed_is_created_with_its_packages_and_reapplied_without_uploads(
    seeded: SeededFeed, test_prefect_server: str
) -> None:
    """Apply creates the feed and uploads every package; a rerun finds them all."""
    profile = os.getenv(DESTINATION_PROFILE_ENV)
    if not profile:
        pytest.skip(f"{DESTINATION_PROFILE_ENV} is not configured")
    expected: Dict[str, bytes] = {package.name: package.read_bytes() for package in PACKAGES}
    destination_connection = resolve_migration_connection(profile)
    destination_workspace_id = get_or_create_workspace(
        destination_connection, E2EWorkspace.DESTINATION
    )
    source = SourceFeedClient(seeded.connection)

    with temporary_settings(updates={PREFECT_API_URL: test_prefect_server}):
        ensure_migration_limits()
        destination = DestinationFeedClient(destination_connection)
        _delete_destination_feeds(destination_connection, destination, destination_workspace_id)
        try:
            discovery = discover_feeds(
                source,
                {seeded.workspace_id: E2EWorkspace.SOURCE.value},
                {E2EWorkspace.SOURCE.value: DESTINATION_WORKSPACE},
            )
            planned = reconcile_feeds(
                destination,
                plan_feeds(discovery),
                {DESTINATION_WORKSPACE: destination_workspace_id},
            )
            [feed] = [feed for feed in planned.feeds if feed.id == seeded.feed_id]
            assert feed.reconciliation is not None
            assert feed.reconciliation.action == "create"

            first = apply_feed(source, destination, feed, destination_workspace_id, 0)
            assert first.destination_feed_id is not None
            listed = destination.list_packages(first.destination_feed_id)
            second = apply_feed(source, destination, feed, destination_workspace_id, 1, first)
        finally:
            _delete_destination_feeds(destination_connection, destination, destination_workspace_id)

    assert (first.status, first.created) == ("migrated", True)
    assert sorted((p.file_name, p.status) for p in first.packages) == [
        (name, "migrated") for name in sorted(expected)
    ]
    assert first.bytes_transferred == sum(len(content) for content in expected.values())
    assert {p.file_name: p.md5 for p in listed} == {
        name: hashlib.md5(content, usedforsecurity=False).hexdigest()
        for name, content in expected.items()
    }
    # The rerun uploads nothing and keeps the bytes the first generation transferred.
    assert (second.status, second.destination_feed_id) == ("migrated", first.destination_feed_id)
    statuses: List[str] = [p.status for p in second.packages]
    assert statuses == ["migrated"] * len(expected)
    assert second.bytes_transferred == first.bytes_transferred
