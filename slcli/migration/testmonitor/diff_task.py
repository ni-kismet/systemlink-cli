"""Persisted Prefect task for diffing Test Monitor resources."""

from typing import Dict

from prefect import task
from prefect.cache_policies import INPUTS, TASK_SOURCE

from slcli.migration.connection import resolve_migration_connection
from slcli.migration.diff import DiffScope
from slcli.migration.files.client import FilesClient
from slcli.migration.flows.task_log import log_task_outcome
from slcli.migration.testmonitor.client import TestMonitorClient
from slcli.migration.testmonitor.diff import TestMonitorDiff, diff_test_monitor
from slcli.migration.testmonitor.models import TestMonitorDiscovery


@task(
    name="diff-test-monitor",
    persist_result=True,
    result_serializer="json",
    cache_result_in_memory=False,
    cache_policy=TASK_SOURCE + INPUTS,
    on_completion=[log_task_outcome],
)
def diff_test_monitor_task(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    discovery: TestMonitorDiscovery,
    destination_workspace_ids: Dict[str, str],
) -> TestMonitorDiff:
    """Diff discovered Test Monitor resources with their destination copies.

    Args:
        migration_id: Diff run that scopes the task cache key.
        source_profile: Name of the source profile, which identifies migrated resources.
        destination_profile: Name of the destination profile, which is only read.
        discovery: Persisted Test Monitor discovery.
        destination_workspace_ids: Existing destination workspace IDs by source name.
    """
    source = resolve_migration_connection(source_profile)
    destination = resolve_migration_connection(destination_profile)
    return diff_test_monitor(
        TestMonitorClient(source),
        TestMonitorClient(destination),
        FilesClient(destination),
        discovery,
        DiffScope(source.hostname, destination_workspace_ids),
    )
