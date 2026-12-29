"""Service tasks: one Prefect task per resource type that runs its own batch tasks."""

import functools
from typing import Any, Callable, ParamSpec, TypeVar, cast

from prefect import Task, flow, task
from prefect.cache_policies import NO_CACHE
from prefect.futures import PrefectFuture
from prefect.task_runners import TaskRunner, ThreadPoolTaskRunner
from prefect.transactions import CommitMode, transaction

_P = ParamSpec("_P")
_R = TypeVar("_R")


def service_task(name: str) -> Callable[[Callable[_P, _R]], Task[_P, _R]]:
    """Declare the task that migrates one resource type through batch tasks.

    The body runs in a subflow with its own thread pool, so one resource type's
    queued batches do not hold back another's, and a service waiting for its batches
    never occupies a thread they need. Prefect's thread pool setting sizes the pool.

    The body runs in an eager transaction. By default, nested task results are
    staged in the parent task's transaction and discarded if the parent does not
    finish, so a resumed run would migrate completed batches again. Eager commits
    persist each batch result as soon as that batch finishes.

    Args:
        name: Prefect task name.
    """

    def decorate(fn: Callable[_P, _R]) -> Task[_P, _R]:
        @functools.wraps(fn)
        def run_in_subflow(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            # The subflow takes no parameters because Prefect limits parameter size.
            def run_batches() -> _R:
                with transaction(commit_mode=CommitMode.EAGER):
                    return fn(*args, **kwargs)

            # The flow decorator's annotation does not accept ThreadPoolTaskRunner's future type.
            runner = cast(TaskRunner[PrefectFuture[Any]], ThreadPoolTaskRunner())
            return flow(name=f"{name}-batches", task_runner=runner)(run_batches)()

        # Batch tasks are the unit of caching; the service only composes them.
        service: Task[_P, _R] = task(name=name, cache_policy=NO_CACHE)(run_in_subflow)
        return service

    return decorate
