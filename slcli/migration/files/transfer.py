"""Transfer discovered files to their mapped destination workspaces in batches."""

import logging
import time
from contextlib import AbstractContextManager
from typing import Any, List, Mapping, Protocol, Sequence

import requests
from urllib3.exceptions import InvalidHeader
from urllib3.util.retry import Retry

from slcli.migration.annotations import MIGRATION_ID, SOURCE_HOSTNAME, SOURCE_ID
from slcli.migration.files.client import FileContent
from slcli.migration.files.models import DiscoveredFile, FileDiscovery, FileFailure, FileTransfer
from slcli.migration.flows.batching import partition_by_weight
from slcli.migration.workspaces import WorkspaceMapping

_logger = logging.getLogger(__name__)
UPLOAD_ATTEMPTS = 6
UPLOAD_BACKOFF_SECONDS = 2.0
UPLOAD_MAX_DELAY_SECONDS = 60.0
_sleep = time.sleep
DEFAULT_FILE_BATCH_BYTES = 256 * 1024 * 1024  # 256 MB


class FileSource(Protocol):
    """Downloads required by file transfer."""

    def download_file(self, file_id: str) -> AbstractContextManager[FileContent]:
        """Stream one source file."""
        ...


class FileDestination(Protocol):
    """Uploads required by file transfer."""

    def upload_file(
        self,
        file_id: str,
        workspace_id: str,
        filename: str,
        properties: Mapping[str, Any],
        content: FileContent,
    ) -> str:
        """Upload one file requesting an ID, and return the ID the server assigned."""
        ...


def split_into_batches(
    discovery: FileDiscovery,
    max_bytes: int = DEFAULT_FILE_BATCH_BYTES,
) -> List[List[DiscoveredFile]]:
    """Split files into batches of at most ``max_bytes``.

    A file larger than ``max_bytes`` forms a batch of its own.
    """
    return partition_by_weight(
        discovery.files,
        max_bytes,
        lambda file: file.size_bytes or 0,
    )


def transfer_batch(
    source: FileSource,
    destination: FileDestination,
    batch: Sequence[DiscoveredFile],
    source_to_destination_id_map: Mapping[str, str],
    workspace_mapping: WorkspaceMapping,
    migration_id: str,
    source_hostname: str,
) -> FileTransfer:
    """Upload one batch of files, each to the workspace mapped from its source workspace.

    The batch holds only files that reconciliation left to migrate.
    A failed upload is retried with backoff. A file that still fails is recorded without
    stopping the others.

    Args:
        source: Downloads from the source server.
        destination: Uploads to the destination server.
        batch: Files to transfer.
        source_to_destination_id_map: Pre-allocated destination IDs keyed by source file ID.
        workspace_mapping: Maps each file's source workspace to its destination workspace.
        migration_id: Logical identity of this migration.
        source_hostname: Hostname used to annotate the migrated file.
    """
    failures: List[FileFailure] = []
    transferred = 0
    for file in batch:
        file_id = source_to_destination_id_map[file.id]
        destination_workspace_id = workspace_mapping.workspace(file.workspace).destination_id
        properties = {
            **file.properties,
            SOURCE_ID: file.id,
            SOURCE_HOSTNAME: source_hostname,
            MIGRATION_ID: migration_id,
        }
        try:
            actual_id = _upload_with_retry(
                source, destination, file, file_id, destination_workspace_id, properties
            )
            if actual_id != file_id:
                raise ValueError(f"Server assigned {actual_id} instead of {file_id}")
            transferred += 1
            _logger.info("File %s transferred as %s", file.id, actual_id)
        except Exception as exc:
            _logger.warning(
                "File %s in workspace %s could not be transferred: %s: %s",
                file.id,
                file.workspace,
                type(exc).__name__,
                exc,
            )
            failures.append(
                FileFailure(id=file.id, workspace=file.workspace, error_type=type(exc).__name__)
            )
    return FileTransfer(
        transferred=transferred,
        failures=tuple(failures),
    )


def _upload_with_retry(
    source: FileSource,
    destination: FileDestination,
    file: DiscoveredFile,
    requested_id: str,
    workspace_id: str,
    properties: Mapping[str, Any],
) -> str:
    """Upload with a fresh download per attempt, backing off between attempts.

    Backoff gives an overloaded or restarting destination time to recover. The
    server's ``Retry-After`` delay is honored when present. A replay cannot
    duplicate a file because the requested ID is fixed.
    """
    for attempt in range(1, UPLOAD_ATTEMPTS + 1):
        try:
            with source.download_file(file.id) as content:
                return destination.upload_file(
                    requested_id,
                    workspace_id,
                    file.name or file.id,
                    properties,
                    content,
                )
        except Exception as exc:
            _logger.warning(
                "File %s in workspace %s failed to transfer (attempt %d of %d): %s: %s%s",
                file.id,
                file.workspace,
                attempt,
                UPLOAD_ATTEMPTS,
                type(exc).__name__,
                exc,
                _response_detail(exc),
            )
            if attempt == UPLOAD_ATTEMPTS:
                raise
            _sleep(_retry_delay(exc, attempt))
    raise AssertionError("unreachable")


def _response_detail(exc: Exception) -> str:
    """Return the start of an HTTP error's response body for diagnostics."""
    if isinstance(exc, requests.HTTPError) and exc.response is not None and exc.response.text:
        return f" ({exc.response.text[:300]})"
    return ""


def _retry_delay(exc: Exception, attempt: int) -> float:
    """Return the server's Retry-After delay, or capped exponential backoff."""
    response = exc.response if isinstance(exc, requests.HTTPError) else None
    retry_after = response.headers.get("Retry-After") if response is not None else None
    if retry_after:
        try:
            return Retry().parse_retry_after(retry_after)
        except InvalidHeader:
            pass
    return min(UPLOAD_BACKOFF_SECONDS * 2 ** (attempt - 1), UPLOAD_MAX_DELAY_SECONDS)
