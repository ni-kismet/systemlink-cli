"""Shared fixtures for migration unit tests."""

from typing import Any, Callable
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def submitted_task() -> Callable[[Callable[..., Any]], MagicMock]:
    """Wrap a synchronous fake as a completed Prefect task."""

    def make_task(function: Callable[..., Any]) -> MagicMock:
        task = MagicMock()
        future = task.submit.return_value
        future.state.is_final.return_value = True

        def submit(*args: Any) -> MagicMock:
            future.result.return_value = function(*args)
            return future

        task.submit.side_effect = submit
        return task

    return make_task
