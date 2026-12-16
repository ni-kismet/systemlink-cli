"""Tests for cooperative migration cancellation."""

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import click
import pytest

from slcli.migration import interrupt
from slcli.migration import orchestration
from slcli.migration.assets.models import AssetDiscovery
from slcli.migration.feeds.models import FeedDiscovery
from slcli.migration.files.models import FileDiscovery
from slcli.migration.flows import discover
from slcli.migration.flows.migrate import join
from slcli.migration.state import MigrationDiscovery, MigrationPlan, create_migration_run
from slcli.migration.testmonitor.models import TestMonitorDiscovery
from slcli.migration.trust import ServerEvidence
from slcli.migration.workspaces import DiscoveredWorkspaces
from tests.unit.migration.flow_test_helpers import submitted_task


def test_worker_thread_rejects_migration_before_starting_work(tmp_path: Path) -> None:
    """A background caller cannot silently bypass Ctrl+C handling."""
    work = MagicMock()
    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(
            interrupt.run_interruptible_worker_thread,
            work,
            "run-id",
            "run",
            None,
            tmp_path / "migration.log",
        )
        with pytest.raises(click.ClickException, match="main thread.*Ctrl\\+C"):
            result.result()

    work.assert_not_called()


def test_interrupt_as_work_finishes_is_not_reported_as_success(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An acknowledged interrupt cannot return a success result."""
    handler = None

    def install(signum: int, callback: Any) -> Any:
        nonlocal handler
        if handler is None:
            handler = callback
        return interrupt.signal.SIG_DFL

    def work() -> str:
        assert handler is not None
        handler(interrupt.signal.SIGINT, None)
        return "completed"

    monkeypatch.setattr(interrupt.signal, "signal", install)
    with pytest.raises(interrupt.MigrationInterruptedError):
        interrupt.run_interruptible_worker_thread(
            work, "run-id", "run", None, tmp_path / "migration.log"
        )


def test_two_interrupts_request_cancellation_then_hard_stop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two interrupts observed together still print the resume hint before hard stop."""
    installed = MagicMock(return_value=interrupt.signal.SIG_DFL)
    monkeypatch.setattr(interrupt.signal, "signal", installed)
    server = MagicMock()

    def hard_stop(managed_server: Any, migration_id: str) -> None:
        assert managed_server is server
        assert migration_id == "run-id"
        raise SystemExit(130)

    def work() -> None:
        interrupt_handler = installed.call_args.args[1]
        interrupt_handler(interrupt.signal.SIGINT, None)
        interrupt_handler(interrupt.signal.SIGINT, None)

    monkeypatch.setattr(interrupt, "_hard_stop", hard_stop)
    with pytest.raises(SystemExit) as exc:
        interrupt.run_interruptible_worker_thread(
            work, "run-id", "run", server, tmp_path / "migration.log"
        )

    assert exc.value.code == 130
    assert "slcli migrate run --migration-id run-id" in capsys.readouterr().err
    installed.assert_called_with(interrupt.signal.SIGINT, interrupt.signal.SIG_DFL)


@pytest.mark.parametrize("interrupted", [False, True])
def test_worker_failure_is_preserved_and_signal_handler_restored(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, interrupted: bool
) -> None:
    """Cancellation does not disguise a real work failure or leave its handler installed."""
    installed = MagicMock(return_value=interrupt.signal.SIG_DFL)
    monkeypatch.setattr(interrupt.signal, "signal", installed)
    error = ValueError("destination unavailable")

    def work() -> None:
        if interrupted:
            installed.call_args.args[1](interrupt.signal.SIGINT, None)
        raise error

    with pytest.raises(ValueError) as exc:
        interrupt.run_interruptible_worker_thread(
            work, "run-id", "run", None, tmp_path / "migration.log"
        )

    assert exc.value is error
    installed.assert_called_with(interrupt.signal.SIGINT, interrupt.signal.SIG_DFL)


def test_join_observes_cancellation_without_reading_task_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A wait returns control to the cancellation boundary, not a success-shaped value."""
    future = MagicMock()
    future.state.is_final.return_value = False
    checkpoint = MagicMock(side_effect=[None, interrupt.MigrationInterruptedError()])
    monkeypatch.setattr(interrupt, "raise_if_interrupted", checkpoint)

    with pytest.raises(interrupt.MigrationInterruptedError):
        join("Test Monitor", future)

    future.wait.assert_called_once_with(timeout=0.1)
    future.result.assert_not_called()


def test_join_preserves_task_failure() -> None:
    """Task errors reach the caller unchanged when no cancellation was requested."""
    future = MagicMock()
    error = ValueError("batch failed")
    future.result.side_effect = error

    with pytest.raises(ValueError) as exc:
        join("Test Monitor", future)

    assert exc.value is error


@pytest.mark.parametrize("interrupted_resource", ["assets", "feeds"])
def test_discovery_does_not_plan_after_interrupt_during_result_loading(
    monkeypatch: pytest.MonkeyPatch,
    interrupted_resource: str,
) -> None:
    """Cancellation while loading discovery results prevents dependent planning."""
    event = threading.Event()
    token = interrupt._cancellation_event_context.set(event)
    discovered_assets = AssetDiscovery()
    discovered_feeds = FeedDiscovery()

    def load_result() -> object:
        event.set()
        return discovered_assets if interrupted_resource == "assets" else discovered_feeds

    files = submitted_task(lambda *_args: FileDiscovery())
    test_monitor = submitted_task(lambda *_args: TestMonitorDiscovery())
    destination_workspaces = submitted_task(lambda *_args: {})
    file_plan = submitted_task(lambda *_args: FileDiscovery())
    test_monitor_plan = submitted_task(lambda *_args: TestMonitorDiscovery())
    assets = submitted_task(lambda *_args: discovered_assets)
    feeds = submitted_task(lambda *_args: discovered_feeds)
    (
        assets if interrupted_resource == "assets" else feeds
    ).submit.return_value.result.side_effect = load_result
    asset_plan = submitted_task(lambda *_args: discovered_assets)
    feed_plan = submitted_task(lambda *_args: discovered_feeds)
    monkeypatch.setattr(discover, "discover_workspaces_task", lambda *_args: DiscoveredWorkspaces())
    monkeypatch.setattr(
        discover, "report_missing_permissions_and_prompt_to_continue", lambda _: None
    )
    monkeypatch.setattr(discover, "find_destination_workspaces_task", destination_workspaces)
    monkeypatch.setattr(discover, "discover_files_task", files)
    monkeypatch.setattr(discover, "plan_files_task", file_plan)
    monkeypatch.setattr(discover, "discover_test_monitor_task", test_monitor)
    monkeypatch.setattr(discover, "plan_test_monitor_task", test_monitor_plan)
    monkeypatch.setattr(discover, "discover_assets_task", assets)
    monkeypatch.setattr(discover, "discover_feeds_task", feeds)
    monkeypatch.setattr(discover, "plan_assets_task", asset_plan)
    monkeypatch.setattr(discover, "plan_feeds_task", feed_plan)
    try:
        with pytest.raises(interrupt.MigrationInterruptedError):
            discover.discover_flow.fn("migration", "source", "destination", None)
    finally:
        interrupt._cancellation_event_context.reset(token)

    (asset_plan if interrupted_resource == "assets" else feed_plan).submit.assert_not_called()


@pytest.mark.parametrize("stage", ["plan", "apply"])
def test_cancelled_orchestration_does_not_save_or_apply(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stage: str
) -> None:
    """Cancellation at orchestration boundaries cannot save a plan or start apply."""
    run = create_migration_run(
        "source",
        "destination",
        None,
        tmp_path,
        source_server=ServerEvidence(url="https://source"),
        destination_server=ServerEvidence(url="https://destination"),
    )
    discovery = MigrationDiscovery(
        workspaces=DiscoveredWorkspaces(),
        files=FileDiscovery(),
        test_monitor=TestMonitorDiscovery(),
        assets=AssetDiscovery(),
        feeds=FeedDiscovery(),
    )
    monkeypatch.setattr(interrupt, "cancel_requested", lambda: True)
    monkeypatch.setattr(orchestration, "run_discovery", lambda *args: discovery)
    flow = MagicMock()
    monkeypatch.setattr(orchestration, "migrate_flow", flow)
    if stage == "apply":
        run.write_plan(MigrationPlan(migration_id=run.migration_id, discovery=discovery))

    with pytest.raises(interrupt.MigrationInterruptedError):
        if stage == "plan":
            orchestration.create_plan(run, "http://unused/api")
        else:
            orchestration.apply_saved_plan(run, "http://unused/api")

    assert run.plan_path.exists() == (stage == "apply")
    flow.assert_not_called()


def test_cancel_checkpoint_raises_only_when_interrupted() -> None:
    """A checkpoint continues normally until cancellation is requested."""
    event = threading.Event()
    token = interrupt._cancellation_event_context.set(event)
    try:
        interrupt.raise_if_interrupted()
        event.set()
        with pytest.raises(interrupt.MigrationInterruptedError):
            interrupt.raise_if_interrupted()
    finally:
        interrupt._cancellation_event_context.reset(token)


def test_interrupted_workspace_discovery_does_not_start_permission_prompt(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Cancellation during workspace discovery stops before the next stage or prompt."""
    event = threading.Event()
    token = interrupt._cancellation_event_context.set(event)
    prompt = MagicMock()

    def discover_workspaces(*_args: object) -> DiscoveredWorkspaces:
        event.set()
        return DiscoveredWorkspaces()

    monkeypatch.setattr(discover, "discover_workspaces_task", discover_workspaces)
    monkeypatch.setattr(discover, "report_missing_permissions_and_prompt_to_continue", prompt)
    try:
        with pytest.raises(interrupt.MigrationInterruptedError):
            discover.discover_flow.fn("run-id", "source", "destination", None)
    finally:
        interrupt._cancellation_event_context.reset(token)

    prompt.assert_not_called()
    assert "Checking discovery permissions" not in capsys.readouterr().out


@pytest.mark.parametrize("fails", [False, True])
def test_hard_stop_exits_even_when_server_kill_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fails: bool
) -> None:
    """Emergency exit terminates the owned server or reports a cleanup failure."""
    server = MagicMock()
    if fails:
        server.kill.side_effect = OSError("kill failed")

    def exit_process(code: int) -> None:
        raise SystemExit(code)

    monkeypatch.setattr(interrupt.os, "_exit", exit_process)

    with pytest.raises(SystemExit) as exc:
        interrupt._hard_stop(server, "run-id")

    assert exc.value.code == 130
    server.kill.assert_called_once()
    if fails:
        assert "kill failed" in capsys.readouterr().err
