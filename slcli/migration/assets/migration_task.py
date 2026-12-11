"""Prefect tasks that migrate planned assets in batches."""

import logging
from pathlib import Path
from typing import Dict, List, Mapping, Tuple

from prefect import task, unmapped
from prefect.cache_policies import NO_CACHE

from slcli.migration.assets.client import AssetClient
from slcli.migration.assets.identification import identify
from slcli.migration.assets.models import (
    AssetBatchFailure,
    AssetDiscovery,
    AssetMigration,
    AssetReconciliation,
    DiscoveredAsset,
)
from slcli.migration.assets.ownership import OwnershipCheckpoint, load_checkpoints
from slcli.migration.assets.reconciliation import batch_assets, reconcile_assets
from slcli.migration.connection import resolve_migration_connection
from slcli.migration.flows.batching import failed_batch_error_type
from slcli.migration.flows.service import service_task
from slcli.migration.workspaces import WorkspaceMapping

_logger = logging.getLogger(__name__)


# Reconciliation reads destination state, which can change between runs, so its
# decisions are not cached.
@task(name="reconcile-assets", task_run_name="assets-{batch}", cache_policy=NO_CACHE)
def reconcile_assets_task(
    migration_id: str,
    destination_profile: str,
    source_hostname: str,
    destination_workspace_ids: Dict[str, str],
    checkpoints: Dict[str, OwnershipCheckpoint],
    batch: int,
    assets: List[DiscoveredAsset],
) -> Tuple[AssetReconciliation, ...]:
    """Decide how one batch of planned assets reconciles with destination assets."""
    destination = AssetClient(resolve_migration_connection(destination_profile))
    candidates = destination.query_by_serial_numbers(
        identify(asset).serial_number for asset in assets
    )
    return reconcile_assets(
        assets,
        candidates,
        checkpoints,
        migration_id,
        source_hostname,
        destination_workspace_ids,
    )


def _checkpoints_for(
    checkpoints: Mapping[str, OwnershipCheckpoint], assets: List[DiscoveredAsset]
) -> Dict[str, OwnershipCheckpoint]:
    return {asset.id: checkpoints[asset.id] for asset in assets if asset.id in checkpoints}


@service_task("migrate-assets")
def migrate_assets_task(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    mapping: WorkspaceMapping,
    discovery: AssetDiscovery,
    batch_size: int,
    ownership_directory: Path,
) -> AssetMigration:
    """Reconcile the planned assets with the destination in batch tasks.

    A batch that raises is recorded in the result's failures with its assets; the other
    batches still complete.

    Args:
        migration_id: Migration whose annotations and checkpoints identify its assets.
        source_profile: Name of the source profile.
        destination_profile: Name of the destination profile.
        mapping: Resolved source-to-destination workspaces.
        discovery: The planned assets.
        batch_size: Assets per batch task.
        ownership_directory: Directory of this migration's ownership checkpoints.
    """
    batches = batch_assets(discovery.assets, batch_size)
    if not batches:
        return AssetMigration()
    checkpoints = load_checkpoints(ownership_directory)
    futures = reconcile_assets_task.map(
        unmapped(migration_id),
        unmapped(destination_profile),
        unmapped(resolve_migration_connection(source_profile).hostname),
        unmapped({w.destination_name: w.destination_id for w in mapping.workspaces}),
        [_checkpoints_for(checkpoints, batch) for batch in batches],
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
