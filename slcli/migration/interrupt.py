"""Stop a migration on Ctrl+C, and stop immediately on a second Ctrl+C."""

import logging
import os
import signal
import threading
from collections.abc import Generator
from contextlib import contextmanager
from types import FrameType
from typing import Literal, Optional

import click

from slcli.utils import ExitCodes

_logger = logging.getLogger("slcli.migration")


def resume_hint(migration_id: str, command: Literal["run", "plan"]) -> str:
    """Return the command that resumes a migration."""
    return f"Resume with: slcli migrate {command} --migration-id {migration_id}"


@contextmanager
def stop_on_interrupt(
    migration_id: str, resume_command: Literal["run", "plan"]
) -> Generator[None, None, None]:
    """Stop the run on the first Ctrl+C and exit immediately on the second.

    The first Ctrl+C raises ``KeyboardInterrupt`` so the run and its Prefect server
    stop normally; in-flight batches are not drained. A second Ctrl+C while stopping
    exits the process at once. Either way, completed tasks stay cached for resume.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    interrupted = False

    def handle(signum: int, frame: Optional[FrameType]) -> None:
        nonlocal interrupted
        if not interrupted:
            interrupted = True
            click.echo(
                "\nStopping the migration. Press Ctrl+C again to stop immediately.", err=True
            )
            raise KeyboardInterrupt
        _logger.warning("Terminated: migration=%s", migration_id)
        click.echo(f"\nStopped immediately. {resume_hint(migration_id, resume_command)}", err=True)
        os._exit(ExitCodes.INTERRUPTED)

    previous = signal.signal(signal.SIGINT, handle)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)
