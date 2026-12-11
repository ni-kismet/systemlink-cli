"""Real console interrupts with real Prefect and fake SystemLink writes."""

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, List, Optional
from unittest.mock import patch

import psutil
import pytest

from slcli.migration.prefect_server import ManagedPrefectServer, _is_healthy

pytestmark = [
    pytest.mark.e2e_migration,
    pytest.mark.full_os_client_matrix,
    pytest.mark.slow,
    pytest.mark.timeout(180),
]


def _interrupt(process: "subprocess.Popen[str]") -> None:
    if sys.platform == "win32":
        # Send Ctrl+C to a dedicated child console, not pytest's console.
        code = """
import ctypes
import sys
import time

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32.GetConsoleWindow.restype = ctypes.c_void_p
user32.IsWindowVisible.argtypes = [ctypes.c_void_p]

kernel32.FreeConsole()
if not kernel32.AttachConsole(int(sys.argv[1])):
    raise ctypes.WinError(ctypes.get_last_error())
window = kernel32.GetConsoleWindow()
if not window or user32.IsWindowVisible(window):
    raise RuntimeError("Test console is visible or unavailable")
if not kernel32.SetConsoleCtrlHandler(None, True):
    raise ctypes.WinError(ctypes.get_last_error())
if not kernel32.GenerateConsoleCtrlEvent(0, 0):
    raise ctypes.WinError(ctypes.get_last_error())
# Remain attached briefly while Windows dispatches the event.
time.sleep(0.2)
"""
        subprocess.run(
            [sys.executable, "-c", code, str(process.pid)],
            check=True,
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    else:
        os.kill(process.pid, signal.SIGINT)


def _alive(process: psutil.Process) -> bool:
    try:
        return process.is_running() and process.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


@contextmanager
def _external_server(home: Path) -> Generator[str, None, None]:
    """Run the external test server without opening its own console window."""
    server = ManagedPrefectServer(home)
    with ExitStack() as stack:
        if sys.platform == "win32":
            original_popen = subprocess.Popen

            def start_server(*args: Any, **kwargs: Any) -> subprocess.Popen[str]:
                kwargs["creationflags"] |= subprocess.CREATE_NO_WINDOW
                return original_popen(*args, **kwargs)

            with patch.object(subprocess, "Popen", side_effect=start_server):
                url = stack.enter_context(server)
        else:
            url = stack.enter_context(server)
        yield url


@dataclass
class MigrationProcess:
    """One CLI invocation, its log, and exact owned-server process identities."""

    process: "subprocess.Popen[str]"
    root: Path
    output: Path
    servers: List[psutil.Process] = field(default_factory=list)

    def remember_server_processes(self) -> None:
        """Track the owned server and any descendants observed while it runs."""
        pid_path = self.root / "server-pid"
        if not self.servers and pid_path.exists() and self.process.poll() is None:
            try:
                server = psutil.Process(int(pid_path.read_text("utf-8")))
                if server in psutil.Process(self.process.pid).children(recursive=True):
                    self.servers.append(server)
            except psutil.NoSuchProcess:
                return
        for server in list(self.servers):
            try:
                for descendant in server.children(recursive=True):
                    if descendant not in self.servers:
                        self.servers.append(descendant)
            except psutil.NoSuchProcess:
                pass

    def wait_until(self, condition: Callable[[], bool], description: str) -> None:
        """Wait for observable progress, including the subprocess log on failure."""
        deadline = time.monotonic() + 90
        while True:
            self.remember_server_processes()
            if condition():
                return
            if self.process.poll() is not None or time.monotonic() >= deadline:
                pytest.fail(f"Waiting for {description}:\n{self.output.read_text('utf-8')}")
            time.sleep(0.1)

    def wait_for(self, marker: str) -> None:
        """Wait for a driver checkpoint."""
        self.wait_until(lambda: (self.root / marker).exists(), marker)

    def interrupt(self) -> None:
        """Send a real interrupt and wait until the CLI acknowledges the first one."""
        _interrupt(self.process)
        self.wait_until(
            lambda: "Stopping migration;" in self.output.read_text("utf-8"),
            "interrupt acknowledgement",
        )

    def hard_stop(self) -> None:
        """Send a second interrupt and verify prompt exit."""
        self.remember_server_processes()
        start = time.monotonic()
        _interrupt(self.process)
        assert self.process.wait(timeout=10) == 130
        assert time.monotonic() - start < 10

    def assert_server_stopped(self) -> None:
        """Verify server cleanup before the test's own cleanup can mask a leak."""
        self.remember_server_processes()
        assert self.servers, "No owned server was observed"
        _, alive = psutil.wait_procs(self.servers, timeout=10)
        assert not [server for server in alive if _alive(server)]


@contextmanager
def _migration_process(
    root: Path, api_url: Optional[str] = None, log_name: str = "output.log"
) -> Generator[MigrationProcess, None, None]:
    arguments = [sys.executable, "-u", "-m", "tests.e2e.migration_interrupt_driver", str(root)]
    if api_url is not None:
        arguments.append(api_url)
    (root / "server-pid").unlink(missing_ok=True)
    output = root / log_name
    startupinfo = None
    creationflags = 0
    if sys.platform == "win32":
        creationflags = subprocess.CREATE_NEW_CONSOLE
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
    with output.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            arguments,
            stdout=log,
            stderr=subprocess.STDOUT,
            text=True,
            creationflags=creationflags,
            startupinfo=startupinfo,
            start_new_session=sys.platform != "win32",
        )
        child = MigrationProcess(process, root, output)
        try:
            yield child
        finally:
            # Retain known server identities even if the CLI has already exited.
            child.remember_server_processes()
            owned = list(child.servers)
            if process.poll() is None:
                try:
                    owned.extend(psutil.Process(process.pid).children(recursive=True))
                except psutil.NoSuchProcess:
                    pass
            for descendant in reversed(owned):
                try:
                    descendant.kill()
                except psutil.NoSuchProcess:
                    pass
            if process.poll() is None:
                process.kill()
            process.wait(timeout=10)
            psutil.wait_procs(owned, timeout=10)


