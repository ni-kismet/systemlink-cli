"""Discovery-only migration flow."""

from typing import Dict, Optional

from prefect import flow

from slcli.migration.assets.discovery_task import discover_assets_task
from slcli.migration.assets.planning_task import plan_assets_task
from slcli.migration.auth.report import report_missing_permissions_and_prompt_to_continue
from slcli.migration.auth.requirements import check_permissions_needed_for_discovery
from slcli.migration.connection import resolve_migration_connection
from slcli.migration.feeds.discovery_task import discover_feeds_task
from slcli.migration.feeds.planning_task import plan_feeds_task
from slcli.migration.feeds.reconciliation_task import reconcile_feeds_task
from slcli.migration.files.discovery_task import discover_files_task
from slcli.migration.interrupt import raise_if_interrupted
from slcli.migration.state import MigrationDiscovery
from slcli.migration.testmonitor.discovery_task import discover_test_monitor_task
from slcli.migration.workspace_task import discover_workspaces_task
from slcli.migration.workspaces import destination_names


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
    workspace_mappings: Optional[Dict[str, str]],
) -> MigrationDiscovery:
    """Discover source workspaces and each supported resource type within them, then plan them.

    Feeds are planned against destination constraints, then reconciled against
    destination feed configuration and package metadata.

    Args:
        migration_id: Migration that scopes task cache keys.
        source_profile: Name of the source profile.
        destination_profile: Name of the destination profile, used to plan unused file IDs,
            asset dependencies, and feed reconciliation.
        workspace_mappings: Source to destination names of the workspaces to discover; all
            workspaces, by name, when None.

    Raises:
        WorkspaceMappingError: If a requested workspace does not exist on the source.
    """
    raise_if_interrupted()
    explicit_workspace_selection = (
        list(workspace_mappings) if workspace_mappings is not None else None
    )
    workspaces = discover_workspaces_task(
        migration_id,
        source_profile,
        explicit_workspace_selection,
    )
    report_missing_permissions_and_prompt_to_continue(
        lambda: check_permissions_needed_for_discovery(
            resolve_migration_connection(source_profile), workspaces, explicit_workspace_selection
        )
    )
    raise_if_interrupted()
    files = discover_files_task(migration_id, source_profile, destination_profile, workspaces)
    raise_if_interrupted()
    test_monitor = discover_test_monitor_task(migration_id, source_profile, workspaces)
    raise_if_interrupted()
    discovered_assets = discover_assets_task(migration_id, source_profile, workspaces)
    raise_if_interrupted()
    assets = plan_assets_task(
        migration_id,
        source_profile,
        destination_profile,
        discovered_assets,
        destination_names(workspaces, workspace_mappings),
        files.source_to_destination_id_map,
    )
    raise_if_interrupted()
    feeds = discover_feeds_task(migration_id, source_profile, workspaces, workspace_mappings)
    raise_if_interrupted()
    planned_feeds = plan_feeds_task(migration_id, feeds)
    raise_if_interrupted()
    reconciled_feeds = reconcile_feeds_task(
        migration_id,
        destination_profile,
        planned_feeds,
    )
    raise_if_interrupted()
    return MigrationDiscovery(
        workspaces=workspaces,
        files=files,
        test_monitor=test_monitor,
        feeds=reconciled_feeds,
        assets=assets,
    )
