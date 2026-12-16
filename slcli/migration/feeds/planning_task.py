"""Persisted Prefect task for SLS feed planning."""

from prefect import task
from prefect.cache_policies import INPUTS, TASK_SOURCE

from slcli.migration.feeds.models import FeedDiscovery
from slcli.migration.feeds.planning import plan_feeds
from slcli.migration.progress import display_progress


@task(
    name="plan-feeds",
    persist_result=True,
    result_serializer="json",
    cache_result_in_memory=False,
    cache_policy=TASK_SOURCE + INPUTS,
)
@display_progress("Planning feeds")
def plan_feeds_task(migration_id: str, discovery: FeedDiscovery) -> FeedDiscovery:
    """Apply destination constraints to discovered feeds.

    Uses only the persisted discovery result; it opens no connection, so it
    can't read from or write to either server. ``migration_id`` is unused by the
    body but scopes the cache key to one migration.
    """
    return plan_feeds(discovery)
