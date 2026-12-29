"""Tests for migration service tasks."""

import threading
import time
from collections import Counter
from collections.abc import Generator
from typing import Dict, List, Optional

import pytest
from prefect import flow, task
from prefect.settings import PREFECT_TASKS_RUNNER_THREAD_POOL_MAX_WORKERS, temporary_settings
from prefect.task_runners import ThreadPoolTaskRunner
from prefect.testing.utilities import prefect_test_harness
from prefect.transactions import CommitMode, get_transaction

from slcli.migration.flows.service import service_task
from slcli.migration.interrupt import wait_for_task


@pytest.fixture(scope="module", autouse=True)
def prefect_api() -> Generator[None, None, None]:
    """Run service subflows against a temporary Prefect server."""
    with prefect_test_harness():
        yield


def test_service_body_runs_in_an_eager_transaction() -> None:
    """Batch results commit when each batch finishes, not when the service does."""

    @service_task("probe")
    def probe() -> Optional[CommitMode]:
        txn = get_transaction()
        return txn.commit_mode if txn else None

    assert probe.fn() == CommitMode.EAGER


@pytest.mark.parametrize("max_parallel", [1, 2])
def test_each_service_limits_its_own_batches_without_blocking_others(max_parallel: int) -> None:
    """A service whose batches fill its pool does not stop another service from finishing."""
    lock = threading.Lock()
    active: Counter[str] = Counter()
    peak: Dict[str, int] = {}
    quick_finished = threading.Event()

    @task
    def batch(service: str) -> bool:
        with lock:
            active[service] += 1
            peak[service] = max(peak.get(service, 0), active[service])
        unblocked = quick_finished.wait(timeout=30) if service == "blocked" else True
        time.sleep(0.2)
        with lock:
            active[service] -= 1
        return unblocked

    def run_batches(service: str) -> List[bool]:
        futures = [batch.submit(service) for _ in range(4)]
        for future in futures:
            wait_for_task(future)
        return [future.result() for future in futures]

    blocked = service_task("blocked")(run_batches)
    quick = service_task("quick")(run_batches)

    @flow(task_runner=ThreadPoolTaskRunner(max_workers=2))  # type: ignore[arg-type]
    def migrate() -> List[bool]:
        blocked_future = blocked.submit("blocked")
        quick.submit("quick").result()
        quick_finished.set()
        return blocked_future.result()

    with temporary_settings({PREFECT_TASKS_RUNNER_THREAD_POOL_MAX_WORKERS: max_parallel}):
        assert migrate() == [True] * 4

    assert peak == {"blocked": max_parallel, "quick": max_parallel}
