"""Persisted Prefect task for Asset Service discovery."""

from prefect import task
from prefect.cache_policies import INPUTS, TASK_SOURCE

from slcli.migration.assets.client import AssetClient
from slcli.migration.assets.discovery import discover_assets, map_systems_to_workspaces
from slcli.migration.assets.models import AssetDiscovery
from slcli.migration.connection import resolve_migration_connection
from slcli.migration.system_client import SystemClient
from slcli.migration.workspaces import DiscoveredWorkspaces


@task(
    name="discover-assets",
    persist_result=True,
    result_serializer="json",
    cache_result_in_memory=False,
    cache_policy=TASK_SOURCE + INPUTS,
)
def discover_assets_task(
    migration_id: str,
    source_profile: str,
    workspaces: DiscoveredWorkspaces,
) -> AssetDiscovery:
    """Discover source assets in the discovered source workspaces.

    Inputs are references, never credentials. ``migration_id`` is unused by the
    body but scopes the cache key to one migration. Each system's workspace is
    resolved from every enabled source workspace, so assets of systems in
    unselected workspaces are out of scope.

    Args:
        migration_id: Migration that scopes the task cache key.
        source_profile: Name of the source profile.
        workspaces: Discovered source workspaces.
    """
    source = resolve_migration_connection(source_profile)
    return discover_assets(
        AssetClient(source).query_assets(),
        map_systems_to_workspaces(
            SystemClient(source).query_systems(),
            {workspace.id: workspace.name for workspace in workspaces.source.values()},
        ),
        selected_workspaces=workspaces.selected,
    )
