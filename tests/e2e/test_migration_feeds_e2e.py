"""Source feed package listing and download, replayed from a tape with saved package files.

A module fixture creates a feed in a fixture-owned source workspace, uploads the
small ``.ipk`` packages in ``tests/e2e/packages``, and deletes the feed afterward,
so the tape can be recorded against any SystemLink Server.
"""

import hashlib
import os
import time
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, TypeVar

import pytest
import requests

from slcli.migration.connection import resolve_migration_connection
from slcli.ssl_trust import inject_os_trust
from tests.e2e.migration_endpoints import SOURCE_PROFILE_ENV, get_or_create_workspace
from tests.e2e.workspaces import E2EWorkspace

pytestmark = [pytest.mark.e2e_migration]

FEED_NAME = "e2e-slcli-migration-feeds"
PACKAGES = sorted((Path(__file__).parent / "packages").glob("*.ipk"))
TIMEOUT_SECONDS = 300
POLL_SECONDS = 1.0

T = TypeVar("T")


def _poll(description: str, check: Callable[[], Optional[T]]) -> T:
    deadline = time.monotonic() + TIMEOUT_SECONDS
    while True:
        result = check()
        if result is not None:
            return result
        if time.monotonic() > deadline:
            raise TimeoutError(f"Timed out waiting for {description}")
        time.sleep(POLL_SECONDS)


@dataclass(frozen=True)
class FeedServiceClient:
    """Client for the SystemLink Server feed API (``/nirepo/v1``) used by these tests.

    Feed and package changes run as asynchronous jobs. Each method that starts a job
    waits for it, so the change is complete when the method returns.
    """

    base_url: str
    session: requests.Session

    def list_feeds(self, workspace_id: str) -> List[Dict[str, Any]]:
        """Return the feeds listed for a workspace.

        The server may ignore the workspace filter, so callers should check each
        feed's ``workspace`` themselves.
        """
        return list(
            self._send("GET", "/feeds", params={"workspace": workspace_id}).get("feeds", [])
        )

    def create_feed(self, name: str, platform: str, workspace_id: str) -> str:
        """Create a feed and return its ID."""
        created = self._send(
            "POST",
            "/feeds",
            json={"feedName": name, "platform": platform, "workspace": workspace_id},
        )
        job_id = self._job_id(created)
        return str(self._wait_for_job(job_id)["resourceId"] if job_id else created["id"])

    def delete_feed(self, feed_id: str) -> None:
        """Delete a feed."""
        job_id = self._job_id(self._send("DELETE", f"/feeds/{feed_id}"))
        if job_id:
            self._wait_for_job(job_id)

    def upload_package(self, package: Path) -> str:
        """Upload a package file to the package pool, overwriting any copy, and return its ID."""
        uploaded = self._send(
            "POST",
            "/upload-packages",
            params={"shouldOverwrite": "true"},
            files={"package": (package.name, package.read_bytes(), "application/octet-stream")},
        )
        [job_id] = uploaded["jobIds"]
        return str(self._wait_for_job(job_id)["resourceId"])

    def add_package_references(self, feed_id: str, package_ids: Set[str]) -> None:
        """Start adding pool packages to a feed.

        This doesn't wait, because the job isn't always queryable. Poll
        ``list_feed_packages`` instead.
        """
        self._send(
            "POST",
            f"/feeds/{feed_id}/add-package-references",
            json={"packageReferences": sorted(package_ids)},
        )

    def list_feed_packages(self, feed_id: str) -> List[Dict[str, Any]]:
        """Return the packages a feed lists."""
        return list(self._send("GET", f"/feeds/{feed_id}/packages").get("packages", []))

    def download_package(self, package: Dict[str, Any]) -> bytes:
        """Download a listed package's file."""
        response = self.session.get(f"{self.base_url}{package['fileUri']}", timeout=30)
        response.raise_for_status()
        return response.content

    def _send(self, method: str, path: str, **kwargs: Any) -> Dict[str, Any]:
        response = self.session.request(
            method, f"{self.base_url}/nirepo/v1{path}", timeout=30, **kwargs
        )
        response.raise_for_status()
        return response.json() if response.content else {}

    @staticmethod
    def _job_id(data: Dict[str, Any]) -> Optional[str]:
        job_id = data.get("jobId") or data.get("job", {}).get("id")
        return str(job_id) if job_id else None

    def _wait_for_job(self, job_id: str) -> Dict[str, Any]:
        def check() -> Optional[Dict[str, Any]]:
            data = self._send("GET", f"/jobs/{job_id}")
            job: Dict[str, Any] = data.get("job", data)
            status = str(job.get("status", "")).upper()
            if status in ("FAILED", "ERROR"):
                raise AssertionError(f"Job {job_id} failed: {job.get('error')}")
            return job if status in ("SUCCEEDED", "SUCCESS", "COMPLETED") else None

        return _poll(f"job {job_id}", check)


@dataclass(frozen=True)
class SeededFeed:
    """A source feed holding every package in ``PACKAGES``."""

    client: FeedServiceClient
    feed_id: str


@pytest.fixture(scope="module")
def seeded() -> Generator[SeededFeed, None, None]:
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
            package_ids = {client.upload_package(package) for package in PACKAGES}
            client.add_package_references(feed_id, package_ids)
            _poll(
                "the feed to list the uploaded packages",
                lambda: package_ids <= {p["id"] for p in client.list_feed_packages(feed_id)}
                or None,
            )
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
