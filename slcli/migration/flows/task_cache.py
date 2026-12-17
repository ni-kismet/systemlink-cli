"""Cache policy isolating persisted tasks by their unique Prefect names."""

from typing import Any, Dict

from prefect.cache_policies import INPUTS, TASK_SOURCE, CachePolicy
from prefect.context import TaskRunContext


def _task_name(context: TaskRunContext, _inputs: Dict[str, Any]) -> str:
    return context.task.name


NAMED_TASK_CACHE_POLICY = TASK_SOURCE + INPUTS + CachePolicy.from_cache_key_fn(_task_name)
