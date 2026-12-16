"""Persisted Prefect task for Asset Service migration planning."""

from typing import Dict

from prefect import task
from prefect.cache_policies import INPUTS, TASK_SOURCE

from slcli.migration.assets.client import AssetClient
from slcli.migration.assets.discovery import map_assets_to_destination, unmapped_file_ids
from slcli.migration.assets.models import AssetDiscovery
from slcli.migration.assets.planning import reconcile_assets
from slcli.migration.connection import resolve_migration_connection
from slcli.migration.files.client import FilesClient
from slcli.migration.flows.task_log import log_task_outcome
from slcli.migration.global_reconciliation import ReconciliationScope
from slcli.migration.system_client import SystemClient


@task(
    name="plan-assets",
    persist_result=True,
    result_serializer="json",
    cache_result_in_memory=False,
    cache_policy=TASK_SOURCE + INPUTS,
    on_completion=[log_task_outcome],
)
def plan_assets_task(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    discovery: AssetDiscovery,
    workspace_mappings: Dict[str, str],
    destination_workspace_ids: Dict[str, str],
    file_id_map: Dict[str, str],
) -> AssetDiscovery:
    """Plan discovered assets against the destination workspaces, systems, files, and assets.

    Args:
        migration_id: Migration that plans the assets and scopes the task cache key.
        source_profile: Name of the source profile, which identifies migrated assets and
            is queried only for unmapped files.
        destination_profile: Name of the destination profile, which is only read.
        discovery: Persisted source asset discovery.
        workspace_mappings: Destination workspace name by source workspace name.
        destination_workspace_ids: Existing destination workspace IDs by source name.
        file_id_map: Pre-allocated destination file IDs keyed by source file ID; asset
            file links missing from it are recorded as unmapped.
    """
    source = resolve_migration_connection(source_profile)
    unmapped = unmapped_file_ids(discovery, file_id_map)
    existing_source_file_ids = (
        FilesClient(source).query_existing_ids(unmapped) if unmapped else set()
    )
    destination = resolve_migration_connection(destination_profile)
    mapped = map_assets_to_destination(
        discovery,
        workspace_mappings=workspace_mappings,
        destination_minion_ids={system.id for system in SystemClient(destination).query_systems()},
        destination_file_ids_by_source_id=file_id_map,
        existing_source_file_ids=existing_source_file_ids,
    )
    return reconcile_assets(
        AssetClient(destination),
        mapped,
        ReconciliationScope(
            migration_id=migration_id,
            source_hostname=source.hostname,
            destination_workspace_ids=destination_workspace_ids,
        ),
    )
