"""Discovery display behavior and coexistence with terminal output."""

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from io import StringIO
from pathlib import Path
from threading import Barrier, Event
from typing import Callable, Tuple

import click
import pytest
from prefect import flow, task
from prefect.cache_policies import INPUTS, TASK_SOURCE
from prefect.futures import PrefectFuture
from prefect.logging.handlers import PrefectConsoleHandler
from prefect.settings import temporary_settings
from prefect.testing.utilities import prefect_test_harness

from slcli import rich_output
from slcli.migration import progress
from slcli.migration.auth import report


def _visible_screen(output: str) -> str:
    """Interpret the cursor controls emitted by these small Rich terminal frames."""
    rows: list[list[str]] = [[]]
    row = column = 0
    for token in re.findall(r"\x1b\[[0-9;?]*[A-Za-z]|[^\x1b]", output):
        if token == "\r":
            column = 0
        elif token == "\n":
            row += 1
        elif token == "\x1b[2K":
            while len(rows) <= row:
                rows.append([])
            rows[row] = []
        elif re.fullmatch(r"\x1b\[\d*A", token):
            row = max(0, row - int(token[2:-1] or "1"))
        elif token.startswith("\x1b["):
            assert token.endswith(("m", "h", "l")), f"Unsupported terminal control: {token!r}"
        else:
            while len(rows) <= row:
                rows.append([])
            while len(rows[row]) <= column:
                rows[row].append(" ")
            rows[row][column] = token
            column += 1
    return "\n".join("".join(line).rstrip() for line in rows).rstrip()


class Terminal(StringIO):
    """Capture writes while advertising an interactive terminal."""

    def isatty(self) -> bool:
        return True


TerminalFactory = Callable[[], Tuple[Terminal, Terminal]]


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> TerminalFactory:
    """Give each test independent terminal streams and Rich consoles."""

    def activate() -> Tuple[Terminal, Terminal]:
        stdout, stderr = Terminal(), Terminal()
        monkeypatch.setattr(rich_output.sys, "stdout", stdout)
        monkeypatch.setattr(rich_output.sys, "stderr", stderr)
        monkeypatch.setattr(rich_output, "_STDOUT_CONSOLE", None)
        monkeypatch.setattr(rich_output, "_STDERR_CONSOLE", None)
        monkeypatch.setattr(rich_output, "detect_legacy_windows", lambda: False)
        monkeypatch.setenv("TERM", "xterm")
        monkeypatch.setenv("SLCLI_COLOR", "auto")
        monkeypatch.delenv("NO_COLOR", raising=False)
        return stdout, stderr

    return activate


def _frame(stderr: StringIO) -> str:
    session = rich_output._LIVE_OUTPUT
    assert session is not None and session.live is not None
    stderr.seek(0)
    stderr.truncate()
    session.live.refresh()
    return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", stderr.getvalue())


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_redirected_stream_disables_animation_even_with_forced_color(
    terminal: TerminalFactory, monkeypatch: pytest.MonkeyPatch, stream: str
) -> None:
    """Piping either stream preserves plain milestones without transient output."""
    streams = terminal()
    redirected = StringIO()
    monkeypatch.setattr(rich_output.sys, stream, redirected)
    monkeypatch.setenv("SLCLI_COLOR", "always")
    with progress.discovery_progress():
        progress.discovery_found(files=3)
        rich_output._rich_echo("Discovering resources...")

    stdout = redirected if stream == "stdout" else streams[0]
    assert "Discovering resources..." in stdout.getvalue()
    assert "Found so far" not in streams[1].getvalue()
    assert "\x1b[?25l" not in streams[1].getvalue()


@pytest.mark.parametrize("setting", ["NO_COLOR", "SLCLI_COLOR", "TERM"])
def test_accessible_or_dumb_terminal_uses_plain_output(
    terminal: TerminalFactory, monkeypatch: pytest.MonkeyPatch, setting: str
) -> None:
    """Disabling color or using a dumb terminal also disables animation."""
    streams = terminal()
    monkeypatch.setenv(setting, {"NO_COLOR": "", "SLCLI_COLOR": "never", "TERM": "dumb"}[setting])
    with progress.discovery_progress():
        rich_output._rich_echo("Discovering resources...")

    assert streams[0].getvalue() == "Discovering resources...\n"
    assert streams[1].getvalue() == ""


