"""Tests for the persisted feed discovery and planning tasks."""

from typing import Any, Dict, List, Mapping, Optional

import pytest

from slcli.migration.feeds.discovery_task import discover_feeds_task
from slcli.migration.feeds.models import DiscoveredFeed, FeedDiscovery
from slcli.migration.feeds.planning import plan_feeds
from slcli.migration.feeds.planning_task import plan_feeds_task
from slcli.migration.workspace_client import Workspace
from slcli.migration.workspaces import discover_workspaces

WORKSPACES = discover_workspaces(
    [Workspace(id="lab-id", name="Lab"), Workspace(id="ops-id", name="Ops")], ["Lab"]
)


@pytest.mark.parametrize(
    ("mappings", "expected"),
    [(None, {"Lab": "Lab"}), ({"Lab": "Destination"}, {"Lab": "Destination"})],
)
def test_discovery_task_uses_only_the_source_profile(
    monkeypatch: pytest.MonkeyPatch,
    mappings: Optional[Dict[str, str]],
    expected: Dict[str, str],
) -> None:
    """Selected workspace IDs and destination names come from the task inputs."""
    profiles: List[str] = []
    calls: List[Dict[str, Any]] = []
    discovery = FeedDiscovery(out_of_scope_count=1)

    def discover(
        client: object,
        selected: Mapping[str, str],
        workspace_mappings: Optional[Mapping[str, str]],
    ) -> FeedDiscovery:
        calls.append({"selected": dict(selected), "mappings": dict(workspace_mappings or {})})
        return discovery

    monkeypatch.setattr(
        "slcli.migration.feeds.discovery_task.resolve_migration_connection",
        lambda profile: profiles.append(profile),
    )
    monkeypatch.setattr(
        "slcli.migration.feeds.discovery_task.SourceFeedClient", lambda _connection: object()
    )
    monkeypatch.setattr("slcli.migration.feeds.discovery_task.discover_feeds", discover)

    result = discover_feeds_task.fn("migration-id", "source", WORKSPACES, mappings)

    assert result is discovery
    assert profiles == ["source"]
    assert calls == [{"selected": {"lab-id": "Lab"}, "mappings": expected}]


def test_planning_task_plans_without_a_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    """Planning returns the planned discovery and never resolves a profile."""

    def fail(_profile: str) -> None:
        raise AssertionError("planning must not connect")

    monkeypatch.setattr("slcli.migration.connection.resolve_migration_connection", fail)
    discovery = FeedDiscovery(
        feeds=(
            DiscoveredFeed(
                id="1",
                name=".NET",
                platform="windows",
                source_workspace="Lab",
                destination_workspace="Lab",
                decision="include",
            ),
        )
    )

    assert plan_feeds_task.fn("migration-id", discovery) == plan_feeds(discovery)
