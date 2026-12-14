"""Batch-scoped destination reconciliation for file migration.

Files are uploaded under pre-allocated destination IDs, so reconciliation looks
up a batch's IDs to find what this migration already uploaded, for example
before a cancel or crash.
"""

import logging
from dataclasses import dataclass
from typing import Iterable, Mapping, Protocol, Sequence, Tuple

from slcli.migration.annotations import MIGRATION_ID
from slcli.migration.files.client import SourceFile
from slcli.migration.files.models import DiscoveredFile, FileFailure, FileTransfer

_logger = logging.getLogger(__name__)
DESTINATION_ID_CONFLICT = "DestinationIdConflict"


class FileQueries(Protocol):
    """Destination reads needed for file reconciliation."""

    def query_files_by_ids(self, ids: Sequence[str]) -> Iterable[SourceFile]:
        """Return metadata for the requested destination file IDs."""
        ...


@dataclass(frozen=True)
class FileReconciliation:
    """A batch split by what is already at its destination IDs.

    Attributes:
        to_migrate: Files whose destination ID is free.
        already_migrated: Files this migration uploaded earlier.
        failures: Files whose destination ID is taken by another resource.
    """

    to_migrate: Tuple[DiscoveredFile, ...]
    already_migrated: Tuple[DiscoveredFile, ...] = ()
    failures: Tuple[FileFailure, ...] = ()


def reconcile_files(
    destination: FileQueries,
    files: Sequence[DiscoveredFile],
    source_to_destination_id_map: Mapping[str, str],
    migration_id: str,
) -> FileReconciliation:
    """Skip files this migration already uploaded and fail files whose ID is taken."""
    existing = {
        file.id: file
        for file in destination.query_files_by_ids(
            [source_to_destination_id_map[file.id] for file in files]
        )
    }
    to_migrate = []
    already_migrated = []
    failures = []
    for file in files:
        found = existing.get(source_to_destination_id_map[file.id])
        if found is None:
            to_migrate.append(file)
        elif _uploaded_by(found, migration_id):
            already_migrated.append(file)
        else:
            _logger.warning("Cannot reconcile file %s: destination ID conflict", file.id)
            failures.append(
                FileFailure(
                    id=file.id, workspace=file.workspace, error_type=DESTINATION_ID_CONFLICT
                )
            )
    return FileReconciliation(
        to_migrate=tuple(to_migrate),
        already_migrated=tuple(already_migrated),
        failures=tuple(failures),
    )


def merge_reconciliation(
    transfer: FileTransfer, reconciliation: FileReconciliation
) -> FileTransfer:
    """Add a batch's reconciled files to the outcome of transferring the rest of it."""
    return FileTransfer(
        transferred=transfer.transferred,
        already_present=len(reconciliation.already_migrated),
        failures=reconciliation.failures + transfer.failures,
    )


def _uploaded_by(existing: SourceFile, migration_id: str) -> bool:
    # Planning allocated this destination ID while it was free, so a file found there
    # is almost certainly this migration's interrupted upload. Checking the migration
    # ID is a conservative guard against very unlikely ID collisions with files that
    # other migrations or other clients created after planning.
    return existing.properties.get(MIGRATION_ID) == migration_id
