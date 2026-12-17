"""Persisted Prefect task for SLS file discovery."""

import click
from prefect import task

from slcli.migration.connection import resolve_migration_connection
from slcli.migration.files.client import FilesClient
from slcli.migration.files.discovery import discover_files
from slcli.migration.files.models import FileDiscovery
from slcli.migration.flows.task_cache import NAMED_TASK_CACHE_POLICY
from slcli.migration.flows.task_log import log_task_outcome
from slcli.migration.progress import display_progress
from slcli.migration.workspaces import DiscoveredWorkspaces


@task(
    name="discover-files",
    persist_result=True,
    result_serializer="json",
    cache_result_in_memory=False,
    cache_policy=NAMED_TASK_CACHE_POLICY,
    on_completion=[log_task_outcome],
)
@display_progress("Files")
def discover_files_task(
    migration_id: str,
    source_profile: str,
    workspaces: DiscoveredWorkspaces,
) -> FileDiscovery:
    """Discover SLS files in the discovered source workspaces.

    Inputs are references, never credentials. ``migration_id`` is unused by the
    body but scopes the cache key to one migration. Partial discovery raises
    rather than caching an incomplete set of files.
    """
    discovery = discover_files(
        FilesClient(resolve_migration_connection(source_profile)),
        workspaces,
    )
    if discovery.failures:
        failed_workspaces = ", ".join(failure.workspace for failure in discovery.failures)
        raise click.ClickException(
            f"File discovery failed for workspace(s): {failed_workspaces}. "
            "Retry the migration before results are created."
        )
    return discovery
