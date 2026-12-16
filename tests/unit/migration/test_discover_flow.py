"""Tests for feed wiring in the discovery flow and plan orchestration."""

from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional

import pytest

from slcli.migration import orchestration
from slcli.migration.assets.models import AssetDiscovery
from slcli.migration.feeds.models import DiscoveredFeed, FeedDiscovery, FeedReconciliation
from slcli.migration.feeds.planning import plan_feeds
from slcli.migration.files.models import FileDiscovery
from slcli.migration.flows import discover
from slcli.migration.state import (
    MigrationDiscovery,
    MigrationRun,
    create_migration_run,
    open_migration_run,
)
from slcli.migration.testmonitor.models import TestMonitorDiscovery
from slcli.migration.workspaces import DiscoveredWorkspaces
from tests.migration_servers import SERVERS

WORKSPACES = DiscoveredWorkspaces(selected=("Lab",))
DISCOVERED = FeedDiscovery(
    feeds=(
        DiscoveredFeed(
            id="1",
            name=".NET",
            platform="windows",
            source_workspace="Lab",
            destination_workspace="Dest",
            decision="include",
        ),
    )
)
PLANNED = plan_feeds(DISCOVERED)
RECONCILED = PLANNED.model_copy(
    update={
        "feeds": tuple(
            feed.model_copy(
                update={
                    "reconciliation": FeedReconciliation(action="create"),
                }
            )
            for feed in PLANNED.feeds
        )
    }
)


def test_discover_flow_plans_discovered_feeds(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Feed tasks get the discovered workspaces and mappings; the plan is returned."""
    calls: List[Any] = []
    monkeypatch.setattr(discover, "discover_workspaces_task", lambda *args: WORKSPACES)

    def check_permissions(_check: Any) -> None:
        assert capsys.readouterr().out == "Checking discovery permissions...\n"

    monkeypatch.setattr(discover, "find_destination_workspaces_task", lambda *args: {})
    monkeypatch.setattr(
        discover, "report_missing_permissions_and_prompt_to_continue", check_permissions
    )
    monkeypatch.setattr(discover, "discover_files_task", lambda *args: FileDiscovery())
    monkeypatch.setattr(discover, "plan_files_task", lambda *args: FileDiscovery())
    monkeypatch.setattr(
        discover, "discover_test_monitor_task", lambda *args: TestMonitorDiscovery()
    )
    monkeypatch.setattr(discover, "plan_test_monitor_task", lambda *args: TestMonitorDiscovery())
    monkeypatch.setattr(discover, "discover_assets_task", lambda *args: AssetDiscovery())
    monkeypatch.setattr(discover, "plan_assets_task", lambda *args: AssetDiscovery())

    def discover_feeds(*args: Any) -> FeedDiscovery:
        calls.append(("discover", *args))
        return DISCOVERED

    def plan_feeds_task(*args: Any) -> FeedDiscovery:
        calls.append(("plan", *args))
        return PLANNED

    def reconcile_feeds_task(*args: Any) -> FeedDiscovery:
        calls.append(("reconcile", *args))
        return RECONCILED

    monkeypatch.setattr(discover, "discover_feeds_task", discover_feeds)
    monkeypatch.setattr(discover, "plan_feeds_task", plan_feeds_task)
    monkeypatch.setattr(discover, "reconcile_feeds_task", reconcile_feeds_task)

    result = discover.discover_flow.fn("m", "source", "destination", {"Lab": "Dest"})

    assert result.feeds == RECONCILED
    assert calls == [
        ("discover", "m", "source", WORKSPACES, {"Lab": "Dest"}),
        ("plan", "m", DISCOVERED),
        ("reconcile", "m", "destination", PLANNED),
    ]
    assert capsys.readouterr().out == "Discovering resources...\n"


def test_run_migration_saves_feed_plan_before_migrating(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """``run_plan`` passes the run's mappings and saves the feed plan before applying it."""
    created = create_migration_run("source", "destination", {"Lab": "Dest"}, tmp_path, **SERVERS)
    run = open_migration_run(created.migration_id, tmp_path)
    discover_calls: List[Dict[str, Any]] = []

    @contextmanager
    def no_settings(_run: MigrationRun, _api_url: str) -> Generator[None, None, None]:
        yield

    def discover_flow(
        migration_id: str,
        source_profile: str,
        destination_profile: str,
        workspace_mappings: Optional[Dict[str, str]],
    ) -> MigrationDiscovery:
        discover_calls.append({"mappings": workspace_mappings})
        return MigrationDiscovery(
            workspaces=WORKSPACES,
            files=FileDiscovery(),
            test_monitor=TestMonitorDiscovery(),
            feeds=PLANNED,
            assets=AssetDiscovery(),
        )

    def migrate_flow(*args: Any) -> None:
        migrated.append(run.read_plan().discovery.feeds)

    migrated: List[FeedDiscovery] = []
    monkeypatch.setattr(orchestration, "_run_settings", no_settings)
    monkeypatch.setattr(orchestration, "discover_flow", discover_flow)
    monkeypatch.setattr(orchestration, "migrate_flow", migrate_flow)
    monkeypatch.setattr(orchestration, "_verify_migration_permissions", lambda *_args: None)

    with caplog.at_level("INFO", logger="slcli.migration.orchestration"):
        orchestration.run_migration(run, "http://prefect")

    assert migrated == [PLANNED]
    assert discover_calls == [{"mappings": {"Lab": "Dest"}}]
    assert "Feed plan saved:\nFeeds:\n  Included: 1" in caplog.text
    assert "Lab/.NET -> NET" in caplog.text
