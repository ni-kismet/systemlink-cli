"""Prefect tasks that migrate planned assets in batches."""

import logging
from pathlib import Path
from typing import Dict, List, Tuple

from prefect import task, unmapped
from prefect.cache_policies import INPUTS

from slcli.migration.assets.client import AssetClient
from slcli.migration.assets.identification import identify
from slcli.migration.assets.models import (
    AssetBatchFailure,
    AssetDiscovery,
    AssetMigration,
    AssetReconciliation,
    DiscoveredAsset,
)
from slcli.migration.assets.ownership import load_checkpoints
from slcli.migration.assets.reconciliation import batch_assets, reconcile_assets
from slcli.migration.connection import resolve_migration_connection
from slcli.migration.flows.batching import failed_batch_error_type
from slcli.migration.flows.service import service_task
from slcli.migration.flows.task_log import log_task_outcome
from slcli.migration.workspaces import WorkspaceMapping

_logger = logging.getLogger(__name__)


# Prefect only runs this body for an uncached batch. Reconciliation handles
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
    destination_workspace_ids: Dict[str, str],
    ownership_directory: Path,
    batch: int,
    assets: List[DiscoveredAsset],
) -> Tuple[AssetReconciliation, ...]:
    """Decide how one batch of planned assets reconciles with destination assets.

    Checkpoints are read here rather than passed in, so the checkpoints a batch writes
    do not change its cache key.
    """
    checkpoints = load_checkpoints(ownership_directory)
    destination = AssetClient(resolve_migration_connection(destination_profile))
    candidates = destination.query_by_serial_numbers(
        identify(asset).serial_number for asset in assets
    )
    return reconcile_assets(
        assets,
        candidates,
        {asset.id: checkpoints[asset.id] for asset in assets if asset.id in checkpoints},
        migration_id,
        destination_workspace_ids,
    )


@service_task("migrate-assets")
def migrate_assets_task(
    migration_id: str,
    destination_profile: str,
    mapping: WorkspaceMapping,
    discovery: AssetDiscovery,
    batch_size: int,
    ownership_directory: Path,
) -> AssetMigration:
    """Reconcile the planned assets with the destination in batch tasks.

    Completed batches are cached. A batch that raises is recorded in the result's
    failures with its assets; the other batches still complete.

    Args:
        migration_id: Migration whose annotations and checkpoints identify its assets.
        destination_profile: Name of the destination profile.
        mapping: Resolved source-to-destination workspaces.
        discovery: The planned assets.
        batch_size: Assets per batch task.
        ownership_directory: Directory of this migration's ownership checkpoints.
    """
    batches = batch_assets(discovery.assets, batch_size)
    if not batches:
        return AssetMigration()
    futures = migrate_asset_batch_task.map(
        unmapped(migration_id),
        unmapped(destination_profile),
        unmapped({w.destination_name: w.destination_id for w in mapping.workspaces}),
        unmapped(ownership_directory),
        list(range(len(batches))),
        batches,
    )
    reconciliations: List[AssetReconciliation] = []
    failures: List[AssetBatchFailure] = []
    for index, (batch, future) in enumerate(zip(batches, futures)):
        future.wait()
        if future.state.is_completed():
            reconciliations.extend(future.result())
            continue
        error_type = failed_batch_error_type(future)
        _logger.error("Batch assets[%d] failed before reconciling: %s", index, error_type)
        failures.append(
            AssetBatchFailure(
                batch=index, source_ids=tuple(asset.id for asset in batch), error_type=error_type
            )
        )
    return AssetMigration(reconciliations=tuple(reconciliations), failures=tuple(failures))
