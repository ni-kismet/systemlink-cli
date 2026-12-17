"""Profile-bound destination feed and package queries for migration reconciliation."""

import logging
import time
import uuid
from collections.abc import Mapping
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import requests
from pydantic import model_validator

from slcli.migration.api import REQUEST_TIMEOUT_SECONDS, ApiModel
from slcli.migration.connection import MigrationConnection
from slcli.migration.feeds.client import REQUEST_ID_HEADER

_logger = logging.getLogger(__name__)


class DestinationFeed(ApiModel):
    """A destination feed, limited to the fields reconciliation uses."""

    id: str
    name: str
    description: Optional[str] = None
    platform: str
    workspace: str


class DestinationPackage(ApiModel):
    """A destination package with its name, size, and computed MD5."""

    id: str
    file_name: str
    size: Optional[int] = None
    md5: Optional[str] = None

    @model_validator(mode="before")
    @classmethod
    def _flatten_metadata(cls, data: Any) -> Any:
        """Read size and MD5 from the nested API metadata."""
        if not isinstance(data, Mapping):
            return data
        metadata = data.get("metadata") or {}
        if not isinstance(metadata, Mapping):
            return data
        attributes = metadata.get("attributes") or {}
        if not isinstance(attributes, Mapping):
            attributes = {}
        md5 = attributes.get("MD5sum") or attributes.get("MD5Sum") or data.get("md5")
        normalized_md5 = str(md5).strip().lower() if md5 else None
        return {
            **data,
            "size": data.get("size", metadata.get("size")),
            "md5": normalized_md5 or None,
        }


class _FeedList(ApiModel):
    feeds: List[DestinationFeed]


class _PackageList(ApiModel):
    packages: List[DestinationPackage]


class DestinationFeedClient:
    """List destination feeds and packages using one profile-bound connection.

    Each request sends a distinct ``X-Request-Id`` and logs it for correlation
    with destination service logs. This client deliberately exposes only GETs.
    """

    def __init__(
        self,
        connection: MigrationConnection,
        session: Optional[requests.Session] = None,
    ) -> None:
        """Initialize a destination feed query client.

        Args:
            connection: Profile-bound connection to the destination.
            session: Session for every request; a profile-bound session when None.
        """
        self._base_url = f"{connection.base_url.rstrip('/')}/nifeed/v1"
        self._session = session or connection.create_session()

    def list_feeds(self, workspace_id: Optional[str]) -> List[DestinationFeed]:
        """Return every visible feed, optionally filtered to one workspace."""
        params = {"workspace": workspace_id} if workspace_id is not None else {}
        return _FeedList.model_validate(self._get("/feeds", params)).feeds

    def list_packages(self, feed_id: str) -> List[DestinationPackage]:
        """Return every package in a feed, including its content metadata."""
        path = f"/feeds/{quote(feed_id, safe='')}/packages"
        return _PackageList.model_validate(self._get(path, {}, feed_id)).packages

    def _get(self, path: str, params: Dict[str, str], feed_id: Optional[str] = None) -> Any:
        request_id = str(uuid.uuid4())
        started = time.monotonic()
        try:
            response = self._session.get(
                f"{self._base_url}{path}",
                params=params,
                headers={REQUEST_ID_HEADER: request_id},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except requests.RequestException as exc:
            _logger.error(
                "Destination request failed: GET %s feed=%s error=%s request_id=%s",
                path,
                feed_id,
                type(exc).__name__,
                request_id,
            )
            raise
        elapsed = time.monotonic() - started
        if not response.ok:
            _logger.error(
                "Destination request failed: GET %s feed=%s status=%d request_id=%s",
                path,
                feed_id,
                response.status_code,
                request_id,
            )
            response.raise_for_status()
        _logger.debug(
            "Destination request: GET %s status=%d elapsed=%.2fs request_id=%s",
            path,
            response.status_code,
            elapsed,
            request_id,
        )
        return response.json()
