"""Source feed package listing and download, replayed from a tape with saved package files.

A module fixture creates a feed in a fixture-owned source workspace, uploads the
small ``.ipk`` packages in ``tests/e2e/packages``, and deletes the feed afterward,
so the tape can be recorded against any SystemLink Server.
"""

import hashlib
import os
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path

import pytest

from slcli.migration.connection import resolve_migration_connection
from slcli.ssl_trust import inject_os_trust
from tests.e2e.feed_service import FeedServiceClient
from tests.e2e.migration_endpoints import SOURCE_PROFILE_ENV, get_or_create_workspace
from tests.e2e.workspaces import E2EWorkspace

pytestmark = [pytest.mark.e2e_migration]

FEED_NAME = "e2e-slcli-migration-feeds"
PACKAGES = sorted((Path(__file__).parent / "packages").glob("*.ipk"))


@dataclass(frozen=True)
class SeededFeed:
    """A source feed holding every package in ``PACKAGES``."""

    client: FeedServiceClient
    feed_id: str


@pytest.fixture(scope="module")
def seeded(migration_limits: str) -> Generator[SeededFeed, None, None]:
    """Create the feed and upload the packages, then delete the feed afterward.

    Uploads overwrite, so the fixed packages never accumulate in the package pool.
    """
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
            yield SeededFeed(client, feed_id)
        finally:
            client.delete_feed(feed_id)


def test_feed_packages_download_with_listed_size_and_md5(seeded: SeededFeed) -> None:
    """Every package the feed lists downloads intact, with the size and MD5 the listing reports."""
    expected = {package.name: package.read_bytes() for package in PACKAGES}
    packages = seeded.client.list_feed_packages(seeded.feed_id)

    assert sorted(p["metadata"]["fileName"] for p in packages) == sorted(expected)
    for package in packages:
        metadata = package["metadata"]
        content = seeded.client.download_package(package)
        assert content == expected[metadata["fileName"]]
        assert len(content) == metadata["size"]
        md5 = hashlib.md5(content, usedforsecurity=False).hexdigest()
        assert md5 == metadata["attributes"]["MD5sum"]
