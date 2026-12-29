"""Plan discovered files: reconcile them globally, then pre-allocate destination IDs."""

import logging
import secrets
from datetime import datetime, timezone
from typing import Dict, Iterable, Protocol, Sequence, Set

from slcli.migration.files.client import SourceFile
from slcli.migration.files.models import FileDiscovery
from slcli.migration.global_reconciliation import (
    ReconciliationScope,
    previously_migrated,
    source_id,
    split,
)

_logger = logging.getLogger(__name__)
_OBJECT_ID_BYTES = 12
_ID_CHECK_ATTEMPTS = 5
_NEVER = datetime.min.replace(tzinfo=timezone.utc)


class PlanningQueries(Protocol):
    """Destination reads needed to plan files."""

    def query_files_migrated_from(
        self, source_hostname: str, workspace_id: str
    ) -> Iterable[SourceFile]:
        """Return the files in one workspace that were migrated from a source server."""
        ...

    def query_generated_ids_in_use(self, ids: Sequence[str]) -> Set[str]:
        """Return which freshly generated file IDs already exist on the server."""
        ...


def plan_files(
    destination: PlanningQueries, discovery: FileDiscovery, scope: ReconciliationScope
) -> FileDiscovery:
    """Leave out files earlier migrations transferred, then plan every file's destination ID.

    Previously migrated files keep their existing destination IDs so resources
    that link to them resolve; the rest get unused pre-allocated IDs.
    """
    existing_ids = _newest_by_source_id(
        previously_migrated(discovery.files, scope, destination.query_files_migrated_from)
    )
    files, migrated = split(discovery.files, existing_ids)
    return discovery.model_copy(
        update={
            "files": files,
            "previously_migrated": migrated,
            "source_to_destination_id_map": {
                **existing_ids,
                **_generate_file_id_mappings((file.id for file in files), destination),
            },
        }
    )


def _newest_by_source_id(files: Iterable[SourceFile]) -> Dict[str, str]:
    """Map source IDs to destination file IDs, using the newest of duplicate copies."""
    ordered = sorted(files, key=lambda file: file.created or _NEVER)
    newest = {source_id(file): file.id for file in ordered}
    if len(ordered) > len(newest):
        _logger.warning(
            "%d previously migrated files have more than one destination copy; "
            "links will use the newest copy",
            len(ordered) - len(newest),
        )
    return newest


def _generate_file_id_mappings(
    source_ids: Iterable[str], destination: PlanningQueries
) -> Dict[str, str]:
    """Map each SLS file ID to a new, unique ID suitable for the destination file ingestion service.

    Generated IDs are unique, 24-character hex strings (Mongo ObjectIds are 12-byte BSON).
    Generated IDs that already exist on the destination are regenerated.
    """
    taken: Set[str] = set(source_ids)
    mapping: Dict[str, str] = {}
    for file_id in sorted(taken):
        mapping[file_id] = _new_id(taken)
    for _ in range(_ID_CHECK_ATTEMPTS):
        in_use = destination.query_generated_ids_in_use(list(mapping.values()))
        conflicts = [file_id for file_id, new_id in mapping.items() if new_id in in_use]
        if not conflicts:
            return mapping
        for file_id in conflicts:
            mapping[file_id] = _new_id(taken)
    raise ValueError("Could not generate destination file IDs that are unused on the destination")


def _new_id(taken: Set[str]) -> str:
    while True:
        new_id = secrets.token_hex(_OBJECT_ID_BYTES)
        # Since file IDs are 12 bytes rather than 16 (like typical GUIDs), collisions are
        # more likely. To be safe, we check for collisions and retry generation as needed.
        if new_id not in taken:
            break
    taken.add(new_id)
    return new_id
