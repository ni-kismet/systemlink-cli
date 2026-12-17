"""Persisted Prefect task for Asset Service migration planning."""

from typing import Dict

from prefect import task

from slcli.migration.assets.discovery import plan_assets, unmapped_file_ids
from slcli.migration.assets.models import AssetDiscovery
from slcli.migration.connection import resolve_migration_connection
from slcli.migration.files.client import FilesClient
from slcli.migration.flows.task_cache import NAMED_TASK_CACHE_POLICY
from slcli.migration.flows.task_log import log_task_outcome
from slcli.migration.progress import display_progress
from slcli.migration.system_client import SystemClient


@task(
    name="plan-assets",
    persist_result=True,
    result_serializer="json",
    cache_result_in_memory=False,
    cache_policy=NAMED_TASK_CACHE_POLICY,
    on_completion=[log_task_outcome],
)
@display_progress("Planning assets")
def plan_assets_task(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    discovery: AssetDiscovery,
    workspace_mappings: Dict[str, str],
    file_id_map: Dict[str, str],
) -> AssetDiscovery:
    """Plan discovered assets against the destination workspaces, systems, and files.

    Args:
        migration_id: Migration that scopes the task cache key.
        source_profile: Name of the source profile, queried only for unmapped files.
        destination_profile: Name of the destination profile.
        discovery: Persisted source asset discovery.
        workspace_mappings: Destination workspace name by source workspace name.
        file_id_map: Pre-allocated destination file IDs keyed by source file ID; asset
            file links missing from it are recorded as unmapped.
    """
    unmapped = unmapped_file_ids(discovery, file_id_map)
    existing_source_file_ids = (
        FilesClient(resolve_migration_connection(source_profile)).query_existing_ids(unmapped)
        if unmapped
        else set()
    )
    destination = resolve_migration_connection(destination_profile)
    return plan_assets(
        discovery,
        workspace_mappings=workspace_mappings,
        destination_minion_ids={system.id for system in SystemClient(destination).query_systems()},
        destination_file_ids_by_source_id=file_id_map,
        existing_source_file_ids=existing_source_file_ids,
    )