def test_interrupt_drains_active_apply_and_cleans_owned_server(tmp_path: Path) -> None:
    """The first interrupt waits for the active batch and reports continuation guidance."""
    with _migration_process(tmp_path) as child:
        child.wait_for("active")
        child.interrupt()
        assert child.process.poll() is None
        (tmp_path / "release").touch()
        assert child.process.wait(timeout=20) == 130
        child.assert_server_stopped()

    migration_id = (tmp_path / "migration-id").read_text("utf-8")
    text = child.output.read_text("utf-8")
    assert f"slcli migrate run --migration-id {migration_id}" in text
    run_log = tmp_path / "state" / migration_id / "migration.log"
    assert "Interrupted: migration=" in run_log.read_text("utf-8")


def test_double_interrupt_stops_active_apply(tmp_path: Path) -> None:
    """A second interrupt stops without waiting for the active batch."""
    with _migration_process(tmp_path) as child:
        child.wait_for("active")
        child.interrupt()
        assert child.process.poll() is None
        child.hard_stop()
        child.assert_server_stopped()
    assert "Stopping immediately." in child.output.read_text("utf-8")


def test_double_interrupt_during_server_cleanup(tmp_path: Path) -> None:
    """A second interrupt stops even when server cleanup is blocked."""
    (tmp_path / "slow-stop").touch()
    with _migration_process(tmp_path) as child:
        child.wait_for("active")
        child.interrupt()
        (tmp_path / "release").touch()
        child.wait_for("stopping")
        child.hard_stop()
        child.assert_server_stopped()
    assert "Stopping immediately." in child.output.read_text("utf-8")


@pytest.mark.parametrize("hard_stop", [False, True])
def test_interrupt_does_not_stop_external_server(tmp_path: Path, hard_stop: bool) -> None:
    """Both interrupt paths leave an externally managed server healthy."""
    with _external_server(tmp_path / "external-server") as url:
        with _migration_process(tmp_path, url) as child:
            child.wait_for("active")
            child.interrupt()
            if hard_stop:
                _interrupt(child.process)
            else:
                (tmp_path / "release").touch()
            assert child.process.wait(timeout=20) == 130
            assert _is_healthy(url)


def test_double_interrupt_during_server_startup(tmp_path: Path) -> None:
    """An in-progress launch is cleaned up once process creation returns."""
    (tmp_path / "slow-start").touch()
    with _migration_process(tmp_path) as child:
        child.wait_for("starting")
        child.interrupt()
        _interrupt(child.process)
        (tmp_path / "release-start").touch()
        assert child.process.wait(timeout=20) == 130
        child.assert_server_stopped()


