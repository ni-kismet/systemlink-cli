"""Tests for migration run logging."""

import logging
from pathlib import Path

import pytest

from slcli.migration.run_log import run_log


def test_run_log_routes_prefect_and_restores_logging_on_failure(tmp_path: Path) -> None:
    """Prefect and migration logs go to the run file, even when execution fails."""
    log_path = tmp_path / "migration.log"
    loggers = [
        logging.getLogger(name)
        for name in ("slcli.migration", "prefect", "prefect._internal", "prefect.extra")
    ]
    before = [(logger.handlers[:], logger.propagate, logger.level) for logger in loggers]

    with pytest.raises(RuntimeError, match="failed"):
        with run_log(log_path):
            logging.getLogger("slcli.migration").info("migration message")
            logging.getLogger("prefect.test").warning("flow message")
            logging.getLogger("prefect._internal").error("internal message")
            logging.getLogger("prefect.extra").warning("extra message")
            raise RuntimeError("failed")

    log = log_path.read_text(encoding="utf-8")
    assert all(
        message in log
        for message in ("migration message", "flow message", "internal message", "extra message")
    )
    assert [(logger.handlers[:], logger.propagate, logger.level) for logger in loggers] == before
