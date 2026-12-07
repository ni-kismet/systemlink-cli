"""Configure migration and Prefect logging for a run."""

import logging
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from slcli.migration.tls_warnings import bounded_tls_warnings

_logger = logging.getLogger("slcli.migration")


@contextmanager
def run_log(log_path: Path) -> Generator[None, None, None]:
    """Write migration and Prefect logs to the run directory for the duration of the run."""
    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    previous_level = _logger.level
    previous_propagate = _logger.propagate
    prefect_loggers = [
        logging.getLogger(name) for name in ("prefect", "prefect.extra", "prefect._internal")
    ]
    previous_prefect = [(logger.handlers[:], logger.propagate) for logger in prefect_loggers]
    _logger.addHandler(handler)
    _logger.setLevel(logging.INFO)
    _logger.propagate = False
    for logger in prefect_loggers:
        logger.handlers = [handler]
        logger.propagate = False
    try:
        with bounded_tls_warnings():
            yield
    finally:
        for logger, (handlers, propagate) in zip(prefect_loggers, previous_prefect):
            logger.handlers = handlers
            logger.propagate = propagate
        _logger.removeHandler(handler)
        _logger.setLevel(previous_level)
        _logger.propagate = previous_propagate
        handler.close()
