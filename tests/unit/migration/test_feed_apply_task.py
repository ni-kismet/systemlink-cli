"""Tests for the feed migration service task and its recovery chain."""

from typing import Any, List, Optional
from unittest.mock import MagicMock

import pytest

from slcli.migration.connection import MigrationConnection
from slcli.migration.feeds import apply_task
from slcli.migration.feeds.models import (
    DiscoveredFeed,
    FeedDiscovery,
    FeedOutcome,
    FeedReconciliation,
)
from tests.unit.migration.users_test_helpers import make_mapping


class FakeFuture:
    """A finished future in a named Prefect state."""

    def __init__(self, outcome: FeedOutcome, state: str = "Completed") -> None:
        """Initialize the fake."""
        self.outcome = outcome
        self.state = MagicMock()
        self.state.name = state
        self.state.is_final.return_value = True
        self.state.is_completed.return_value = True

    def result(self) -> FeedOutcome:
        return self.outcome

    def wait(self, timeout: Optional[float] = None) -> None:
        pass


def _feed(feed_id: str, action: str) -> DiscoveredFeed:
    return DiscoveredFeed(
        id=feed_id,
        name=feed_id,
        platform="windows",
        source_workspace="Lab1",
        decision="include",
        reconciliation=FeedReconciliation(action=action),  # type: ignore[arg-type]
    )


def _outcome(feed_id: str, status: str, generation: int = 0) -> FeedOutcome:
    return FeedOutcome(
        feed_id=feed_id,
        source_workspace="Lab1",
        planned_action="create",
        status=status,  # type: ignore[arg-type]
        generation=generation,
    )


@pytest.fixture
def writable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        apply_task,
        "resolve_migration_connection",
        lambda profile: MigrationConnection(profile, f"https://{profile}", {}),
    )


def _run(feeds: List[DiscoveredFeed]) -> Any:
    return apply_task.migrate_feeds_task.fn(
        "migration", "source", "destination", FeedDiscovery(feeds=tuple(feeds)), make_mapping()
    )


def test_cached_incomplete_outcome_submits_next_recovery_generation(
    monkeypatch: pytest.MonkeyPatch, writable: None
) -> None:
    """A resumed run continues each incomplete feed with one recovery per generation."""
    original = {
        "cached": FakeFuture(_outcome("cached", "retryable"), "Cached"),
        "fresh": FakeFuture(_outcome("fresh", "retryable")),
        "done": FakeFuture(_outcome("done", "migrated"), "Cached"),
    }
    monkeypatch.setattr(
        apply_task.apply_feed_task,
        "map",
        lambda *args: [original[feed.id] for feed in args[-1]],
    )
    recoveries: List[Any] = []

    def recover(*args: Any) -> FakeFuture:
        recoveries.append(args[1:4])
        generation = args[3]
        state = "Cached" if generation == 1 else "Completed"
        return FakeFuture(_outcome(args[2], "retryable", generation), state)

    monkeypatch.setattr(apply_task.recover_feed_task, "submit", recover)

    migration = _run([_feed("cached", "create"), _feed("fresh", "reuse"), _feed("done", "create")])

    assert recoveries == [
        (apply_task.RECOVERY, "cached", 1),
        (apply_task.RECOVERY, "cached", 2),
    ]
    assert [(f.feed_id, f.generation) for f in migration.feeds] == [
        ("cached", 2),
        ("fresh", 0),
        ("done", 0),
    ]
    assert migration.pending_recovery == ("cached", "fresh")


def test_planned_feeds_without_writes_skip_the_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """accept_existing and skip feeds are recorded from the plan, even on a readonly profile."""
    apply = MagicMock()
    monkeypatch.setattr(apply_task.apply_feed_task, "map", apply)

    migration = _run([_feed("a", "accept_existing"), _feed("b", "skip")])

    apply.assert_not_called()
    assert [f.feed_id for f in migration.feeds] == ["a", "b"]


def test_unreconciled_feed_requires_a_new_plan() -> None:
    """A plan without reconciliation cannot be applied."""
    feed = _feed("a", "create").model_copy(update={"reconciliation": None})

    with pytest.raises(ValueError, match="slcli migrate plan"):
        _run([feed])


def test_readonly_destination_refuses_feeds_to_write(monkeypatch: pytest.MonkeyPatch) -> None:
    """A readonly destination fails before any feed batch is submitted."""
    monkeypatch.setattr(
        apply_task,
        "resolve_migration_connection",
        lambda profile: MigrationConnection(profile, "https://d", {}, readonly=True),
    )

    with pytest.raises(ValueError, match="readonly"):
        _run([_feed("a", "create")])
