"""Log whether each persisted migration task reused its cached result or ran."""

import logging
from typing import Any

from prefect import Task
from prefect.client.schemas.objects import State, TaskRun

_logger = logging.getLogger("slcli.migration")


def log_task_outcome(task: Task[Any, Any], task_run: TaskRun, state: State[Any]) -> None:
    """Log a completed task run as reusing its cached result or as having run.

    Use as an ``on_completion`` hook on every persisted task, so a resumed run's
    log shows which work was reused and which ran again.
    """
    if state.name == "Cached":
        _logger.info("Cache reused: task=%s", task_run.name)
    else:
        _logger.info("Task ran: task=%s", task_run.name)
