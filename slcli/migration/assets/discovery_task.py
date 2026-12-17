"""Persisted Prefect task for Asset Service discovery."""

from prefect import task

from slcli.migration.assets.client import AssetClient
from slcli.migration.assets.discovery import discover_assets, map_systems_to_workspaces
from slcli.migration.assets.models import AssetDiscovery
from slcli.migration.connection import resolve_migration_connection
from slcli.migration.flows.task_cache import NAMED_TASK_CACHE_POLICY
from slcli.migration.flows.task_log import log_task_outcome
from slcli.migration.progress import display_progress
from slcli.migration.system_client import SystemClient
from slcli.migration.workspaces import DiscoveredWorkspaces


@task(
    name="discover-assets",
    persist_result=True,
    result_serializer="json",
    cache_result_in_memory=False,
    cache_policy=NAMED_TASK_CACHE_POLICY,
    on_completion=[log_task_outcome],
)
@display_progress("Assets")
def discover_assets_task(
    migration_id: str,
    source_profile: str,
    workspaces: DiscoveredWorkspaces,
) -> AssetDiscovery:
    """Discover source assets in the discovered source workspaces.

    Source systems are queried only when an asset has no workspace of its own.

    Args:
        migration_id: Migration that scopes the task cache key.
        source_profile: Name of the source profile.
        workspaces: Discovered source workspaces.
    """
    source = resolve_migration_connection(source_profile)
    records = list(AssetClient(source).query_assets())
    workspace_names_by_id = {
        workspace.id: workspace.name for workspace in workspaces.source.values()
    }
    system_workspaces = (
        map_systems_to_workspaces(SystemClient(source).query_systems(), workspace_names_by_id)
        if any(not record.workspace for record in records)
        else {}
    )
    return discover_assets(
        records,
        workspace_names_by_id,
        system_workspaces,
        selected_workspaces=workspaces.selected,
    )
