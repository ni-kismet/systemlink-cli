"""Read-only flow that diffs the source with what migrations wrote to the destination."""

from typing import Dict, Optional

from prefect import flow

from slcli.migration.connection import resolve_migration_connection
from slcli.migration.diff import MigrationDiff
from slcli.migration.files.diff_task import diff_files_task
from slcli.migration.files.discovery_task import discover_files_task
from slcli.migration.interrupt import raise_if_interrupted
from slcli.migration.testmonitor.diff_task import diff_test_monitor_task
from slcli.migration.testmonitor.discovery_task import discover_test_monitor_task
from slcli.migration.workspace_task import (
    discover_workspaces_task,
    find_destination_workspaces_task,
)


@flow(
    name="systemlink-migration-diff",
    flow_run_name="migration-diff-{migration_id}",
    persist_result=True,
    result_serializer="json",
)
def diff_flow(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    workspace_mappings: Optional[Dict[str, str]],
) -> MigrationDiff:
    """Discover the source afresh and diff it with every migration's destination copies.

    Args:
        migration_id: Diff run that scopes task cache keys.
        source_profile: Name of the source profile.
        destination_profile: Name of the destination profile, which is only read.
        workspace_mappings: Source to destination names of the workspaces to diff; all
            workspaces, by name, when None.

    Raises:
        WorkspaceMappingError: If a requested workspace does not exist on the source.
    """
    raise_if_interrupted()
    workspaces = discover_workspaces_task(
        migration_id,
        source_profile,
        list(workspace_mappings) if workspace_mappings is not None else None,
    )
    raise_if_interrupted()
    destination_workspace_ids = find_destination_workspaces_task(
        migration_id, destination_profile, workspaces, workspace_mappings
    )
    raise_if_interrupted()
    discovered_files = discover_files_task(migration_id, source_profile, workspaces)
    raise_if_interrupted()
    files = diff_files_task(
        migration_id,
        source_profile,
        destination_profile,
        discovered_files,
        destination_workspace_ids,
    )
    raise_if_interrupted()
    discovered_test_monitor = discover_test_monitor_task(migration_id, source_profile, workspaces)
    raise_if_interrupted()
    test_monitor = diff_test_monitor_task(
        migration_id,
        source_profile,
        destination_profile,
        discovered_test_monitor,
        destination_workspace_ids,
    )
    raise_if_interrupted()
    return MigrationDiff(
        source_hostname=resolve_migration_connection(source_profile).hostname,
        files=files,
        products=test_monitor.products,
        results=test_monitor.results,
    )
