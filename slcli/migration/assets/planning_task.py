"""Persisted Prefect task for Asset Service migration planning."""

from typing import Dict

from prefect import task
from prefect.cache_policies import INPUTS, TASK_SOURCE

from slcli.migration.assets.discovery import plan_assets
from slcli.migration.assets.models import AssetDiscovery
from slcli.migration.connection import resolve_migration_connection
from slcli.migration.system_client import SystemClient
from slcli.migration.workspaces import WorkspaceMapping


@task(
    name="plan-assets",
    persist_result=True,
    result_serializer="json",
    cache_result_in_memory=False,
    cache_policy=TASK_SOURCE + INPUTS,
)
def plan_assets_task(
    migration_id: str,
    destination_profile: str,
    discovery: AssetDiscovery,
    workspace_mapping: WorkspaceMapping,
    file_id_map: Dict[str, str],
) -> AssetDiscovery:
    """Plan discovered assets against the destination workspaces, systems, and files.

    Inputs are references, never credentials. ``migration_id`` is unused by the
    body but scopes the cache key to one migration. File links missing from
    ``file_id_map`` are recorded as unmapped.

    Args:
        migration_id: Migration that scopes the task cache key.
        destination_profile: Name of the destination profile.
        discovery: Persisted source asset discovery.
        workspace_mapping: Source to destination workspace mapping.
        file_id_map: Pre-allocated destination file IDs keyed by source file ID.
    """
    destination = resolve_migration_connection(destination_profile)
    return plan_assets(
        discovery,
        workspace_mappings={
            workspace.source_name: workspace.destination_name
            for workspace in workspace_mapping.workspaces
        },
        destination_minion_ids={system.id for system in SystemClient(destination).query_systems()},
        destination_file_ids_by_source_id=file_id_map,
    )
