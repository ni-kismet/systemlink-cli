"""Persisted Prefect task for Asset Service discovery."""

from typing import Dict

from prefect import task
from prefect.cache_policies import INPUTS

from slcli.migration.assets.client import AssetClient
from slcli.migration.assets.discovery import (
    discover_assets,
    map_systems_to_workspaces,
    plan_assets,
)
from slcli.migration.assets.models import AssetDiscovery
from slcli.migration.connection import resolve_migration_connection
from slcli.migration.system_client import SystemClient
from slcli.migration.workspaces import DiscoveredWorkspaces, WorkspaceMapping


@task(
    name="discover-assets",
    persist_result=True,
    result_serializer="json",
    cache_result_in_memory=False,
    cache_policy=INPUTS,
)
def discover_assets_task(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    workspaces: DiscoveredWorkspaces,
    workspace_mapping: WorkspaceMapping,
    file_id_map: Dict[str, str],
) -> AssetDiscovery:
    """Discover source assets and plan them against destination systems and files.

    Inputs are references, never credentials. ``migration_id`` is unused by the
    body but scopes the cache key to one migration. Each system's workspace is
    resolved from every enabled source workspace, so assets of systems in
    unselected workspaces are out of scope. File links missing from
    ``file_id_map`` are recorded as unmapped.

    Args:
        migration_id: Migration that scopes the task cache key.
        source_profile: Name of the source profile.
        destination_profile: Name of the destination profile.
        workspaces: Discovered source workspaces.
        workspace_mapping: Source to destination workspace mapping.
        file_id_map: Pre-allocated destination file IDs keyed by source file ID.
    """
    source = resolve_migration_connection(source_profile)
    destination = resolve_migration_connection(destination_profile)
    source_systems = SystemClient(source).query_systems()
    destination_minion_ids = {system.id for system in SystemClient(destination).query_systems()}
    discovery = discover_assets(
        AssetClient(source).query_assets(),
        map_systems_to_workspaces(
            source_systems,
            {workspace.id: workspace.name for workspace in workspaces.source.values()},
        ),
        selected_workspaces=workspaces.selected,
    )
    return plan_assets(
        discovery,
        workspace_mappings={
            workspace.source_name: workspace.destination_name
            for workspace in workspace_mapping.workspaces
        },
        destination_minion_ids=destination_minion_ids,
        destination_file_ids_by_source_id=file_id_map,
    )
