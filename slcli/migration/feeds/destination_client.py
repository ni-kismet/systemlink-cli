"""Profile-bound destination feed service reads and writes for migration."""

import logging
import time
import uuid
from collections.abc import Mapping
from contextlib import AbstractContextManager
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import quote

import requests
from prefect.concurrency.sync import concurrency
from pydantic import model_validator

from slcli.migration.api import REQUEST_TIMEOUT_SECONDS, ApiModel
from slcli.migration.connection import MigrationConnection
from slcli.migration.feeds.client import REQUEST_ID_HEADER
from slcli.migration.limits import FEED_UPLOAD_CONCURRENCY_LIMIT
from slcli.migration.streaming import FileContent, multipart_body

_logger = logging.getLogger(__name__)


class FeedApiError(Exception):
    """A destination feed service write that failed.

    Attributes:
        status: HTTP status, or None when no response was received.
        error_name: The service's ``error.name``, the HTTP status text, or the
            connection error name when no response was received.
        request_id: The ``X-Request-Id`` sent with the request.
    """

    def __init__(self, status: Optional[int], error_name: str, request_id: str) -> None:
        """Initialize a destination write failure."""
        super().__init__(f"status={status} error={error_name} request_id={request_id}")
        self.status = status
        self.error_name = error_name
        self.request_id = request_id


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
    """Read and write destination feeds and packages using one profile-bound connection.

    Each request sends a distinct ``X-Request-Id`` and logs it for correlation
    with destination service logs. Writes use a session that never replays
    ambiguous failures.
    """

    def __init__(
        self,
        connection: MigrationConnection,
        session: Optional[requests.Session] = None,
        write_session: Optional[requests.Session] = None,
    ) -> None:
        """Initialize a destination feed client.

        Args:
            connection: Profile-bound connection to the destination.
            session: Session for reads; a profile-bound session when None.
            write_session: Session for writes; a profile-bound write session when None.
        """
        self._connection = connection
        self._base_url = f"{connection.base_url.rstrip('/')}/nifeed/v1"
        self._session = session or connection.create_session()
        self._write_session = write_session
        self._upload_session = write_session

    def create_feed(
        self,
        name: str,
        description: Optional[str],
        platform: str,
        workspace_id: str,
    ) -> DestinationFeed:
        """Create a feed in a workspace.

        Raises:
            ValueError: If the profile is readonly.
            FeedApiError: If the request fails or does not return 201.
        """
        body: Dict[str, Any] = {"name": name, "platform": platform, "workspace": workspace_id}
        if description:
            body["description"] = description
        response = self._post("/feeds", 201, json=body)
        return DestinationFeed.model_validate(response.json())

    def upload_package(
        self,
        feed_id: str,
        file_name: str,
        open_content: Callable[[], AbstractContextManager[FileContent]],
    ) -> DestinationPackage:
        """Stream one package into a feed without overwriting an existing one.

        An upload slot is taken before ``open_content`` opens the source download,
        so a download never waits idle for a slot and memory stays bounded by the
        slot count times the chunk size. HTTP status retries are left to apply,
        which reconciles the package and opens a fresh download for each retry.

        Args:
            feed_id: Destination feed ID.
            file_name: Bare package file name.
            open_content: Opens the streamed source content; called once per upload.

        Raises:
            ValueError: If the profile is readonly.
            FeedApiError: If the request fails or does not return 200.
        """
        path = f"/feeds/{quote(feed_id, safe='')}/packages"
        boundary = uuid.uuid4().hex
        with concurrency(
            FEED_UPLOAD_CONCURRENCY_LIMIT,
            occupy=1,
            strict=True,
            raise_on_lease_renewal_failure=False,
        ):
            with open_content() as content:
                response = self._post(
                    path,
                    200,
                    streaming=True,
                    params={"shouldOverwrite": "false"},
                    data=multipart_body(boundary, {}, file_name, content, field_name="package"),
                    headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                )
        return DestinationPackage.model_validate(response.json())

    def list_feeds(self, workspace_id: Optional[str]) -> List[DestinationFeed]:
        """Return every visible feed, optionally filtered to one workspace."""
        params = {"workspace": workspace_id} if workspace_id is not None else {}
        return _FeedList.model_validate(self._get("/feeds", params)).feeds

    def list_packages(self, feed_id: str) -> List[DestinationPackage]:
        """Return every package in a feed, including its content metadata."""
        path = f"/feeds/{quote(feed_id, safe='')}/packages"
        return _PackageList.model_validate(self._get(path, {}, feed_id)).packages

    def _post(
        self,
        path: str,
        expected_status: int,
        headers: Optional[Dict[str, str]] = None,
        streaming: bool = False,
        **kwargs: Any,
    ) -> requests.Response:
        if self._connection.readonly:
            raise ValueError(
                f"Cannot write feeds: profile '{self._connection.profile_name}' "
                "is in readonly mode"
            )
        if streaming:
            if self._upload_session is None:
                self._upload_session = self._connection.create_write_session(retry_status=False)
            session = self._upload_session
        else:
            if self._write_session is None:
                self._write_session = self._connection.create_write_session()
            session = self._write_session
        request_id = str(uuid.uuid4())
        started = time.monotonic()
        try:
            response = session.post(
                f"{self._base_url}{path}",
                headers={**(headers or {}), REQUEST_ID_HEADER: request_id},
                timeout=REQUEST_TIMEOUT_SECONDS,
                **kwargs,
            )
        except requests.RequestException as exc:
            _logger.warning(
                "Destination request failed: POST %s error=%s elapsed=%.2fs request_id=%s",
                path,
                type(exc).__name__,
                time.monotonic() - started,
                request_id,
            )
            raise FeedApiError(None, type(exc).__name__, request_id) from exc
        elapsed = time.monotonic() - started
        _logger.info(
            "Destination request: POST %s status=%d elapsed=%.2fs request_id=%s",
            path,
            response.status_code,
            elapsed,
            request_id,
        )
        if response.status_code != expected_status:
            raise FeedApiError(response.status_code, _error_name(response), request_id)
        return response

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


def _error_name(response: requests.Response) -> str:
    """Return the service's ``error.name``, or the HTTP reason when the body has none."""
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, Mapping):
        error = body.get("error")
        if isinstance(error, Mapping) and isinstance(error.get("name"), str):
            return str(error["name"])
    return response.reason or f"HTTP{response.status_code}"
