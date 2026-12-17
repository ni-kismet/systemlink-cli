"""Persisted Prefect task for diffing SLS files."""

from typing import Dict

from prefect import task
from prefect.cache_policies import INPUTS, TASK_SOURCE

from slcli.migration.connection import resolve_migration_connection
from slcli.migration.diff import (
    DiffScope,
    ResourceDiff,
    classify,
    migrated_copy,
    resource_diff,
    scan_destination,
)
from slcli.migration.files.client import FilesClient
from slcli.migration.files.models import DiscoveredFile, FileDiscovery
from slcli.migration.flows.task_log import log_task_outcome


@task(
    name="diff-files",
    persist_result=True,
    result_serializer="json",
    cache_result_in_memory=False,
    cache_policy=TASK_SOURCE + INPUTS,
    on_completion=[log_task_outcome],
)
def diff_files_task(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    discovery: FileDiscovery,
    destination_workspace_ids: Dict[str, str],
) -> ResourceDiff:
    """Diff discovered files with their destination copies.

    Args:
        migration_id: Diff run that scopes the task cache key.
        source_profile: Name of the source profile, which identifies migrated files.
        destination_profile: Name of the destination profile, which is only read.
        discovery: Persisted file discovery.
        destination_workspace_ids: Existing destination workspace IDs by source name.
    """
    scope = DiffScope(
        resolve_migration_connection(source_profile).hostname, destination_workspace_ids
    )
    destination = FilesClient(resolve_migration_connection(destination_profile))
    scan = scan_destination(discovery.files, scope, destination.query_files, migrated_copy)
    return resource_diff(classify(discovery.files, scan, _file_name), scan)


def _file_name(file: DiscoveredFile) -> str:
    return file.name or file.id
