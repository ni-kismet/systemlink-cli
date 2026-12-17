"""Persisted Prefect task for SLS file planning."""

from typing import Dict

from prefect import task

from slcli.migration.connection import resolve_migration_connection
from slcli.migration.files.client import FilesClient
from slcli.migration.files.models import FileDiscovery
from slcli.migration.files.planning import plan_files
from slcli.migration.flows.task_cache import NAMED_TASK_CACHE_POLICY
from slcli.migration.flows.task_log import log_task_outcome
from slcli.migration.global_reconciliation import ReconciliationScope
from slcli.migration.progress import display_progress


@task(
    name="plan-files",
    persist_result=True,
    result_serializer="json",
    cache_result_in_memory=False,
    cache_policy=NAMED_TASK_CACHE_POLICY,
    on_completion=[log_task_outcome],
)
@display_progress("Planning files")
def plan_files_task(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    discovery: FileDiscovery,
    destination_workspace_ids: Dict[str, str],
) -> FileDiscovery:
    """Reconcile discovered files with earlier migrations and plan their destination IDs.

    Args:
        migration_id: Migration that plans the files and scopes the task cache key.
        source_profile: Name of the source profile, which identifies migrated files.
        destination_profile: Name of the destination profile, which is only read.
        discovery: Persisted file discovery.
        destination_workspace_ids: Existing destination workspace IDs by source name.
    """
    return plan_files(
        FilesClient(resolve_migration_connection(destination_profile)),
        discovery,
        ReconciliationScope(
            migration_id=migration_id,
            source_hostname=resolve_migration_connection(source_profile).hostname,
            destination_workspace_ids=destination_workspace_ids,
        ),
    )
