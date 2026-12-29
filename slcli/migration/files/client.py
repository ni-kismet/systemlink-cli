"""Profile-bound file queries, downloads, and uploads for migration."""

import json
import re
import uuid
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple, Union
from urllib.parse import quote, urlsplit

import requests
from pydantic import AwareDatetime
from urllib3.fields import RequestField

from slcli.migration.annotations import SOURCE_HOSTNAME
from slcli.migration.api import REQUEST_TIMEOUT_SECONDS, ApiModel
from slcli.migration.connection import MigrationConnection

PAGE_SIZE = 1000
PAGE_QUERY_WORKERS = 4
ID_QUERY_SIZE = 100
CHUNK_SIZE = 1024 * 1024


class SourceFile(ApiModel):
    """An SLS file. Its name is stored in the ``Name`` property."""

    id: str
    properties: Dict[str, Any] = {}
    size: Optional[int] = None
    size64: Optional[int] = None
    created: Optional[AwareDatetime] = None

    @property
    def name(self) -> Optional[str]:
        """The file name, or None when the server did not provide one."""
        value = self.properties.get("Name")
        return value if isinstance(value, str) and value else None

    @property
    def size_bytes(self) -> Optional[int]:
        """The file size in bytes, preferring the 64-bit field."""
        # size == -1 means the file is larger than a 32-bit value can hold.
        if self.size64 is not None and self.size64 >= 0:
            return self.size64
        if self.size is not None and self.size >= 0:
            return self.size
        return None


class _FilePage(ApiModel):
    available_files: List[SourceFile] = []
    total_count: Optional[int] = None


class _UploadResponse(ApiModel):
    uri: str


@dataclass(frozen=True)
class FileContent:
    """Streamed file bytes and their length, when the server reported it."""

    chunks: Iterable[bytes]
    length: Optional[int] = None


class _SizedBody:
    """An iterable request body whose length lets requests send Content-Length."""

    def __init__(self, parts: Iterable[bytes], length: int) -> None:
        self._parts = parts
        self._length = length

    def __iter__(self) -> Iterator[bytes]:
        return iter(self._parts)

    def __len__(self) -> int:
        return self._length


def _multipart_body(
    boundary: str, fields: Mapping[str, str], filename: str, content: FileContent
) -> Union[_SizedBody, Iterator[bytes]]:
    """Stream form fields followed by the file part, without buffering the file."""
    preamble = b""
    for name, value in fields.items():
        field = RequestField(name=name, data=value)
        field.make_multipart()
        preamble += f"--{boundary}\r\n{field.render_headers()}{value}\r\n".encode("utf-8")
    file_field = RequestField(name="file", data=b"", filename=filename)
    file_field.make_multipart(content_type="application/octet-stream")
    preamble += f"--{boundary}\r\n{file_field.render_headers()}".encode("utf-8")
    epilogue = f"\r\n--{boundary}--\r\n".encode("utf-8")

    def parts() -> Iterator[bytes]:
        yield preamble
        yield from content.chunks
        yield epilogue

    if content.length is None:
        return parts()
    return _SizedBody(parts(), len(preamble) + content.length + len(epilogue))


