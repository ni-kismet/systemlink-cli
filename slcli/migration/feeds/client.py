"""Profile-bound SystemLink Server feed queries for migration discovery."""

import logging
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Dict, List, Mapping, Optional
from urllib.parse import quote

import requests
from pydantic import model_validator

from slcli.migration.api import REQUEST_TIMEOUT_SECONDS, ApiModel
from slcli.migration.connection import MigrationConnection
from slcli.migration.feeds.models import DiscoveredPackage
from slcli.migration.streaming import CHUNK_SIZE, FileContent, content_length

_logger = logging.getLogger(__name__)
REQUEST_ID_HEADER = "X-Request-Id"
SOURCE_MISSING = "source_missing"
UNKNOWN_LENGTH = "unknown_length"


class SourcePackageError(Exception):
    """A source package download that failed.

    Attributes:
        error_type: ``source_missing``, ``unknown_length``, or the HTTP or
            connection error name.
        terminal: Whether retrying the download cannot succeed without operator action.
        request_id: The ``X-Request-Id`` sent with the download.
    """

    def __init__(self, error_type: str, terminal: bool, request_id: str) -> None:
        """Initialize a source package download failure."""
        super().__init__(f"{error_type} (request_id={request_id})")
        self.error_type = error_type
        self.terminal = terminal
        self.request_id = request_id


class SourceFeed(ApiModel):
    """An SLS feed, limited to the fields discovery uses."""

    id: str
    name: str
    description: Optional[str] = None
    platform: str
    workspace: Optional[str] = None
    package_sources: List[str] = []
    ready: Optional[bool] = None

    @model_validator(mode="before")
    @classmethod
    def _name_from_feed_name(cls, data: Any) -> Any:
        # SLS returns both name and feedName with the same value; either may be absent.
        if isinstance(data, Mapping) and not data.get("name") and data.get("feedName"):
            return {**data, "name": data["feedName"]}
        return data


class SourcePackageMetadata(ApiModel):
    """The SLS package metadata fields discovery uses."""

    # SLS rejects packages without a file name, so it is always present.
    file_name: str
    size: Optional[int] = None
    attributes: Dict[str, str] = {}


class SourcePackage(ApiModel):
    """An SLS package in a feed."""

    id: str
    file_uri: Optional[str] = None
    metadata: SourcePackageMetadata

    @property
    def md5(self) -> Optional[str]:
        """Return the lowercase MD5 checksum, or None when SLS has none.

        SLS stores the checksum a package claims without recomputing it, and still
        reads the deprecated ``MD5Sum`` key, so either key and any case may appear.
        """
        attributes = self.metadata.attributes
        value = (attributes.get("MD5sum") or attributes.get("MD5Sum") or "").strip()
        return value.lower() or None


class _FeedList(ApiModel):
    feeds: List[SourceFeed] = []


class _PackageList(ApiModel):
    packages: List[SourcePackage] = []


class SourceFeedClient:
    """List SLS feeds and their packages using one profile-bound migration connection.

    Every request sends a new ``X-Request-Id``, which SLS attaches to its own logs,
    so a failure in the migration log can be correlated with the server's log.
    """

    def __init__(
        self,
        connection: MigrationConnection,
        session: Optional[requests.Session] = None,
    ) -> None:
        """Initialize a source feed client.

        Args:
            connection: Profile-bound connection to the SLS repository service.
            session: Session for every request; a profile-bound session when None.
        """
        self._server_url = connection.base_url.rstrip("/")
        self._base_url = f"{self._server_url}/nirepo/v1"
        self._session = session or connection.create_session()

    def list_feeds(self) -> List[SourceFeed]:
        """Return every feed the caller can read, without package references."""
        body = self._get("/feeds", {"omitPackageReferences": "true"})
        return _FeedList.model_validate(body).feeds

    def list_packages(self, feed_id: str) -> List[SourcePackage]:
        """Return every package in a feed, including attributes for the MD5 checksum."""
        body = self._get(
            f"/feeds/{quote(feed_id, safe='')}/packages",
            {"omitFeedReferences": "true"},
            feed_id,
        )
        return _PackageList.model_validate(body).packages

    @contextmanager
    def download_package(self, package: DiscoveredPackage) -> Iterator[FileContent]:
        """Stream one package's content; the download is closed when the context exits.

        The length comes from ``Content-Length``, falling back to the planned size,
        because a streamed multipart upload needs a fixed length.

        Raises:
            SourcePackageError: If the package is missing (terminal), its length is
                unknown (terminal), another 4xx is returned (terminal), or the
                server or connection fails (retryable).
        """
        path = package.download_path or (
            f"/nirepo/v1/files/packages/{quote(package.file_name, safe='')}"
        )
        request_id = str(uuid.uuid4())
        try:
            response = self._session.get(
                f"{self._server_url}{path}",
                headers={REQUEST_ID_HEADER: request_id, "Accept-Encoding": "identity"},
                stream=True,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except requests.RequestException as exc:
            _logger.error(
                "SLS request failed: GET %s package=%s error=%s request_id=%s",
                path,
                package.id,
                type(exc).__name__,
                request_id,
            )
            raise SourcePackageError(type(exc).__name__, False, request_id) from exc
        try:
            if not response.ok:
                _logger.error(
                    "SLS request failed: GET %s package=%s status=%d request_id=%s",
                    path,
                    package.id,
                    response.status_code,
                    request_id,
                )
                status = response.status_code
                if status == 404:
                    raise SourcePackageError(SOURCE_MISSING, True, request_id)
                raise SourcePackageError(f"HTTP{status}", status < 500, request_id)
            length = content_length(response)
            if length is None:
                length = package.size_bytes
            if length is None:
                raise SourcePackageError(UNKNOWN_LENGTH, True, request_id)
            _logger.debug(
                "SLS request: GET %s status=%d package=%s bytes=%d request_id=%s",
                path,
                response.status_code,
                package.id,
                length,
                request_id,
            )
            yield FileContent(chunks=response.iter_content(CHUNK_SIZE), length=length)
        finally:
            response.close()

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
                "SLS request failed: GET %s feed=%s error=%s request_id=%s",
                path,
                feed_id,
                type(exc).__name__,
                request_id,
            )
            raise
        elapsed = time.monotonic() - started
        if not response.ok:
            _logger.error(
                "SLS request failed: GET %s feed=%s status=%d request_id=%s",
                path,
                feed_id,
                response.status_code,
                request_id,
            )
            response.raise_for_status()
        _logger.debug(
            "SLS request: GET %s status=%d elapsed=%.2fs request_id=%s",
            path,
            response.status_code,
            elapsed,
            request_id,
        )
        return response.json()
