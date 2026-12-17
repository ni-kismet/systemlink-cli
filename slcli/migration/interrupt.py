"""Cooperative migration interruption and emergency shutdown."""

import logging
import os
import signal
import threading
import time
from concurrent.futures import Future
from contextvars import ContextVar
from pathlib import Path
from types import FrameType
from typing import Callable, Literal, Optional, TypeVar

import click
import psutil
from prefect.futures import PrefectFuture

from slcli.migration.prefect_server import ManagedPrefectServer
from slcli.utils import ExitCodes

_logger = logging.getLogger("slcli.migration")
_cancellation_event_context: ContextVar[Optional[threading.Event]] = ContextVar(
    "migration_cancellation_event", default=None
)
_T = TypeVar("_T")


class MigrationInterruptedError(Exception):
    """A migration was interrupted by the user."""


ResumeCommand = Literal["run", "plan", "diff"]


def resume_hint(migration_id: str, command: ResumeCommand) -> str:
    """Return how to continue after an interruption."""
    if command == "diff":
        return "Start a new diff with: slcli migrate diff"
    return f"Resume with: slcli migrate {command} --migration-id {migration_id}"


def cancel_requested() -> bool:
    """Return whether the current migration was interrupted."""
    cancellation_event = _cancellation_event_context.get()
    return cancellation_event is not None and cancellation_event.is_set()


def raise_if_interrupted() -> None:
    """Stop migration work at a cancellation checkpoint."""
    if cancel_requested():
        raise MigrationInterruptedError("Migration interrupted")


def wait_for_task(future: PrefectFuture[_T]) -> None:
    """Wait for a Prefect task while checking for interruption."""
    while True:
        raise_if_interrupted()
        if future.state.is_final():
            return
        future.wait(timeout=0.1)


def _hard_stop(server: Optional[ManagedPrefectServer], migration_id: str) -> None:
    try:
        if server is not None:
            server.kill()
        _logger.warning("Terminated: migration=%s", migration_id)
        click.echo("\nStopping immediately.", err=True)
    except (OSError, psutil.Error) as exc:
        click.echo(f"Emergency shutdown failed: {exc}", err=True)
    finally:
        os._exit(ExitCodes.INTERRUPTED)


def run_interruptible_worker_thread(
    work: Callable[[], _T],
    migration_id: str,
    resume_command: ResumeCommand,
    server: Optional[ManagedPrefectServer],
    log_path: Path,
) -> _T:
    """Run migration work while the main thread handles Ctrl+C.

    The first interrupt asks the flow to stop at a checkpoint. A second interrupt
    kills the owned server and exits without waiting for active batches.

    Prefect's synchronous thread-pool shutdown can block Python signal delivery
    on Windows. Keep that work off the main thread so the second interrupt is
    still handled. Prefect copies the worker's context into its task threads;
    those contexts share the same cancellation event.

    Raises:
        click.ClickException: If called outside the main thread, where Python
            cannot install the signal handler.
    """
    if threading.current_thread() is not threading.main_thread():
        raise click.ClickException("Migration must run on the main thread to handle Ctrl+C safely.")

    cancellation_event = threading.Event()
    worker_result: Future[_T] = Future()
    interrupt_count = 0

    def handle_interrupt(signum: int, frame: Optional[FrameType]) -> None:
        nonlocal interrupt_count
        interrupt_count += 1

    def run_worker() -> None:
        context_token = _cancellation_event_context.set(cancellation_event)
        try:
            worker_result.set_result(work())
        except BaseException as exc:
            worker_result.set_exception(exc)
        finally:
            _cancellation_event_context.reset(context_token)

    previous_handler = signal.signal(signal.SIGINT, handle_interrupt)
    try:
        threading.Thread(target=run_worker, daemon=True).start()
        # Poll so signal handling stays responsive while the worker may block on teardown.
        while True:
            if interrupt_count > 0 and not cancellation_event.is_set():
                cancellation_event.set()
                _logger.warning("Interrupted: migration=%s", migration_id)
                click.echo(
                    "\nStopping migration; active batches may take time to finish. "
                    "Press Ctrl+C again to stop immediately.",
                    err=True,
                )
                click.echo(resume_hint(migration_id, resume_command), err=True)
                click.echo(f"Log: {log_path}", err=True)
            if interrupt_count >= 2:
                _hard_stop(server, migration_id)
            if worker_result.done():
                break
            time.sleep(0.1)
        value = worker_result.result()
        # The worker's context is separate, so check its shared event here.
        if cancellation_event.is_set():
            raise MigrationInterruptedError("Migration interrupted")
        return value
    finally:
        signal.signal(signal.SIGINT, previous_handler)