def test_counts_have_no_percentage_or_unknown_zeroes(
    terminal: TerminalFactory,
) -> None:
    """Known absolute counts replace earlier counts and never imply a fixed total."""
    streams = terminal()
    with progress.discovery_progress():
        initial = _frame(streams[1])
        progress.discovery_activity("Discovering files...")
        progress.discovery_found(workspaces=2, files=5)
        discovered = _frame(streams[1])
        progress.discovery_found(files=5, products=0)
        reused = _frame(streams[1])

    assert "Found so far" not in initial
    assert "Discovering files..." in discovered
    assert "Found so far: 2 workspaces, 5 files" in discovered
    assert "Found so far: 5 files, 0 products, 2 workspaces" in reused
    assert "10 files" not in reused
    assert "%" not in initial + discovered + reused


def test_click_and_prefect_logs_keep_their_streams(
    terminal: TerminalFactory,
) -> None:
    """Separate Prefect consoles cannot overwrite live output or move stdout to stderr."""
    streams = terminal()
    logger = logging.getLogger("test.migration.progress")
    handler = PrefectConsoleHandler(stream=streams[1])
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    logger.propagate = False
    try:
        with progress.discovery_progress():
            rich_output._rich_echo("stdout milestone")
            rich_output._rich_echo("stderr warning", err=True)
            logger.warning("Prefect warning")
        assert logger.handlers == [handler]
    finally:
        logger.removeHandler(handler)
        logger.propagate = True
        handler.close()

    assert streams[0].getvalue() == "stdout milestone\n"
    stderr = streams[1].getvalue()
    assert "stdout milestone" not in stderr
    assert "stderr warning" in stderr
    assert "Prefect warning" in stderr
    assert stderr.rfind("\x1b[?25h") > stderr.rfind("\x1b[?25l")