class FilesClient:
    """Query, download, and upload files using one profile-bound migration connection."""

    def __init__(
        self,
        connection: MigrationConnection,
        session: Optional[requests.Session] = None,
    ) -> None:
        """Initialize a file client.

        Args:
            connection: Profile-bound connection to the file service.
            session: Session for every request; a profile-bound session when None.
        """
        self._connection = connection
        self._base_url = f"{connection.base_url}/nifile/v1/service-groups/Default"
        self._session = session or connection.create_session(
            ("nifile/v1/service-groups/Default/query-files",)
        )

    @contextmanager
    def download_file(self, file_id: str) -> Iterator[FileContent]:
        """Stream one file's bytes; the download is closed when the context exits."""
        response = self._session.get(
            f"{self._base_url}/files/{quote(file_id, safe='')}/data",
            headers={"Accept-Encoding": "identity"},
            stream=True,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        try:
            response.raise_for_status()
            yield FileContent(
                chunks=response.iter_content(CHUNK_SIZE),
                length=_content_length(response),
            )
        finally:
            response.close()

    def upload_file(
        self,
        file_id: str,
        workspace_id: str,
        filename: str,
        properties: Mapping[str, Any],
        content: FileContent,
    ) -> str:
        """Upload a file into a workspace, requesting a caller-assigned ID.

        Args:
            file_id: 24-character hex ID requested for the uploaded file.
            workspace_id: Workspace that will own the file.
            filename: Name of the uploaded file part.
            properties: File properties to store as metadata.
            content: The file bytes to upload.

        Returns:
            The ID the server assigned, which may differ from ``file_id``.

        Raises:
           ValueError: If the profile is readonly or the response URI is not a file
               resource with a 24-hex ID.
        """
        if self._connection.readonly:
            raise ValueError(
                f"Cannot upload a file: profile '{self._connection.profile_name}' "
                "is in readonly mode"
            )
        boundary = uuid.uuid4().hex
        fields = {"id": file_id, "metadata": json.dumps(dict(properties))}
        # Only the query-files route permits replaying POST requests; streamed uploads do not.
        response = self._session.post(
            f"{self._base_url}/upload-files",
            params={"workspace": workspace_id},
            data=_multipart_body(boundary, fields, filename, content),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        uri = _UploadResponse.model_validate(response.json()).uri
        path = urlsplit(uri).path
        match = re.fullmatch(r"/nifile/v1/service-groups/Default/files/([0-9a-fA-F]{24})/?", path)
        if match is None:
            raise ValueError(f"Upload response URI '{uri}' does not contain a valid file ID")
        return match.group(1)

    def query_files(self, workspace_id: str) -> Iterator[SourceFile]:
        """Yield every file in one workspace."""
        return self._query_workspace(workspace_id, {})

    def query_files_migrated_from(
        self, source_hostname: str, workspace_id: str
    ) -> Iterator[SourceFile]:
        """Yield the files in one workspace that were migrated from a source server."""
        properties_query = {"key": SOURCE_HOSTNAME, "operation": "EQUAL", "value": source_hostname}
        return self._query_workspace(workspace_id, {"propertiesQuery": [properties_query]})

    def _query_workspace(self, workspace_id: str, query: Dict[str, Any]) -> Iterator[SourceFile]:
        """Yield the files in one workspace that match a query, paging with skip/take.

        The server caps ``take`` at ``PAGE_SIZE`` and returns no continuation token.
        Deep skip offsets are slow on some servers, so once the first page reports
        ``totalCount`` the remaining pages are fetched in parallel and yielded in order.
        Without ``totalCount``, pages are fetched one at a time until a short page.
        """
        first_page = self._query_page(workspace_id, query, 0, PAGE_SIZE)
        yield from first_page.available_files
        if len(first_page.available_files) < PAGE_SIZE:
            return
        if first_page.total_count is None:
            yield from self._query_pages_until_short(workspace_id, query)
        else:
            yield from self._query_pages_in_parallel(
                workspace_id, query, _remaining_page_bounds(first_page.total_count)
            )

    def _query_pages_in_parallel(
        self, workspace_id: str, query: Dict[str, Any], page_bounds: List[Tuple[int, int]]
    ) -> Iterator[SourceFile]:
        with ThreadPoolExecutor(max_workers=PAGE_QUERY_WORKERS) as executor:
            pages = executor.map(
                lambda bounds: self._query_page(workspace_id, query, *bounds), page_bounds
            )
            for page in pages:
                yield from page.available_files

    def _query_pages_until_short(
        self, workspace_id: str, query: Dict[str, Any]
    ) -> Iterator[SourceFile]:
        skip = PAGE_SIZE
        while True:
            page = self._query_page(workspace_id, query, skip, PAGE_SIZE)
            yield from page.available_files
            if len(page.available_files) < PAGE_SIZE:
                return
            skip += PAGE_SIZE

    def _query_page(
        self, workspace_id: str, query: Dict[str, Any], skip: int, take: int
    ) -> "_FilePage":
        params: Dict[str, Any] = {"skip": skip, "take": take, "workspace": workspace_id}
        response = self._session.post(
            f"{self._base_url}/query-files",
            params=params,
            json=query,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        return _FilePage.model_validate(response.json())

    def query_files_by_ids(self, ids: Sequence[str]) -> Iterator[SourceFile]:
        """Yield metadata for the requested file IDs, in bounded chunks."""
        for start in range(0, len(ids), ID_QUERY_SIZE):
            chunk = list(ids[start : start + ID_QUERY_SIZE])
            response = self._session.post(
                f"{self._base_url}/query-files",
                params={"take": len(chunk)},
                json={"idsQuery": {"operation": "EQUAL", "ids": chunk}},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            page = _FilePage.model_validate(response.json())
            yield from (file for file in page.available_files if file.id in chunk)

    def query_existing_ids(self, ids: Sequence[str]) -> Set[str]:
        """Return which of the given file IDs exist on the server, in any workspace.

        IDs are looked up in chunks of ``ID_QUERY_SIZE`` so each request stays bounded.
        """
        return {file.id for file in self.query_files_by_ids(ids)}


def _remaining_page_bounds(total_count: int) -> List[Tuple[int, int]]:
    """Return the (skip, take) of every page after the first.

    Some servers stall when a page extends past ``totalCount``, so the last take is clamped.
    """
    return [
        (skip, min(PAGE_SIZE, total_count - skip))
        for skip in range(PAGE_SIZE, total_count, PAGE_SIZE)
    ]


def _content_length(response: requests.Response) -> Optional[int]:
    """Return the length of the bytes iter_content yields, when known."""
    # iter_content decodes compressed bodies, so an encoded Content-Length would be wrong.
    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
        return None
    value = response.headers.get("Content-Length", "")
    return int(value) if value.isdigit() else None
