"""Tests for discovery flow scheduling and plan orchestration."""

from contextlib import contextmanager
from pathlib import Path
from threading import Barrier, Lock
from typing import Any, Dict, Generator, List, Optional

import pytest
from prefect import task
from prefect.cache_policies import NO_CACHE
from prefect.settings import temporary_settings
from prefect.testing.utilities import prefect_test_harness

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


# Mocked tasks skip cache lookups, which race concurrent result writes on Windows.
uncached_task = task(cache_policy=NO_CACHE)


def _mock_functions(monkeypatch: pytest.MonkeyPatch, target: object, **attributes: Any) -> None:
    """Patch several attributes on one module using pytest's fixture."""
    for name, value in attributes.items():
        monkeypatch.setattr(target, name, value)


def test_discover_flow_submits_discovery_tasks_concurrently(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Resource discovery runs concurrently and the plans are returned."""
    calls: List[Any] = []
    calls_lock = Lock()
    discovery_barrier = Barrier(4)

    def check_permissions(_check: Any) -> None:
        assert capsys.readouterr().out == "Checking discovery permissions...\n"

    def await_discovery_peers() -> None:
        discovery_barrier.wait(timeout=5)

    def record_call(call: Any) -> None:
        with calls_lock:
            calls.append(call)

    @uncached_task
    def discover_files(*args: Any) -> FileDiscovery:
        await_discovery_peers()
        record_call(("files", *args))
        return FileDiscovery()

    @uncached_task
    def plan_files(*args: Any) -> FileDiscovery:
        record_call(("plan-files", *args))
        return FileDiscovery()

    @uncached_task
    def discover_test_monitor(*args: Any) -> TestMonitorDiscovery:
        await_discovery_peers()
        record_call(("test-monitor", *args))
        return TestMonitorDiscovery()

    @uncached_task
    def plan_test_monitor(*args: Any) -> TestMonitorDiscovery:
        record_call(("plan-test-monitor", *args))
        return TestMonitorDiscovery()

    @uncached_task
    def find_destination_workspaces(*args: Any) -> Dict[str, str]:
        record_call(("destination-workspaces", *args))
        return {}

    @uncached_task
    def discover_assets(*args: Any) -> AssetDiscovery:
        await_discovery_peers()
        record_call(("assets", *args))
        return AssetDiscovery()

    @uncached_task
    def discover_feeds(*args: Any) -> FeedDiscovery:
        await_discovery_peers()
        record_call(("feeds", *args))
        return DISCOVERED

    @uncached_task
    def plan_assets(*args: Any) -> AssetDiscovery:
        record_call(("plan-assets", *args))
        return AssetDiscovery()

    @uncached_task
    def plan_feeds(*args: Any) -> FeedDiscovery:
        record_call(("plan-feeds", *args))
        return PLANNED

    @uncached_task
    def reconcile_feeds(*args: Any) -> FeedDiscovery:
        record_call(("reconcile-feeds", *args))
        return RECONCILED

    _mock_functions(
        monkeypatch,
        discover,
        discover_workspaces_task=lambda *args: WORKSPACES,
        report_missing_permissions_and_prompt_to_continue=check_permissions,
        find_destination_workspaces_task=find_destination_workspaces,
        discover_files_task=discover_files,
        plan_files_task=plan_files,
        discover_test_monitor_task=discover_test_monitor,
        plan_test_monitor_task=plan_test_monitor,
        discover_assets_task=discover_assets,
        discover_feeds_task=discover_feeds,
        plan_assets_task=plan_assets,
        plan_feeds_task=plan_feeds,
        reconcile_feeds_task=reconcile_feeds,
    )

    with (
        prefect_test_harness(),
        temporary_settings(updates={"results.local_storage_path": str(tmp_path / "results")}),
    ):
        result = discover.discover_flow("m", "source", "destination", {"Lab": "Dest"})

    assert result.feeds == RECONCILED
    assert result.files == FileDiscovery()
    assert result.test_monitor == TestMonitorDiscovery()
    assert {call[0] for call in calls} == {
        "files",
        "plan-files",
        "test-monitor",
        "plan-test-monitor",
        "assets",
        "feeds",
        "destination-workspaces",
        "plan-assets",
        "plan-feeds",
        "reconcile-feeds",
    }
    calls_by_name = {call[0]: call[1:] for call in calls}
    assert calls_by_name["files"] == ("m", "source", WORKSPACES)
    assert calls_by_name["plan-files"] == ("m", "source", "destination", FileDiscovery(), {})
    assert calls_by_name["test-monitor"] == ("m", "source", WORKSPACES)
    assert calls_by_name["plan-test-monitor"] == (
        "m",
        "source",
        "destination",
        TestMonitorDiscovery(),
        {},
    )
    assert calls_by_name["destination-workspaces"] == (
        "m",
        "destination",
        WORKSPACES,
        {"Lab": "Dest"},
    )
    assert calls_by_name["assets"] == ("m", "source", WORKSPACES)
    assert calls_by_name["feeds"] == ("m", "source", WORKSPACES, {"Lab": "Dest"})
    assert calls_by_name["plan-feeds"] == ("m", DISCOVERED)
    assert calls_by_name["reconcile-feeds"] == ("m", "destination", PLANNED)
    assert calls_by_name["plan-assets"][:4] == (
        "m",
        "source",
        "destination",
        AssetDiscovery(),
    )
    assert "Discovering resources...\n" in capsys.readouterr().out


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
    _mock_functions(
        monkeypatch,
        orchestration,
        _run_settings=no_settings,
        discover_flow=discover_flow,
        migrate_flow=migrate_flow,
        _verify_migration_permissions=lambda *_args: None,
    )

    with caplog.at_level("INFO", logger="slcli.migration.orchestration"):
        orchestration.run_migration(run, "http://prefect")

    assert migrated == [PLANNED]
    assert discover_calls == [{"mappings": {"Lab": "Dest"}}]
    assert "Feed plan saved:\nFeeds:\n  Included: 1" in caplog.text
    assert "Lab/.NET -> NET" in caplog.text
