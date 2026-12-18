"""Persisted Prefect tasks that apply planned feeds, with partial batch recovery."""

import logging
from dataclasses import dataclass
from typing import Dict, List, Optional

from prefect import task
from prefect.cache_policies import INPUTS
from prefect.futures import PrefectFuture

from slcli.migration.connection import resolve_migration_connection
from slcli.migration.feeds.apply import apply_feed, outcome_from_plan
from slcli.migration.feeds.client import SourceFeedClient
from slcli.migration.feeds.destination_client import DestinationFeedClient
from slcli.migration.feeds.models import (
    DiscoveredFeed,
    FeedDiscovery,
    FeedMigration,
    FeedOutcome,
)
from slcli.migration.flows.batching import failed_batch_error_type, shared_task_args
from slcli.migration.flows.service import service_task
from slcli.migration.flows.task_log import log_task_outcome
from slcli.migration.interrupt import MigrationInterruptedError, raise_if_interrupted
from slcli.migration.workspaces import WorkspaceMapping

_logger = logging.getLogger(__name__)
RECOVERY = "recovery"


def _run_feed_step(
    source_profile: str,
    destination_profile: str,
    mapping: WorkspaceMapping,
    feed: DiscoveredFeed,
    generation: int,
    previous: Optional[FeedOutcome],
) -> FeedOutcome:
    source = SourceFeedClient(resolve_migration_connection(source_profile))
    destination = DestinationFeedClient(resolve_migration_connection(destination_profile))
    workspace_id = mapping.workspace(feed.source_workspace).destination_id
    return apply_feed(source, destination, feed, workspace_id, generation, previous)


# Outcomes with failures are cached; incomplete feeds resume through recovery tasks.
# Interrupted or crashed steps are not cached and reconcile their writes on the next run.
@task(
    name="apply-feed",
    task_run_name="feed-{feed.id}",
    persist_result=True,
    result_serializer="json",
    cache_result_in_memory=False,
    cache_policy=INPUTS,
    on_completion=[log_task_outcome],
)
def apply_feed_task(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    mapping: WorkspaceMapping,
    feed: DiscoveredFeed,
) -> FeedOutcome:
    """Apply one planned ``create`` or ``reuse`` feed as its original batch (generation 0).

    ``migration_id`` scopes the cache key to one migration.
    """
    return _run_feed_step(source_profile, destination_profile, mapping, feed, 0, None)


@task(
    name="recover-feed",
    task_run_name="feed-recovery-{feed_id}-g{generation}",
    persist_result=True,
    result_serializer="json",
    cache_result_in_memory=False,
    cache_policy=INPUTS,
    on_completion=[log_task_outcome],
)
def recover_feed_task(
    migration_id: str,
    stage: str,
    feed_id: str,
    generation: int,
    source_profile: str,
    destination_profile: str,
    mapping: WorkspaceMapping,
    feed: DiscoveredFeed,
    previous: FeedOutcome,
) -> FeedOutcome:
    """Recover a feed that an earlier generation left incomplete.

    The cache identity is the migration, ``stage``, feed ID, and generation, so it
    is distinct from the original batch and from every other generation.
    ``previous`` is the persisted outcome of the earlier generation.
    """
    return _run_feed_step(source_profile, destination_profile, mapping, feed, generation, previous)


@dataclass
class _Step:
    feed: DiscoveredFeed
    generation: int
    future: PrefectFuture[FeedOutcome]
    previous: Optional[FeedOutcome] = None


