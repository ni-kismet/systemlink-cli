"""File discovery and workspace assignment policy."""

import logging
from collections import Counter
from typing import Iterable, List, Protocol

from slcli.migration.files.client import SourceFile
from slcli.migration.files.models import DiscoveredFile, FileDiscovery
from slcli.migration.progress import discovery_activity, discovery_found
from slcli.migration.testmonitor.models import WorkspaceFailure
from slcli.migration.workspaces import DiscoveredWorkspaces

_logger = logging.getLogger(__name__)


class FilesQuery(Protocol):
    """Queries required by file discovery."""

    def query_files(self, workspace_id: str) -> Iterable[SourceFile]:
        """Return every file in one workspace."""
        ...


def discover_files(client: FilesQuery, workspaces: DiscoveredWorkspaces) -> FileDiscovery:
    """Discover files in the selected workspaces.

    A workspace that fails discovery is logged and contributes no files.

    Args:
        client: File queries for the source server.
        workspaces: Discovered source workspaces.
    """
    sorted_selected = tuple(sorted(workspaces.selected))

    discovery_activity("Scanning source files...")
    files: List[DiscoveredFile] = []
    failures: List[WorkspaceFailure] = []
    for workspace_name in sorted_selected:
        try:
            source_files = list(client.query_files(workspaces.source[workspace_name].id))
            files.extend(
                DiscoveredFile(
                    id=file.id,
                    workspace=workspace_name,
                    name=file.name,
                    size_bytes=file.size_bytes,
                    properties=file.properties,
                )
                for file in source_files
            )
        except Exception as exc:
            _logger.warning(
                "Workspace %s file discovery failed: %s: %s",
                workspace_name,
                type(exc).__name__,
                exc,
            )
            failures.append(
                WorkspaceFailure(workspace=workspace_name, error_type=type(exc).__name__)
            )
            continue
        discovery_found(files=len(files))

    _throw_if_duplicate_ids(files)
    discovery_activity("Planning destination file IDs...")
    return FileDiscovery(
        workspaces=sorted_selected,
        files=tuple(sorted(files, key=lambda item: (item.workspace, item.id))),
        failures=tuple(sorted(failures, key=lambda item: item.workspace)),
    )


def _throw_if_duplicate_ids(file_ids: Iterable[DiscoveredFile]) -> None:
    counts = Counter(file.id for file in file_ids)
    duplicates = [fid for fid, count in counts.items() if count > 1]
    if duplicates:
        raise ValueError(f"Duplicate SLS file IDs found: {', '.join(duplicates)}")
