"""Tests for feed wiring in the discovery flow and plan orchestration."""

from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from contextlib import contextmanager
from pathlib import Path
from threading import Barrier, Lock
from typing import Any, Callable, Dict, Generator, List, Optional

import pytest
from prefect.task_runners import ThreadPoolTaskRunner

from slcli.migration import orchestration
from slcli.migration.assets.models import AssetDiscovery
from slcli.migration.feeds.models import DiscoveredFeed, FeedDiscovery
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


def test_discover_flow_plans_discovered_feeds(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Resource discovery runs concurrently and the plans are returned."""
    calls: List[Any] = []
    calls_lock = Lock()
    discovery_barrier = Barrier(4)
    monkeypatch.setattr(discover, "discover_workspaces_task", lambda *args: WORKSPACES)

    def check_permissions(_check: Any) -> None:
        assert capsys.readouterr().out == "Checking discovery permissions...\n"

    monkeypatch.setattr(
        discover, "report_missing_permissions_and_prompt_to_continue", check_permissions
    )

    class TaskState:
        def __init__(self, future: Future[Any]) -> None:
            self.future = future

        def is_final(self) -> bool:
            return self.future.done()

    class TaskFuture:
        def __init__(self, future: Future[Any]) -> None:
            self.future = future
            self.state = TaskState(future)

        def wait(self, timeout: float) -> None:
            try:
                self.future.result(timeout=timeout)
            except FuturesTimeoutError:
                pass

        def result(self) -> Any:
            return self.future.result()

    class SubmittedTask:
        def __init__(self, function: Callable[..., Any], executor: ThreadPoolExecutor) -> None:
            self.function = function
            self.executor = executor

        def submit(self, *args: Any) -> TaskFuture:
            return TaskFuture(self.executor.submit(self.function, *args))

    def await_discovery_peers() -> None:
        discovery_barrier.wait(timeout=5)

    def record_call(call: Any) -> None:
        with calls_lock:
            calls.append(call)

    def discover_files(*args: Any) -> FileDiscovery:
        await_discovery_peers()
        record_call(("files", *args))
        return FileDiscovery()

    def discover_test_monitor(*args: Any) -> TestMonitorDiscovery:
        await_discovery_peers()
        record_call(("test-monitor", *args))
        return TestMonitorDiscovery()

    def discover_assets(*args: Any) -> AssetDiscovery:
        await_discovery_peers()
        record_call(("assets", *args))
        return AssetDiscovery()

    def discover_feeds(*args: Any) -> FeedDiscovery:
        await_discovery_peers()
        record_call(("feeds", *args))
        return DISCOVERED

    def plan_assets(*args: Any) -> AssetDiscovery:
        record_call(("plan-assets", *args))
        return AssetDiscovery()

    def plan_feeds_task(*args: Any) -> FeedDiscovery:
        record_call(("plan-feeds", *args))
        return PLANNED

    with ThreadPoolExecutor(max_workers=4) as executor:
        assert isinstance(discover.discover_flow.task_runner, ThreadPoolTaskRunner)
        assert discover.discover_flow.task_runner._max_workers >= 4
        monkeypatch.setattr(
            discover, "discover_files_task", SubmittedTask(discover_files, executor)
        )
        monkeypatch.setattr(
            discover,
            "discover_test_monitor_task",
            SubmittedTask(discover_test_monitor, executor),
        )
        monkeypatch.setattr(
            discover, "discover_assets_task", SubmittedTask(discover_assets, executor)
        )
        monkeypatch.setattr(
            discover, "discover_feeds_task", SubmittedTask(discover_feeds, executor)
        )
        monkeypatch.setattr(discover, "plan_assets_task", SubmittedTask(plan_assets, executor))
        monkeypatch.setattr(discover, "plan_feeds_task", SubmittedTask(plan_feeds_task, executor))

        result = discover.discover_flow.fn("m", "source", "destination", {"Lab": "Dest"})

    assert result.feeds == PLANNED
    assert {call[0] for call in calls} == {
        "files",
        "test-monitor",
        "assets",
        "feeds",
        "plan-assets",
        "plan-feeds",
    }
    calls_by_name = {call[0]: call[1:] for call in calls}
    assert calls_by_name["files"] == ("m", "source", "destination", WORKSPACES)
    assert calls_by_name["test-monitor"] == ("m", "source", WORKSPACES)
    assert calls_by_name["assets"] == ("m", "source", WORKSPACES)
    assert calls_by_name["feeds"] == ("m", "source", WORKSPACES, {"Lab": "Dest"})
    assert calls_by_name["plan-feeds"] == ("m", DISCOVERED)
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
