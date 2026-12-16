"""Transient migration activity, elapsed time, and resource counts."""

import logging
import threading
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from time import monotonic
from typing import Callable, Dict, Optional, ParamSpec, TypeVar
from uuid import UUID

from prefect.context import TaskRunContext
from rich.box import ASCII
from rich.console import Console, ConsoleOptions, RenderResult
from rich.panel import Panel
from rich.spinner import Spinner
from rich.table import Table
from rich.text import Text

from slcli.rich_output import can_render_live, live_output, suspend_live_output

_P = ParamSpec("_P")
_T = TypeVar("_T")


@dataclass
class _ProgressTask:
    label: str
    started_at: float
    activity: str = "..."
    counts: Dict[str, int] = field(default_factory=dict)


def _elapsed(started_at: float) -> str:
    seconds = int(monotonic() - started_at)
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


class _Progress:
    def __init__(self, counts_label: str) -> None:
        self.lock = threading.RLock()
        self.activity = "..."
        self.counts: Dict[str, int] = {}
        self.counts_label = counts_label
        self.spinner = Spinner("line")
        self.started_at = monotonic()
        self.tasks: Dict[UUID, _ProgressTask] = {}
        self.slots: list[Optional[UUID]] = []
        self.columns = 0

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        table = Table.grid(expand=True)
        table.add_column(no_wrap=True, overflow="crop")
        timer = _elapsed(self.started_at)
        columns = 3 if options.max_width >= 96 else 2 if options.max_width >= 60 else 1
        activity = Table.grid(expand=True, padding=(0, 1))
        activity.add_column(no_wrap=True, overflow="crop", ratio=1)
        activity.add_column(justify="right", width=len(timer), style="dim", no_wrap=True)
        with self.lock:
            self.spinner.update(text=Text(self.activity, overflow="crop", no_wrap=True))
            activity.add_row(self.spinner, timer)
            table.add_row(activity)
            counts = ", ".join(f"{count:,} {label}" for label, count in self.counts.items())
            if self.columns != columns:
                self.columns = columns
                self.slots = [None] * (columns * 2)
            self.slots = [task_id if task_id in self.tasks else None for task_id in self.slots]
            assigned = {task_id for task_id in self.slots if task_id is not None}
            for task_id in self.tasks:
                if task_id not in assigned and None in self.slots:
                    self.slots[self.slots.index(None)] = task_id
            visible: list[Optional[_ProgressTask]] = []
            for slot_id in self.slots:
                task = self.tasks.get(slot_id) if slot_id is not None else None
                visible.append(
                    _ProgressTask(task.label, task.started_at, task.activity, dict(task.counts))
                    if task is not None
                    else None
                )
            overflow = len(self.tasks) - sum(task is not None for task in visible)
        if any(visible):
            slots = Table.grid(expand=True, padding=(0, 1))
            for _ in range(columns):
                slots.add_column(ratio=1)
            last_slot = max(index for index, task in enumerate(visible) if task is not None)
            for row in range(0, last_slot + 1, columns):
                panels = []
                for slot in visible[row : row + columns]:
                    if slot is None:
                        panels.append(Panel(Text("\n\n"), box=ASCII, padding=(0, 0)))
                        continue
                    heading = Table.grid(expand=True)
                    heading.add_column(no_wrap=True, overflow="crop", ratio=1)
                    heading.add_column(justify="right", no_wrap=True)
                    heading.add_row(slot.label, _elapsed(slot.started_at))
                    content = Table.grid(expand=True)
                    content.add_column(no_wrap=True, overflow="crop")
                    content.add_row(heading)
                    summary = ", ".join(f"{count:,} {name}" for name, count in slot.counts.items())
                    content.add_row(Text(slot.activity, no_wrap=True, overflow="crop"))
                    content.add_row(Text(summary, no_wrap=True, overflow="crop"))
                    panels.append(Panel(content, box=ASCII, padding=(0, 0)))
                slots.add_row(*panels)
            table.add_row(slots)
        if overflow:
            table.add_row(f"+{overflow} more active")
        if counts:
            table.add_row(Text(f"{self.counts_label}: {counts}", overflow="crop", no_wrap=True))
        yield table


