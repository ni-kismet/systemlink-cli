"""SystemLink Server feed API helpers for seeding feed E2E fixtures."""

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, TypeVar

import requests

TIMEOUT_SECONDS = 300
POLL_SECONDS = 1.0

T = TypeVar("T")


def poll(description: str, check: Callable[[], Optional[T]]) -> T:
    """Call ``check`` until it returns a value other than None, then return that value."""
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
    """Client for the SystemLink Server feed API (``/nirepo/v1``) used by E2E fixtures.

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

    def add_packages(self, feed_id: str, packages: List[Path]) -> List[Dict[str, Any]]:
        """Upload packages, add them to a feed, and return the feed's package listing."""
        package_ids = {self.upload_package(package) for package in packages}
        self.add_package_references(feed_id, package_ids)

        def listed() -> Optional[List[Dict[str, Any]]]:
            packages = self.list_feed_packages(feed_id)
            return packages if package_ids <= {p["id"] for p in packages} else None

        return poll("the feed to list the uploaded packages", listed)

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
            # A finished job redirects to its resource, but the 303 body is the job itself.
            data = self._send("GET", f"/jobs/{job_id}", allow_redirects=False)
            job: Dict[str, Any] = data.get("job", data)
            status = str(job.get("status", "")).upper()
            if status in ("FAILED", "ERROR"):
                raise AssertionError(f"Job {job_id} failed: {job.get('error')}")
            return job if status in ("SUCCEEDED", "SUCCESS", "COMPLETED") else None

        return poll(f"job {job_id}", check)
