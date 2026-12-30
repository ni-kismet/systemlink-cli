"""Helpers shared by every resource type that migrates in batches."""

import logging
from typing import Any, Callable, Iterable, List, Protocol, Sequence, Tuple, TypeVar

from prefect import allow_failure, unmapped
from prefect.futures import PrefectFuture, PrefectFutureList

from slcli.migration.interrupt import wait_for_task
from slcli.migration.testmonitor.models import BatchResult, FailedItem
from slcli.migration.workspaces import WorkspaceMapping

_T = TypeVar("_T")
_logger = logging.getLogger(__name__)


class Identified(Protocol):
    """An item that reports failures by its source ID."""

    @property
    def id(self) -> str:
        """Return the source ID."""
        ...


def partition(items: Sequence[_T], size: int) -> List[List[_T]]:
    """Split items into stable, ordered batches of at most ``size``."""
    if size < 1:
        raise ValueError("batch size must be at least 1")
    return [list(items[start : start + size]) for start in range(0, len(items), size)]


def partition_by_weight(
    items: Sequence[_T], max_weight: int, weight: Callable[[_T], int]
) -> List[List[_T]]:
    """Split items into ordered batches whose total weight stays within ``max_weight``.

    An item heavier than ``max_weight`` forms a batch of its own.
    """
    if max_weight < 1:
        raise ValueError("batch weight must be at least 1")
    batches: List[List[_T]] = []
    current: List[_T] = []
    current_weight = 0
    for item in items:
        item_weight = weight(item)
        if current and current_weight + item_weight > max_weight:
            batches.append(current)
            current, current_weight = [], 0
        current.append(item)
        current_weight += item_weight
    if current:
        batches.append(current)
    return batches


def failed_batch_error_type(future: PrefectFuture[Any]) -> str:
    """Return the exception type that failed a batch, or "Failed" when there is none."""
    error = future.state.result(raise_on_failure=False)
    return type(error).__name__ if isinstance(error, BaseException) else "Failed"


def gather_batches(
    resource: str,
    batches: Sequence[Sequence[Identified]],
    futures: PrefectFutureList[BatchResult],
) -> List[BatchResult]:
    """Wait for every batch; a batch that raised reports all of its items as failed."""
    outcomes: List[BatchResult] = []
    for index, (batch, future) in enumerate(zip(batches, futures)):
        wait_for_task(future)
        if future.state.is_completed():
            outcomes.append(future.result())
            continue
        error_type = failed_batch_error_type(future)
        _logger.error("Batch %s[%d] failed before migrating: %s", resource, index, error_type)
        outcomes.append(
            BatchResult(
                resource=resource,
                batch=index,
                failed=tuple(
                    FailedItem(source_id=item.id, stage="batch", error_type=error_type)
                    for item in batch
                ),
            )
        )
    return outcomes


def after_all(futures: Iterable[PrefectFuture[Any]]) -> List[Any]:
    """Return ``wait_for`` dependencies that are met once every future finishes.

    Unlike plain futures, these are met by failed and crashed futures too.
    """
    # Prefect accepts allow_failure in wait_for but does not annotate it.
    return [allow_failure(future) for future in futures]


def shared_task_args(
    migration_id: str, source_profile: str, destination_profile: str, mapping: WorkspaceMapping
) -> Tuple[Any, ...]:
    """Return the leading arguments every batch task receives.

    ``Task.map`` iterates sequence arguments; ``unmapped`` passes these unchanged
    to every batch instead.
    """
    return (
        unmapped(migration_id),
        unmapped(source_profile),
        unmapped(destination_profile),
        unmapped(mapping),
    )
