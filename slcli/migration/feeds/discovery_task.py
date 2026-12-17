"""Persisted Prefect task for SLS feed discovery."""

from typing import Dict, Optional

from prefect import task

from slcli.migration.connection import resolve_migration_connection
from slcli.migration.feeds.client import SourceFeedClient
from slcli.migration.feeds.discovery import discover_feeds
from slcli.migration.feeds.models import FeedDiscovery
from slcli.migration.flows.task_cache import NAMED_TASK_CACHE_POLICY
from slcli.migration.progress import display_progress
from slcli.migration.workspaces import DiscoveredWorkspaces, destination_names


@task(
    name="discover-feeds",
    persist_result=True,
    result_serializer="json",
    cache_result_in_memory=False,
    cache_policy=NAMED_TASK_CACHE_POLICY,
)
@display_progress("Feeds")
def discover_feeds_task(
    migration_id: str,
    source_profile: str,
    workspaces: DiscoveredWorkspaces,
    workspace_mappings: Optional[Dict[str, str]],
) -> FeedDiscovery:
    """Discover SLS feeds and their packages in the selected source workspaces.

    Inputs are references, never credentials. ``migration_id`` is unused by the
    body but scopes the cache key to one migration. Only the source profile is
    read. Any listing error fails the task, so no partial result is cached.

    Args:
        migration_id: Migration that scopes the cache key.
        source_profile: Name of the source profile.
        workspaces: Discovered source workspaces.
        workspace_mappings: Destination workspace name by source workspace name;
            each workspace maps to the same name when None.
    """
    selected = {workspaces.source[name].id: name for name in workspaces.selected}
    return discover_feeds(
        SourceFeedClient(resolve_migration_connection(source_profile)),
        selected,
        destination_names(workspaces, workspace_mappings),
    )
