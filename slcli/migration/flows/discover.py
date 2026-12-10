"""Discovery-only migration flow."""

from typing import List, Optional

from prefect import flow

from slcli.migration.auth.report import report_missing_permissions_and_prompt_to_continue
from slcli.migration.auth.requirements import check_permissions_needed_for_discovery
from slcli.migration.connection import resolve_migration_connection
from slcli.migration.files.discovery_task import discover_files_task
from slcli.migration.state import MigrationDiscovery
from slcli.migration.testmonitor.discovery_task import discover_test_monitor_task
from slcli.migration.workspace_task import discover_workspaces_task


@flow(
    name="systemlink-migration-discovery",
    flow_run_name="migration-discovery-{migration_id}",
    persist_result=True,
    result_serializer="json",
)
def discover_flow(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    explicit_workspace_selection: Optional[List[str]],
) -> MigrationDiscovery:
    """Discover source workspaces, then each supported resource type within them.

    Args:
        migration_id: Migration that scopes task cache keys.
        source_profile: Name of the source profile.
        destination_profile: Name of the destination profile, used to plan unused file IDs.
        explicit_workspace_selection: Source workspace names to discover; all workspaces when None.

    Raises:
        WorkspaceMappingError: If a requested workspace does not exist on the source.
    """
    workspaces = discover_workspaces_task(
        migration_id, source_profile, explicit_workspace_selection
    )
    report_missing_permissions_and_prompt_to_continue(
        lambda: check_permissions_needed_for_discovery(
            resolve_migration_connection(source_profile), workspaces, explicit_workspace_selection
        )
    )
    return MigrationDiscovery(
        workspaces=workspaces,
        files=discover_files_task(migration_id, source_profile, destination_profile, workspaces),
        test_monitor=discover_test_monitor_task(migration_id, source_profile, workspaces),
    )
