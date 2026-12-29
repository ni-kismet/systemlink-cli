"""Shared helpers for migration flow tests."""

from typing import Any, Callable
from unittest.mock import MagicMock


def submitted_task(function: Callable[..., Any]) -> MagicMock:
    """Wrap a synchronous fake as a completed Prefect task."""
    task = MagicMock()
    future = task.submit.return_value
    future.state.is_final.return_value = True

    def submit(*args: Any) -> MagicMock:
        future.result.return_value = function(*args)
        return future

    task.submit.side_effect = submit
    return task
