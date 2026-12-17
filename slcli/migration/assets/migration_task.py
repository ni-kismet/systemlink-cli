"""Prefect tasks that migrate planned assets in batches."""

import logging
from datetime import datetime, timezone
from typing import Dict, Iterable, List

from prefect import task, unmapped
from prefect.cache_policies import INPUTS, TASK_SOURCE

from slcli.migration.assets.apply import apply_assets
from slcli.migration.assets.client import AssetClient
from slcli.migration.assets.identification import identify
from slcli.migration.assets.models import (
    AssetApplication,
    AssetBatchFailure,
    AssetBatchReconciliation,
    AssetBatchResult,
    AssetDiscovery,
    AssetMigration,
    DiscoveredAsset,
)
from slcli.migration.assets.reconciliation import reconcile_candidates
from slcli.migration.assets.transform import TransformContext
from slcli.migration.assets.writer import AssetWriter, is_already_exists
from slcli.migration.connection import resolve_migration_connection
from slcli.migration.flows.batching import failed_batch_error_type, partition
from slcli.migration.flows.service import service_task
from slcli.migration.flows.task_log import log_task_outcome
from slcli.migration.workspaces import WorkspaceMapping

_logger = logging.getLogger(__name__)


class RetryableAssetBatchError(RuntimeError):
    """Keep a batch with retryable per-asset failures out of Prefect's result cache."""

    def __init__(self, result: AssetBatchResult) -> None:
        """Retain successful and failed per-asset outcomes for the migration summary."""
        self.result = result
        failed = [
            application.source_id
            for application in result.applications
            if _is_retryable(application)
        ]
        super().__init__(f"Retryable asset outcomes: {', '.join(failed)}")


# Prefect only runs this body for an uncached batch. Reconciliation finds
# destination writes left by a batch that was cancelled or crashed.
@task(
    name="migrate-asset-batch",
    task_run_name="assets-{batch}",
    persist_result=True,
    result_serializer="json",
    cache_result_in_memory=False,
    cache_policy=TASK_SOURCE + INPUTS,
    on_completion=[log_task_outcome],
)
def migrate_asset_batch_task(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    destination_workspace_ids: Dict[str, str],
    batch: int,
    assets: List[DiscoveredAsset],
    file_id_map: Dict[str, str],
) -> AssetBatchResult:
    """Reconcile one batch of planned assets with the destination, then write them.

    Args:
        migration_id: Migration whose annotations identify its assets.
        source_profile: Name of the source profile, whose hostname annotates assets.
        destination_profile: Name of the destination profile.
        destination_workspace_ids: Destination workspace IDs by name.
        batch: Index of this batch.
        assets: The batch's planned assets.
        file_id_map: Destination file IDs by source file ID for the batch's files.
    """
    destination_connection = resolve_migration_connection(destination_profile)
    candidates = list(
        AssetClient(destination_connection).query_by_serial_numbers(
            identify(asset).serial_number for asset in assets
        )
    )
    reconciliation = reconcile_candidates(candidates, migration_id, batch, assets)
    applications = apply_assets(
        assets,
        reconciliation,
        {candidate.id: candidate for candidate in candidates},
        AssetWriter(destination_connection),
        TransformContext(
            migration_id=migration_id,
            source_hostname=resolve_migration_connection(source_profile).hostname,
            started_at=datetime.now(timezone.utc).isoformat(),
            destination_workspace_ids=destination_workspace_ids,
            file_id_map=file_id_map,
        ),
    )
    _log_applications(batch, applications)
    result = AssetBatchResult(reconciliation=reconciliation, applications=applications)
    if any(_is_retryable(application) for application in applications):
        # A failed task is not cached, so resume can reconcile its whole batch again.
        # Successful items in that batch are safe to revisit: completed assets skip,
        # created incomplete assets recreate, and accepted-existing assets merge in place.
        raise RetryableAssetBatchError(result)
    return result


def _log_applications(batch: int, applications: Iterable[AssetApplication]) -> None:
    for application in applications:
        _logger.info(
            "Asset applied: batch=%d source=%s action=%s destination=%s conflicts=%s reason=%s",
            batch,
            application.source_id,
            application.action,
            application.destination_id,
            list(application.conflicts),
            application.reason,
        )


@service_task("migrate-assets")
def migrate_assets_task(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    mapping: WorkspaceMapping,
    discovery: AssetDiscovery,
    file_id_map: Dict[str, str],
    batch_size: int,
) -> AssetMigration:
    """Reconcile the included assets with the destination and write them in batch tasks.

    Completed batches are cached. A batch that raises is recorded in the result's
    failures with its assets; the other batches still complete.

    Args:
        migration_id: Migration whose annotations identify its destination assets.
        source_profile: Name of the source profile.
        destination_profile: Name of the destination profile.
        mapping: Resolved source-to-destination workspaces.
        discovery: The planned assets.
        file_id_map: Destination file IDs by source file ID.
        batch_size: Assets per batch task.
    """
    batches = partition(
        [asset for asset in discovery.assets if asset.decision == "include"], batch_size
    )
    if not batches:
        return AssetMigration()
    if resolve_migration_connection(destination_profile).readonly:
        raise ValueError(f"Profile '{destination_profile}' is in readonly mode")
    futures = migrate_asset_batch_task.map(
        unmapped(migration_id),
        unmapped(source_profile),
        unmapped(destination_profile),
        unmapped({w.destination_name: w.destination_id for w in mapping.workspaces}),
        list(range(len(batches))),
        batches,
        [
            {
                file_id: file_id_map[file_id]
                for asset in batch
                for file_id in asset.file_ids
                if file_id in file_id_map
            }
            for batch in batches
        ],
    )
    reconciled: List[AssetBatchReconciliation] = []
    applications: List[AssetApplication] = []
    failures: List[AssetBatchFailure] = []
    for index, (batch, future) in enumerate(zip(batches, futures)):
        future.wait()
        if future.state.is_completed():
            result = future.result()
            reconciled.append(result.reconciliation)
            applications.extend(result.applications)
            continue
        error = future.state.result(raise_on_failure=False)
        if isinstance(error, RetryableAssetBatchError):
            reconciled.append(error.result.reconciliation)
            applications.extend(error.result.applications)
            source_ids = tuple(
                application.source_id
                for application in error.result.applications
                if _is_retryable(application)
            )
            failures.append(
                AssetBatchFailure(
                    batch=index, source_ids=source_ids, error_type=type(error).__name__
                )
            )
            _logger.error(
                "Batch assets[%d] has retryable asset outcomes: %s", index, list(source_ids)
            )
            continue
        error_type = failed_batch_error_type(future)
        _logger.error("Batch assets[%d] failed during reconcile/apply: %s", index, error_type)
        failures.append(
            AssetBatchFailure(
                batch=index, source_ids=tuple(asset.id for asset in batch), error_type=error_type
            )
        )
    return AssetMigration(
        batches=tuple(reconciled),
        applications=tuple(applications),
        failures=tuple(failures),
    )


def _is_retryable(application: AssetApplication) -> bool:
    """Return whether a failed application should be reconciled again on resume."""
    if application.action == "failed":
        return True
    if application.action == "conflict":
        return is_already_exists(application.reason or "")
    return "file-links" in application.conflicts
