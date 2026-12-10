"""Tests for logging cached and rerun migration tasks."""

import logging
from types import SimpleNamespace
from typing import Any, cast

import pytest

from slcli.migration.flows.task_log import log_task_outcome


@pytest.mark.parametrize(
    ("state_name", "message"),
    [("Cached", "Cache reused: task=results-1"), ("Completed", "Task ran: task=results-1")],
)
def test_task_outcome_distinguishes_cache_reuse(
    caplog: pytest.LogCaptureFixture, state_name: str, message: str
) -> None:
    with caplog.at_level(logging.INFO, logger="slcli.migration"):
        log_task_outcome(
            cast(Any, None),
            cast(Any, SimpleNamespace(name="results-1")),
            cast(Any, SimpleNamespace(name=state_name)),
        )

    assert caplog.messages == [message]