_progress: ContextVar[Optional[_Progress]] = ContextVar("migration_progress", default=None)


def _register_running_task(progress: _Progress, task_run_id: UUID, label: str) -> None:
    with progress.lock:
        progress.tasks[task_run_id] = _ProgressTask(label, monotonic())


def _unregister_completed_task(progress: _Progress, task_run_id: UUID) -> None:
    with progress.lock:
        progress.tasks.pop(task_run_id, None)


class _ConsoleHandler(logging.Handler):
    def __init__(self, original: logging.Handler) -> None:
        super().__init__(original.level)
        self.original = original

    def emit(self, record: logging.LogRecord) -> None:
        with suspend_live_output():
            self.original.handle(record)


@contextmanager
def _coordinate_console_logs() -> Generator[None, None, None]:
    loggers = [logging.getLogger()] + [
        logger
        for logger in list(logging.root.manager.loggerDict.values())
        if isinstance(logger, logging.Logger)
    ]
    replacements = []
    for logger in loggers:
        for handler in list(logger.handlers):
            if isinstance(handler, logging.StreamHandler) and not isinstance(
                handler, logging.FileHandler
            ):
                wrapper = _ConsoleHandler(handler)
                index = logger.handlers.index(handler)
                logger.handlers[index] = wrapper
                replacements.append((logger, wrapper, handler))
    try:
        yield
    finally:
        for logger, wrapper, handler in replacements:
            if wrapper in logger.handlers:
                logger.handlers[logger.handlers.index(wrapper)] = handler
            wrapper.close()


@contextmanager
def migration_progress(*, counts_label: str) -> Generator[None, None, None]:
    """Show migration activity only when both output streams are interactive.

    Task contexts share display state, not task inputs or persisted results. The
    caller supplies the label for the stage's resource counts.

    Args:
        counts_label: Label displayed before the reported resource counts.
    """
    if not can_render_live():
        yield
        return
    progress = _Progress(counts_label)
    token = _progress.set(progress)
    try:
        with _coordinate_console_logs(), live_output(lambda: progress):
            yield
    finally:
        _progress.reset(token)


def progress_activity(activity: str) -> None:
    """Set the current operation without implying completion."""
    progress = _progress.get()
    if progress is not None:
        with progress.lock:
            context = TaskRunContext.get()
            running = progress.tasks.get(context.task_run.id) if context else None
            if running is None:
                progress.activity = activity
            else:
                running.activity = activity


def progress_counts(**counts: int) -> None:
    """Report absolute counts, placing the latest updates before earlier counts."""
    progress = _progress.get()
    if progress is not None:
        with progress.lock:
            progress.counts = counts | {
                label: count for label, count in progress.counts.items() if label not in counts
            }
            context = TaskRunContext.get()
            running = progress.tasks.get(context.task_run.id) if context else None
            if running is not None:
                running.counts.update(counts)


def display_progress(label: str) -> Callable[[Callable[_P, _T]], Callable[_P, _T]]:
    """Decorate a Prefect task so its progress is displayed in the live region."""

    def decorate(func: Callable[_P, _T]) -> Callable[_P, _T]:
        @wraps(func)
        def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _T:
            progress = _progress.get()
            if progress is None:
                return func(*args, **kwargs)

            context = TaskRunContext.get()
            if context is None:
                raise RuntimeError("Progress tracking requires a Prefect task run")

            task_run_id = context.task_run.id
            _register_running_task(progress, task_run_id, label)
            try:
                return func(*args, **kwargs)
            finally:
                _unregister_completed_task(progress, task_run_id)

        return wrapper

    return decorate
