"""Persisted Prefect task for Test Monitor planning."""

from typing import Dict

from prefect import task

from slcli.migration.connection import resolve_migration_connection
from slcli.migration.flows.task_cache import NAMED_TASK_CACHE_POLICY
from slcli.migration.flows.task_log import log_task_outcome
from slcli.migration.global_reconciliation import ReconciliationScope
from slcli.migration.progress import display_progress
from slcli.migration.testmonitor.client import TestMonitorClient
from slcli.migration.testmonitor.models import TestMonitorDiscovery
from slcli.migration.testmonitor.planning import plan_test_monitor


@task(
    name="plan-test-monitor",
    persist_result=True,
    result_serializer="json",
    cache_result_in_memory=False,
    cache_policy=NAMED_TASK_CACHE_POLICY,
    on_completion=[log_task_outcome],
)
@display_progress("Planning Test Monitor")
def plan_test_monitor_task(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    discovery: TestMonitorDiscovery,
    destination_workspace_ids: Dict[str, str],
) -> TestMonitorDiscovery:
    """Reconcile discovered Test Monitor resources with earlier migrations.

    Args:
        migration_id: Migration that plans the resources and scopes the task cache key.
        source_profile: Name of the source profile, which identifies migrated resources.
        destination_profile: Name of the destination profile, which is only read.
        discovery: Persisted Test Monitor discovery.
        destination_workspace_ids: Existing destination workspace IDs by source name.
    """
    return plan_test_monitor(
        TestMonitorClient(resolve_migration_connection(destination_profile)),
        discovery,
        ReconciliationScope(
            migration_id=migration_id,
            source_hostname=resolve_migration_connection(source_profile).hostname,
            destination_workspace_ids=destination_workspace_ids,
        ),
    )
