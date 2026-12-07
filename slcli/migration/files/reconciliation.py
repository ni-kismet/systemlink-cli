"""Batch-scoped destination reconciliation for file migration."""

import logging
from dataclasses import dataclass
from typing import Iterable, Mapping, Protocol, Sequence, Tuple

from slcli.migration.annotations import MIGRATION_ID, SOURCE_HOSTNAME, SOURCE_ID
from slcli.migration.files.client import SourceFile
from slcli.migration.files.models import DiscoveredFile, FileFailure
from slcli.migration.workspaces import WorkspaceMapping

_logger = logging.getLogger(__name__)


class FileQueries(Protocol):
    """Destination reads needed for file reconciliation."""

    def query_files_by_ids(self, ids: Sequence[str]) -> Iterable[SourceFile]:
        """Return metadata for the requested destination file IDs."""
        ...


@dataclass(frozen=True)
class FileReconciliation:
    """Files still to transfer, accepted files, and destination ID conflicts."""

    pending: Tuple[DiscoveredFile, ...]
    accepted: int
    failures: Tuple[FileFailure, ...]


def reconcile_files(
    destination: FileQueries,
    files: Sequence[DiscoveredFile],
    source_to_destination_id_map: Mapping[str, str],
    mapping: WorkspaceMapping,
    migration_id: str,
    source_hostname: str,
) -> FileReconciliation:
    """Accept owned destination IDs and exclude conflicting IDs from transfer."""
    expected_ids = [source_to_destination_id_map[file.id] for file in files]
    existing_by_id = {file.id: file for file in destination.query_files_by_ids(expected_ids)}
    pending = []
    accepted = 0
    failures = []
    for file in files:
        destination_id = source_to_destination_id_map[file.id]
        existing = existing_by_id.get(destination_id)
        if existing is None:
            pending.append(file)
        elif matches_migration_file(
            existing,
            file,
            destination_id,
            mapping.workspace(file.workspace).destination_id,
            migration_id,
            source_hostname,
        ):
            accepted += 1
        else:
            _logger.warning("Cannot reconcile file %s: destination ID conflict", file.id)
            failures.append(
                FileFailure(
                    id=file.id, workspace=file.workspace, error_type="DestinationIdConflict"
                )
            )
    return FileReconciliation(pending=tuple(pending), accepted=accepted, failures=tuple(failures))


def matches_migration_file(
    existing: SourceFile,
    source_file: DiscoveredFile,
    destination_id: str,
    workspace_id: str,
    migration_id: str,
    source_hostname: str,
) -> bool:
    """Return whether a destination file is the exact file owned by this migration."""
    return (
        existing.id == destination_id
        and existing.workspace == workspace_id
        and existing.properties.get(SOURCE_ID) == source_file.id
        and existing.properties.get(SOURCE_HOSTNAME) == source_hostname
        and existing.properties.get(MIGRATION_ID) == migration_id
    )
