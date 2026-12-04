"""Discovery-only migration flow."""

from typing import Dict, List, Optional

from prefect import flow

from slcli.migration.assets.discovery_task import discover_assets_task
from slcli.migration.feeds.discovery_task import discover_feeds_task
from slcli.migration.feeds.planning_task import plan_feeds_task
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
    workspace_mappings: Optional[Dict[str, str]],
) -> MigrationDiscovery:
    """Discover source workspaces, then each supported resource type within them.

    Feeds are planned against destination constraints from the persisted
    discovery result, without contacting the destination.

    Args:
        migration_id: Migration that scopes task cache keys.
        source_profile: Name of the source profile.
        destination_profile: Name of the destination profile, used to plan unused file IDs.
        explicit_workspace_selection: Source workspace names to discover; all workspaces when None.
        workspace_mappings: Destination workspace name by source workspace name;
            each workspace maps to the same name when None.

    Raises:
        WorkspaceMappingError: If a requested workspace does not exist on the source.
    """
    workspaces = discover_workspaces_task(
        migration_id, source_profile, explicit_workspace_selection
    )
    feeds = discover_feeds_task(migration_id, source_profile, workspaces, workspace_mappings)
    return MigrationDiscovery(
        workspaces=workspaces,
        files=discover_files_task(migration_id, source_profile, destination_profile, workspaces),
        test_monitor=discover_test_monitor_task(migration_id, source_profile, workspaces),
        feeds=plan_feeds_task(migration_id, feeds),
        assets=discover_assets_task(migration_id, source_profile, workspaces),
    )