@pytest.mark.parametrize("hard_stop", [False, True])
def test_interrupt_cancels_queued_batches_and_reuses_completed(
    tmp_path: Path, hard_stop: bool
) -> None:
    """Resume reuses completed batches after a graceful or hard stop."""
    (tmp_path / "queue").touch()
    with _migration_process(tmp_path) as child:
        child.wait_for("active")
        migration_id = (tmp_path / "migration-id").read_text("utf-8")
        run_log = tmp_path / "state" / migration_id / "migration.log"
        child.wait_until(
            lambda: "Task ran: task=products-0" in run_log.read_text("utf-8"),
            "completed batch persistence",
        )
        child.interrupt()
        child.wait_for("queued-cancelled")
        started = {path.name for path in tmp_path.glob("batch-*-count")}
        assert 0 < len(started) < 8
        if hard_stop:
            child.hard_stop()
        else:
            (tmp_path / "release").touch()
            assert child.process.wait(timeout=30) == 130
        assert started == {path.name for path in tmp_path.glob("batch-*-count")}
        child.assert_server_stopped()

    (tmp_path / "release").touch()
    with _migration_process(tmp_path, log_name="resume.log") as resumed:
        resumed.wait_for("server-pid")
        assert resumed.process.wait(timeout=120) == 0, resumed.output.read_text("utf-8")
    counts = [int(path.read_text("utf-8")) for path in tmp_path.glob("batch-*-count")]
    assert len(counts) == 8
    assert (tmp_path / "batch-0-count").read_text("utf-8") == "1"
    assert any(count > 1 for count in counts) == hard_stop
    assert "Cache reused: task=products-0" in run_log.read_text("utf-8")


def test_hard_stop_after_destination_write_reconciles_on_resume(tmp_path: Path) -> None:
    """A write persisted before a killed task is accepted, not duplicated, on resume."""
    (tmp_path / "partial-write-test").touch()
    with _migration_process(tmp_path) as child:
        child.wait_for("destination-write")
        child.interrupt()
        child.hard_stop()
        child.assert_server_stopped()

    destination_state = tmp_path / "destination-products.json"
    written = json.loads(destination_state.read_text("utf-8"))
    assert [product["id"] for product in written] == ["destination-product-0-0"]

    (tmp_path / "resume-reconciliation").touch()
    with _migration_process(tmp_path, log_name="resume.log") as resumed:
        resumed.wait_for("server-pid")
        assert resumed.process.wait(timeout=120) == 0, resumed.output.read_text("utf-8")

    assert json.loads(destination_state.read_text("utf-8")) == written


def test_hard_stop_after_result_create_deletes_and_remigrates_on_resume(tmp_path: Path) -> None:
    """An INCOMPLETE result left by a killed batch is deleted and migrated again on resume."""
    (tmp_path / "partial-result-test").touch()
    with _migration_process(tmp_path) as child:
        child.wait_for("destination-write")
        child.interrupt()
        child.hard_stop()
        child.assert_server_stopped()

    results_state = tmp_path / "destination-results.json"
    [left] = json.loads(results_state.read_text("utf-8"))
    assert left["properties"]["Migration.Status"] == "INCOMPLETE"

    (tmp_path / "resume-reconciliation").touch()
    with _migration_process(tmp_path, log_name="resume.log") as resumed:
        resumed.wait_for("server-pid")
        assert resumed.process.wait(timeout=120) == 0, resumed.output.read_text("utf-8")

    [migrated] = json.loads(results_state.read_text("utf-8"))
    deleted = json.loads((tmp_path / "deleted-results.json").read_text("utf-8"))
    assert (deleted, migrated["properties"]["Migration.Status"]) == ([left["id"]], "COMPLETE")


def test_interrupted_plan_does_not_save_partial_discovery(tmp_path: Path) -> None:
    """Planning waits for active discovery, then resumes without applying or saving partial work."""
    (tmp_path / "plan").touch()
    with _migration_process(tmp_path) as child:
        child.wait_for("active")
        migration_id = (tmp_path / "migration-id").read_text("utf-8")
        child.interrupt()
        assert child.process.poll() is None
        (tmp_path / "release").touch()
        assert child.process.wait(timeout=30) == 130
        child.assert_server_stopped()

    plan_path = tmp_path / "state" / migration_id / "plan.json"
    assert not plan_path.exists()
    assert f"slcli migrate plan --migration-id {migration_id}" in child.output.read_text("utf-8")
    with _migration_process(tmp_path, log_name="resume.log") as resumed:
        resumed.wait_for("server-pid")
        assert resumed.process.wait(timeout=120) == 0, resumed.output.read_text("utf-8")
    assert plan_path.exists()
    assert not list(tmp_path.glob("batch-*-count"))