def test_prompt_pauses_animation_and_restores_it(
    terminal: TerminalFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Click input runs with a visible cursor and no redraws, then activity resumes."""
    streams = terminal()
    monkeypatch.setattr(report, "is_interactive_environment", lambda: True)

    def confirm(message: str, default: bool) -> bool:
        output = streams[1].getvalue()
        assert output.rfind("\x1b[?25h") > output.rfind("\x1b[?25l")
        streams[1].seek(0)
        streams[1].truncate()
        rich_output._rich_echo(message, nl=False)
        assert streams[1].getvalue() == ""
        return True

    monkeypatch.setattr(click, "confirm", confirm)
    with progress.discovery_progress():
        assert report._confirm_continue()
        assert "\x1b[?25l" in streams[1].getvalue()

    assert "Continue migration anyway?" in streams[0].getvalue()


@pytest.mark.parametrize("error", [RuntimeError, KeyboardInterrupt])
def test_failure_restores_terminal_and_allows_next_display(
    terminal: TerminalFactory, error: type[BaseException]
) -> None:
    """Failures and interrupts clear animation without poisoning the next invocation."""
    streams = terminal()
    with pytest.raises(error):
        with progress.discovery_progress():
            raise error("stopped")

    output = streams[1].getvalue()
    assert output.rfind("\x1b[?25h") > output.rfind("\x1b[?25l")
    with progress.discovery_progress():
        progress.discovery_found(files=0)
        assert "0 files" in _frame(streams[1])


def test_cancellation_stays_stopped_while_a_prompt_is_open(
    terminal: TerminalFactory,
) -> None:
    """Stopping from another thread never waits for a prompt or restarts its display."""
    streams = terminal()
    with progress.discovery_progress():
        with rich_output.suspend_live_output():
            with ThreadPoolExecutor(max_workers=1) as executor:
                executor.submit(rich_output.stop_live_output).result(timeout=3)
        streams[1].seek(0)
        streams[1].truncate()
        rich_output._rich_echo("Stopping migration", err=True)
        assert click.unstyle(streams[1].getvalue()) == "Stopping migration\n"


def test_parallel_output_does_not_deadlock_or_lose_lines(
    terminal: TerminalFactory,
) -> None:
    """Output from workers is preserved without holding the live lock during writes."""
    streams = terminal()
    with progress.discovery_progress():
        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = [
                executor.submit(rich_output._rich_echo, f"worker {index}") for index in range(12)
            ]
            for future in futures:
                future.result(timeout=3)

    assert sorted(streams[0].getvalue().splitlines()) == sorted(
        f"worker {index}" for index in range(12)
    )


@pytest.mark.parametrize("width", [24, 120])
def test_display_stays_bounded_in_narrow_terminals(
    terminal: TerminalFactory, monkeypatch: pytest.MonkeyPatch, width: int
) -> None:
    """Long activity and count summaries never grow into an unbounded activity list."""
    streams = terminal()
    monkeypatch.setenv("COLUMNS", str(width))
    with progress.discovery_progress():
        progress.discovery_activity("Discovering feeds and packages (plan only)...")
        progress.discovery_found(workspaces=10, files=1000, products=20, results=300)
        frame = _frame(streams[1])

    lines = [line for line in frame.splitlines() if line]
    assert len(lines) <= 2
    assert all(len(line) <= width for line in lines)
    assert re.search(r"\d{2,}:\d{2}", frame)


def test_durable_output_remains_visible_after_repeated_pauses(
    terminal: TerminalFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A two-row display cannot erase warnings or milestones when it resumes."""
    streams = terminal()
    monkeypatch.setattr(rich_output.sys, "stdout", streams[1])
    with progress.discovery_progress():
        progress.discovery_found(files=3)
        _frame(streams[1])
        rich_output._rich_echo("Discovery milestone")
        rich_output._rich_echo("Permission warning", err=True)
        with rich_output.suspend_live_output():
            rich_output._rich_echo("Continue? ", nl=False)
            rich_output._rich_echo("yes")
        rich_output._rich_echo("After prompt")

    assert _visible_screen(streams[1].getvalue()) == (
        "Discovery milestone\nPermission warning\nContinue? yes\nAfter prompt"
    )


@pytest.mark.parametrize("width", [40, 80])
def test_current_counts_remain_visible_before_historical_counts(
    terminal: TerminalFactory, monkeypatch: pytest.MonkeyPatch, width: int
) -> None:
    """New feed/package counts take precedence over already-discovered resource totals."""
    streams = terminal()
    monkeypatch.setenv("COLUMNS", str(width))
    with progress.discovery_progress():
        progress.discovery_found(workspaces=2, files=1240, results=386, products=12)
        progress.discovery_found(**{"assets (plan only)": 45})
        progress.discovery_activity("Discovering feeds and packages (plan only)...")
        progress.discovery_found(**{"feeds (plan only)": 8, "packages": 90})
        frame = _frame(streams[1])

    assert "8 feeds (plan only)" in frame
    if width == 80:
        assert "90 packages" in frame


@pytest.mark.parametrize(("seconds", "expected"), [(0, "00:00"), (65, "01:05"), (6000, "100:00")])
def test_elapsed_time_survives_activity_changes_and_pauses(
    terminal: TerminalFactory, monkeypatch: pytest.MonkeyPatch, seconds: int, expected: str
) -> None:
    """Elapsed discovery time keeps advancing across stages and prompt pauses."""
    streams = terminal()
    monkeypatch.setattr(progress, "monotonic", lambda: 100.0)
    with progress.discovery_progress():
        progress.discovery_activity("Discovering files...")
        with rich_output.suspend_live_output():
            monkeypatch.setattr(progress, "monotonic", lambda: 100.0 + seconds)
        frame = _frame(streams[1])

    assert re.search(rf"Discovering files\.\.\..* {expected}(?:\n|$)", frame)


def test_parallel_prefect_tasks_have_independent_bounded_slots(
    terminal: TerminalFactory, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Slots follow real running tasks, their counts, and their completion."""
    streams = terminal()
    monkeypatch.setenv("COLUMNS", "80")
    ready = Barrier(6)
    release = Event()

    @task
    def discover(name: str) -> str:
        progress.discovery_activity(f"Scanning {name}")
        progress.discovery_found(**{name: 7})
        ready.wait(timeout=20)
        if not release.wait(timeout=20):
            raise TimeoutError("Test tasks were not released")
        return name

    @flow
    def run() -> Tuple[list[str], str]:
        with progress.discovery_progress():
            futures = [
                progress.submit_discovery_task(discover, name, name)
                for name in ("Files", "Results", "Assets", "Feeds", "Extra")
            ]
            try:
                ready.wait(timeout=20)
                active = []
                for width in (32, 80, 120):
                    session = rich_output._LIVE_OUTPUT
                    assert session is not None and session.live is not None
                    session.live.console.width = width
                    active.append(_frame(streams[1]))
            finally:
                release.set()
            for future in futures:
                future.result()
            return active, _frame(streams[1])

    with (
        prefect_test_harness(),
        temporary_settings(updates={"results.local_storage_path": str(tmp_path / "results")}),
    ):
        active, finished = run()

    for frame, width, visible in zip(active, (32, 80, 120), (2, 4, 5)):
        assert len(re.findall(r"Scanning (Files|Results|Assets|Feeds|Extra)", frame)) == visible
        assert len(re.findall(r"\b00:\d\d\b", frame)) >= visible + 1
        assert all(len(line) <= width for line in frame.splitlines())
    assert "+3 more active" in active[0]
    assert "+1 more active" in active[1]
    assert "more active" not in active[2]
    slot_frame = active[1].split("Found so far:")[0]
    for name in re.findall(r"Scanning (Files|Results|Assets|Feeds|Extra)", slot_frame):
        assert f"7 {name}" in slot_frame
    assert "more active" not in finished
    assert "Scanning " not in finished


def test_running_tasks_keep_slots_when_other_tasks_finish(
    terminal: TerminalFactory, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Finishing tasks leave vacancies without moving other running tasks."""
    streams = terminal()
    monkeypatch.setenv("COLUMNS", "80")
    names = ("Task-A", "Task-B", "Task-C", "Task-D", "Task-E")
    started = {name: Event() for name in names}
    release = {name: Event() for name in names}
    finished = {name: Event() for name in names}

    @task
    def discover(name: str) -> None:
        started[name].set()
        if not release[name].wait(timeout=30):
            raise TimeoutError("Test task was not released")

    def notify_finished(event: Event, _future: PrefectFuture[None]) -> None:
        event.set()

    @flow
    def run() -> Tuple[str, str, str]:
        with progress.discovery_progress():
            futures = []
            try:
                for name in names:
                    future = progress.submit_discovery_task(discover, name, name)
                    futures.append(future)
                    future.add_done_callback(partial(notify_finished, finished[name]))
                    assert started[name].wait(timeout=20)
                initial = _frame(streams[1])
                release["Task-A"].set()
                assert finished["Task-A"].wait(timeout=20)
                replaced = _frame(streams[1])
                release["Task-E"].set()
                release["Task-B"].set()
                assert finished["Task-E"].wait(timeout=20)
                assert finished["Task-B"].wait(timeout=20)
                empty_top = _frame(streams[1])
            finally:
                for event in release.values():
                    event.set()
            for future in futures:
                future.result()
            return initial, replaced, empty_top

    with (
        prefect_test_harness(),
        temporary_settings(updates={"results.local_storage_path": str(tmp_path / "results")}),
    ):
        initial, replaced, empty_top = run()

    def position(frame: str, name: str) -> Tuple[int, int]:
        for row, line in enumerate(frame.splitlines()):
            if name in line:
                return row, line.index(name)
        pytest.fail(f"{name} missing from frame:\n{frame}")

    assert "+1 more active" in initial
    assert position(replaced, "Task-E") == position(initial, "Task-A")
    for name in ("Task-B", "Task-C", "Task-D"):
        assert position(replaced, name) == position(initial, name)
    for name in ("Task-C", "Task-D"):
        assert position(empty_top, name) == position(initial, name)
    assert "Task-A" not in replaced
    assert "Task-E" not in empty_top
    assert "Task-B" not in empty_top
    assert "more active" not in replaced + empty_top


def test_tracking_does_not_invalidate_prefect_cache(
    terminal: TerminalFactory, tmp_path: Path
) -> None:
    """Adding lifecycle hooks reuses the same persisted task result."""
    terminal()
    calls: list[str] = []

    @task(persist_result=True, cache_policy=TASK_SOURCE + INPUTS)
    def discover(name: str) -> str:
        calls.append(name)
        return name

    @flow
    def run(tracked: bool) -> str:
        with progress.discovery_progress():
            future = (
                progress.submit_discovery_task(discover, "Files", "source")
                if tracked
                else discover.submit("source")
            )
            return future.result()

    with (
        prefect_test_harness(),
        temporary_settings(updates={"results.local_storage_path": str(tmp_path / "results")}),
    ):
        assert run(tracked=False) == "source"
        assert run(tracked=True) == "source"

    assert calls == ["source"]


def test_failed_task_clears_slot_and_preserves_terminal_output(
    terminal: TerminalFactory, tmp_path: Path
) -> None:
    """A failed task leaves no live slot and cannot erase a durable warning."""
    streams = terminal()
    ready = Event()
    release = Event()
    finished = Event()
    original_hook_calls: list[str] = []

    def original_hook(*_args: object) -> None:
        original_hook_calls.append("started")

    @task(on_running=[original_hook])
    def failing() -> None:
        progress.discovery_activity("Scanning files")
        ready.set()
        if not release.wait(timeout=20):
            raise TimeoutError("Test task was not released")
        raise ValueError("discovery failed")

    @flow
    def run() -> None:
        with progress.discovery_progress():
            future = progress.submit_discovery_task(failing, "Files")
            future.add_done_callback(lambda _: finished.set())
            try:
                assert ready.wait(timeout=20)
                rich_output._rich_echo("Permission warning", err=True)
            finally:
                release.set()
            assert finished.wait(timeout=20)
            with pytest.raises(ValueError, match="discovery failed"):
                future.result()
            assert "Permission warning" in _visible_screen(streams[1].getvalue())
            assert "Scanning files" not in _frame(streams[1])

    with (
        prefect_test_harness(),
        temporary_settings(updates={"results.local_storage_path": str(tmp_path / "results")}),
    ):
        run()

    assert original_hook_calls == ["started"]


def test_slot_hook_logs_are_only_suppressed_on_console(tmp_path: Path) -> None:
    """Routine hook messages stay in the log without crowding the terminal."""
    logger = logging.getLogger("prefect.task_runs")
    output = StringIO()
    console = logging.StreamHandler(output)
    log_path = tmp_path / "migration.log"
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    previous_level = logger.level
    previous_handlers = logger.handlers[:]
    previous_propagate = logger.propagate
    logger.setLevel(logging.INFO)
    logger.handlers = [console, file_handler]
    logger.propagate = False
    try:
        with progress._coordinate_console_logs():
            logger.info("Hook 'show_discovery_slot' finished running successfully")
            logger.warning("Task warning")
    finally:
        logger.handlers = previous_handlers
        logger.propagate = previous_propagate
        logger.setLevel(previous_level)
        console.close()
        file_handler.close()

    assert output.getvalue().splitlines() == ["Task warning"]
    assert log_path.read_text(encoding="utf-8").splitlines() == [
        "Hook 'show_discovery_slot' finished running successfully",
        "Task warning",
    ]


def test_each_slot_shows_its_own_running_time(
    terminal: TerminalFactory, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Task timers start when each task enters its running state."""
    streams = terminal()
    monkeypatch.setattr(progress, "monotonic", lambda: 100.0)
    ready = {"Files": Event(), "Feeds": Event()}
    release = Event()

    @task
    def discover(name: str) -> None:
        ready[name].set()
        if not release.wait(timeout=20):
            raise TimeoutError("Test tasks were not released")

    @flow
    def run() -> str:
        with progress.discovery_progress():
            first = progress.submit_discovery_task(discover, "Files", "Files")
            try:
                assert ready["Files"].wait(timeout=20)
                monkeypatch.setattr(progress, "monotonic", lambda: 130.0)
                second = progress.submit_discovery_task(discover, "Feeds", "Feeds")
                assert ready["Feeds"].wait(timeout=20)
                monkeypatch.setattr(progress, "monotonic", lambda: 160.0)
                frame = _frame(streams[1])
            finally:
                release.set()
            first.result()
            second.result()
            return frame

    with (
        prefect_test_harness(),
        temporary_settings(updates={"results.local_storage_path": str(tmp_path / "results")}),
    ):
        frame = run()

    assert re.search(r"Files\s+01:00", frame)
    assert re.search(r"Feeds\s+00:30", frame)
