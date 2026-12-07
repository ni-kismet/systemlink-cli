"""Persisted Prefect tasks that transfer files to the destination in batches."""

import logging
from typing import Dict, List
from urllib.parse import urlparse

from prefect import task
from prefect.cache_policies import INPUTS

from slcli.migration.connection import resolve_migration_connection
from slcli.migration.files.client import FilesClient
from slcli.migration.files.models import (
    DiscoveredFile,
    FileDiscovery,
    FileFailure,
    FileTransfer,
)
from slcli.migration.files.reconciliation import reconcile_files
from slcli.migration.files.transfer import split_into_batches, transfer_batch
from slcli.migration.flows.batching import shared_task_args
from slcli.migration.flows.service import service_task
from slcli.migration.flows.task_log import log_task_outcome
from slcli.migration.workspaces import WorkspaceMapping

_logger = logging.getLogger(__name__)


# Partial outcomes are cached like Test Monitor batches. Interrupted batches
# are not cached and reconcile destination writes before transferring again.
@task(
    name="transfer-file-batch",
    task_run_name="files-{batch}",
    persist_result=True,
    result_serializer="json",
    cache_result_in_memory=False,
    cache_policy=INPUTS,
    on_completion=[log_task_outcome],
)
def transfer_file_batch_task(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    mapping: WorkspaceMapping,
    batch: int,
    files: List[DiscoveredFile],
    source_to_destination_id_map: Dict[str, str],
) -> FileTransfer:
    """Reconcile a batch, then transfer its pending files across mapped workspaces.

    Inputs are references, never credentials. ``migration_id`` scopes the cache key
    to one migration.

    Individual failures are returned with successes; retrying recorded errors
    is separate from resuming an interrupted migration.
    """
    source_connection = resolve_migration_connection(source_profile)
    source = FilesClient(source_connection)
    destination = FilesClient(resolve_migration_connection(destination_profile))
    source_hostname = urlparse(source_connection.base_url).hostname or source_connection.base_url
    reconciliation = reconcile_files(
        destination,
        files,
        source_to_destination_id_map,
        mapping,
        migration_id,
        source_hostname,
    )
    transfer = transfer_batch(
        source,
        destination,
        reconciliation.pending,
        source_to_destination_id_map,
        mapping,
        migration_id,
        source_hostname,
    )
    return FileTransfer(
        transferred=transfer.transferred,
        already_present=reconciliation.accepted + transfer.already_present,
        failures=reconciliation.failures + transfer.failures,
    )


@service_task("transfer-files")
def transfer_files_task(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    files: FileDiscovery,
    mapping: WorkspaceMapping,
) -> FileTransfer:
    """Transfer files in batches and collect partial outcomes without stopping other files.

    Completed batches, including recorded per-file failures, are cached.
    Interrupted or crashed batches reconcile before running again.

    Args:
        migration_id: Migration that scopes task cache keys.
        source_profile: Name of the source profile.
        destination_profile: Name of the destination profile.
        files: Discovered files and their pre-allocated destination IDs.
        mapping: Resolved source-to-destination workspaces.

    Raises:
       ValueError: If the destination is readonly.
    """
    destination = resolve_migration_connection(destination_profile)
    if files.files and destination.readonly:
        raise ValueError(
            f"Cannot transfer files: profile '{destination.profile_name}' is in readonly mode"
        )
    batches = split_into_batches(files)
    if not batches:
        return FileTransfer()

    common = shared_task_args(migration_id, source_profile, destination_profile, mapping)
    intended_ids = [
        {file.id: files.source_to_destination_id_map[file.id] for file in batch}
        for batch in batches
    ]
    futures = transfer_file_batch_task.map(
        *common,
        list(range(len(batches))),
        batches,
        intended_ids,
    )
    transferred = 0
    already_present = 0
    failures: List[FileFailure] = []
    for batch, future in zip(batches, futures):
        future.wait()
        if future.state.is_completed():
            outcome = future.result()
            transferred += outcome.transferred
            already_present += outcome.already_present
            failures.extend(outcome.failures)
            continue
        error = future.state.result(raise_on_failure=False)
        error_type = type(error).__name__ if isinstance(error, BaseException) else "Failed"
        _logger.error("File batch failed before returning an outcome: %s: %s", error_type, error)
        failures.extend(
            FileFailure(id=file.id, workspace=file.workspace, error_type=error_type)
            for file in batch
        )
    return FileTransfer(
        transferred=transferred, already_present=already_present, failures=tuple(failures)
    )
