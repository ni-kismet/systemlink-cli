"""Read-only flow that diffs the source with what migrations wrote to the destination."""

from datetime import datetime
from typing import Dict, Optional, Sequence, Tuple

from prefect import flow

from slcli.migration.auth.requirements import check_permissions_needed_for_discovery
from slcli.migration.connection import MigrationConnection, resolve_migration_connection
from slcli.migration.diff import MigrationDiff, ResourceDiff, UnreadableSource
from slcli.migration.files.diff_task import diff_files_task
from slcli.migration.files.discovery_task import discover_files_task
from slcli.migration.interrupt import raise_if_interrupted
from slcli.migration.testmonitor.diff_task import diff_test_monitor_task
from slcli.migration.testmonitor.discovery_task import discover_test_monitor_task
from slcli.migration.workspace_task import (
    discover_workspaces_task,
    find_destination_workspaces_task,
)
from slcli.migration.workspaces import DiscoveredWorkspaces

_COMPARED_RESOURCES = {
    ("file:Query", "*"): "files",
    ("testmonitor:Query", "Product"): "products",
    ("testmonitor:Query", "Result"): "results",
}
"""Compared resources by the action and resource that permit querying them."""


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
    source = resolve_migration_connection(source_profile)
    unreadable_source = find_unreadable_source(source, workspaces)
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
    resources = (files, test_monitor.products, test_monitor.results)
    return MigrationDiff(
        source_hostname=source.hostname,
        files=files,
        products=test_monitor.products,
        results=test_monitor.results,
        migration_started_at=migration_start_times(resources),
        unreadable_source=unreadable_source,
    )


def find_unreadable_source(
    source: MigrationConnection, workspaces: DiscoveredWorkspaces
) -> Tuple[UnreadableSource, ...]:
    """Return the compared resources that the source profile has no permission to query.

    Queries return no items, not an error, for a workspace the profile cannot read, so
    only its permissions tell an unreadable workspace from an empty one.
    """
    report = check_permissions_needed_for_discovery(source, workspaces, list(workspaces.selected))
    return tuple(
        UnreadableSource(
            resource=_COMPARED_RESOURCES[(missing.action, missing.resource)],
            workspace=missing.workspace or None,
        )
        for missing in report.missing
        if (missing.action, missing.resource) in _COMPARED_RESOURCES
    )


def migration_start_times(resources: Sequence[ResourceDiff]) -> Dict[str, datetime]:
    """Return when each migration that created copies started: its earliest annotated write."""
    started: Dict[str, datetime] = {}
    for resource in resources:
        for migration, copies in resource.migrations.items():
            known = started.get(migration)
            if copies.started_at and (known is None or copies.started_at < known):
                started[migration] = copies.started_at
    return started
