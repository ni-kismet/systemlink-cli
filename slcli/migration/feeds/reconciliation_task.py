"""Persisted Prefect task for read-only destination feed reconciliation."""

import requests
from prefect import task
from prefect.cache_policies import INPUTS, TASK_SOURCE

from slcli.migration.connection import resolve_migration_connection
from slcli.migration.feeds.destination_client import DestinationFeedClient
from slcli.migration.feeds.models import FeedDiscovery
from slcli.migration.feeds.reconciliation import (
    is_authorization_error,
    mark_feeds_unchecked,
    reconcile_feeds,
)
from slcli.migration.flows.task_log import log_task_outcome
from slcli.migration.workspace_client import WorkspaceClient


@task(
    name="reconcile-feeds",
    persist_result=True,
    result_serializer="json",
    cache_result_in_memory=False,
    cache_policy=TASK_SOURCE + INPUTS,
    on_completion=[log_task_outcome],
)
def reconcile_feeds_task(
    migration_id: str,
    destination_profile: str,
    feeds: FeedDiscovery,
) -> FeedDiscovery:
    """Read destination feed state and attach plan-time reconciliation previews.

    The profile is a reference, never a credential. Workspace lookup and feed
    reconciliation use GET requests only, so readonly profiles are supported. A
    401/403 from the workspace lookup leaves every included feed unchecked.

    Args:
        migration_id: Migration that scopes the cache key.
        destination_profile: Name of the destination profile.
        feeds: Planned feed discovery result.
    """
    connection = resolve_migration_connection(destination_profile)
    workspace_names = {
        feed.destination_workspace
        for feed in feeds.included
        if feed.destination_workspace is not None
    }
    try:
        workspace_ids = {
            workspace.name: workspace.id
            for workspace in WorkspaceClient(connection).find_workspaces(workspace_names)
        }
    except requests.HTTPError as exc:
        if not is_authorization_error(exc):
            raise
        return mark_feeds_unchecked(feeds, exc)
    return reconcile_feeds(
        DestinationFeedClient(connection),
        feeds,
        workspace_ids,
    )