@service_task("migrate-feeds")
def migrate_feeds_task(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    feeds: FeedDiscovery,
    mapping: WorkspaceMapping,
) -> FeedMigration:
    """Apply every planned feed and recover feeds that earlier runs left incomplete.

    Only ``create`` and ``reuse`` feeds get a batch. ``accept_existing`` and
    ``skip`` feeds are recorded from the plan without any server call. A step
    whose cached outcome is not final submits the next recovery generation; a
    step that ran in this run stops its feed's chain until the next resume.

    Args:
        migration_id: Migration that scopes task cache keys.
        source_profile: Name of the source profile.
        destination_profile: Name of the destination profile.
        feeds: The planned and reconciled feed discovery.
        mapping: Resolved source-to-destination workspaces.

    Raises:
        ValueError: If an included feed has no reconciliation, or the destination is
            readonly and a feed needs writes.
    """
    outcomes: Dict[str, FeedOutcome] = {}
    scheduled: List[DiscoveredFeed] = []
    for feed in feeds.included:
        if feed.reconciliation is None:
            raise ValueError(
                f"Feed {feed.id} was not reconciled with the destination. "
                "Create a new plan with 'slcli migrate plan'."
            )
        if feed.reconciliation.action in ("create", "reuse"):
            scheduled.append(feed)
        else:
            workspace_id = mapping.workspace(feed.source_workspace).destination_id
            outcomes[feed.id] = outcome_from_plan(feed, workspace_id)
    if scheduled:
        destination = resolve_migration_connection(destination_profile)
        if destination.readonly:
            raise ValueError(
                f"Cannot migrate feeds: profile '{destination.profile_name}' is in readonly mode"
            )
        common = shared_task_args(migration_id, source_profile, destination_profile, mapping)
        futures = apply_feed_task.map(*common, scheduled)
        steps = [_Step(feed, 0, future) for feed, future in zip(scheduled, futures)]
        while steps:
            raise_if_interrupted()
            running: List[_Step] = []
            for step in steps:
                if not step.future.state.is_final():
                    running.append(step)
                    continue
                next_step = _next_step(
                    migration_id, source_profile, destination_profile, mapping, step, outcomes
                )
                if next_step is not None:
                    running.append(next_step)
            steps = running
            if steps:
                steps[0].future.wait(timeout=0.1)

    migration = FeedMigration(
        feeds=tuple(outcomes[feed.id] for feed in feeds.included if feed.id in outcomes)
    )
    if migration.pending_recovery:
        _logger.info(
            "Feeds pending recovery: feeds=%d generation_max=%d",
            len(migration.pending_recovery),
            max(
                feed.generation
                for feed in migration.feeds
                if feed.feed_id in migration.pending_recovery
            ),
        )
    return migration


def _next_step(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    mapping: WorkspaceMapping,
    step: _Step,
    outcomes: Dict[str, FeedOutcome],
) -> Optional[_Step]:
    """Record a finished step's outcome and return the next recovery step, if any."""
    feed = step.feed
    state = step.future.state
    if not state.is_completed():
        error = state.result(raise_on_failure=False)
        if isinstance(error, MigrationInterruptedError):
            raise error
        raise_if_interrupted()
        error_type = failed_batch_error_type(step.future)
        _logger.error(
            "Feed step failed before returning an outcome: feed=%s generation=%d error=%s",
            feed.id,
            step.generation,
            error_type,
        )
        previous = step.previous
        outcomes[feed.id] = FeedOutcome(
            feed_id=feed.id,
            source_workspace=feed.source_workspace,
            planned_action=feed.reconciliation.action if feed.reconciliation else "create",
            destination_workspace_id=previous.destination_workspace_id if previous else None,
            destination_feed_id=previous.destination_feed_id if previous else None,
            created=previous.created if previous else False,
            status="retryable",
            error_type=error_type,
            packages=previous.packages if previous else (),
            generation=step.generation,
        )
        return None
    outcome = step.future.result()
    outcomes[feed.id] = outcome
    if outcome.final or state.name != "Cached":
        return None
    generation = step.generation + 1
    _logger.info("Feed recovery: feed=%s generation=%d", feed.id, generation)
    future = recover_feed_task.submit(
        migration_id,
        RECOVERY,
        feed.id,
        generation,
        source_profile,
        destination_profile,
        mapping,
        feed,
        outcome,
    )
    return _Step(feed, generation, future, outcome)
