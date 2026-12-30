"""Prefect tasks that migrate planned assets in batches."""

import logging
from typing import List

from prefect import task, unmapped
from prefect.cache_policies import INPUTS

from slcli.migration.assets.client import AssetClient
from slcli.migration.assets.models import (
    AssetBatchFailure,
    AssetBatchReconciliation,
    AssetDiscovery,
    AssetMigration,
    DiscoveredAsset,
)
from slcli.migration.assets.reconciliation import reconcile_batch
from slcli.migration.connection import resolve_migration_connection
from slcli.migration.flows.batching import failed_batch_error_type, partition
from slcli.migration.flows.service import service_task
from slcli.migration.flows.task_log import log_task_outcome
from slcli.migration.interrupt import wait_for_task

_logger = logging.getLogger(__name__)


# Prefect only runs this body for an uncached batch. Reconciliation finds
# destination writes left by a batch that was cancelled or crashed.
@task(
    name="migrate-asset-batch",
    task_run_name="assets-{batch}",
    persist_result=True,
    result_serializer="json",
    cache_result_in_memory=False,
    cache_policy=INPUTS,
    on_completion=[log_task_outcome],
)
def migrate_asset_batch_task(
    migration_id: str,
    destination_profile: str,
    batch: int,
    assets: List[DiscoveredAsset],
) -> AssetBatchReconciliation:
    """Find what this migration already wrote for one batch of planned assets."""
    destination = AssetClient(resolve_migration_connection(destination_profile))
    return reconcile_batch(destination, migration_id, batch, assets)


@service_task("migrate-assets")
def migrate_assets_task(
    migration_id: str,
    destination_profile: str,
    discovery: AssetDiscovery,
    batch_size: int,
) -> AssetMigration:
    """Reconcile the included assets with the destination in batch tasks.

    Completed batches are cached. A batch that raises is recorded in the result's
    failures with its assets; the other batches still complete.

    Args:
        migration_id: Migration whose annotations identify its destination assets.
        destination_profile: Name of the destination profile.
        discovery: The planned assets.
        batch_size: Assets per batch task.
    """
    batches = partition(
        [asset for asset in discovery.assets if asset.decision == "include"], batch_size
    )
    if not batches:
        return AssetMigration()
    futures = migrate_asset_batch_task.map(
        unmapped(migration_id),
        unmapped(destination_profile),
        list(range(len(batches))),
        batches,
    )
    reconciled: List[AssetBatchReconciliation] = []
    failures: List[AssetBatchFailure] = []
    for index, (batch, future) in enumerate(zip(batches, futures)):
        wait_for_task(future)
        if future.state.is_completed():
            reconciled.append(future.result())
            continue
        error_type = failed_batch_error_type(future)
        _logger.error("Batch assets[%d] failed before reconciling: %s", index, error_type)
        failures.append(
            AssetBatchFailure(
                batch=index, source_ids=tuple(asset.id for asset in batch), error_type=error_type
            )
        )
    return AssetMigration(batches=tuple(reconciled), failures=tuple(failures))
