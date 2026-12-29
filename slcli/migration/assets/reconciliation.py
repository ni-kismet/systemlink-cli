"""Batch-scoped destination reconciliation for asset migration.

Before a batch migrates, reconciliation finds what this migration already wrote for
it, for example before a cancel or crash. Assets that earlier migrations or users
wrote are planned around during planning instead.
"""

import logging
from typing import Dict, Iterable, List, NoReturn, Protocol, Sequence

from slcli.migration.annotations import COMPLETE, INCOMPLETE, MIGRATION_ID, SOURCE_ID, STATUS
from slcli.migration.assets.client import DestinationAsset
from slcli.migration.assets.identification import identify
from slcli.migration.assets.models import (
    AssetBatchReconciliation,
    DiscoveredAsset,
    MigratedAsset,
)

_logger = logging.getLogger(__name__)


class AssetReconciliationError(Exception):
    """This migration's writes for a source asset are ambiguous, so it is left unchanged."""


class DestinationAssetQuery(Protocol):
    """Destination reads that find what this migration already wrote."""

    def query_by_serial_numbers(self, serial_numbers: Iterable[str]) -> Iterable[DestinationAsset]:
        """Return every destination asset with one of the given serial numbers."""
        ...


def reconcile_batch(
    destination: DestinationAssetQuery,
    migration_id: str,
    batch: int,
    assets: Sequence[DiscoveredAsset],
) -> AssetBatchReconciliation:
    """Find what this migration already wrote for one batch of planned assets.

    Assets written by other migrations or users are out of scope. Asset Service cannot
    filter on migration annotations, so the batch's serial numbers are queried and the
    annotations are checked here.

    Raises:
        AssetReconciliationError: If this migration wrote a source asset more than once,
            or with a status other than complete or incomplete.
    """
    candidates = destination.query_by_serial_numbers(
        identify(asset).serial_number for asset in assets
    )
    return reconcile_candidates(candidates, migration_id, batch, assets)


def reconcile_candidates(
    candidates: Iterable[DestinationAsset],
    migration_id: str,
    batch: int,
    assets: Sequence[DiscoveredAsset],
) -> AssetBatchReconciliation:
    """Find what this migration already wrote among destination assets sharing serial numbers.

    Raises:
        AssetReconciliationError: If this migration wrote a source asset more than once,
            or with a status other than complete or incomplete.
    """
    source_ids = {asset.id for asset in assets}
    written: Dict[str, DestinationAsset] = {}
    for candidate in candidates:
        properties = candidate.properties or {}
        source_id = properties.get(SOURCE_ID)
        if source_id not in source_ids or properties.get(MIGRATION_ID) != migration_id:
            continue
        if source_id in written:
            _raise_conflict(source_id, "multiple destination assets")
        written[source_id] = candidate
    already_migrated: List[MigratedAsset] = []
    incomplete: List[MigratedAsset] = []
    for asset in assets:
        if asset.id not in written:
            continue
        found = written[asset.id]
        status = (found.properties or {}).get(STATUS)
        migrated = MigratedAsset(source_id=asset.id, destination_id=found.id)
        if status == COMPLETE:
            already_migrated.append(migrated)
        elif status == INCOMPLETE:
            incomplete.append(migrated)
        else:
            _raise_conflict(asset.id, f"status {status!r}")
    completed = {migrated.source_id for migrated in already_migrated}
    return AssetBatchReconciliation(
        batch=batch,
        to_migrate=tuple(asset.id for asset in assets if asset.id not in completed),
        already_migrated=tuple(already_migrated),
        incomplete=tuple(incomplete),
    )


def _raise_conflict(source_id: str, reason: str) -> NoReturn:
    """Log a reconciliation conflict and stop without changing the asset."""
    message = f"Cannot reconcile asset {source_id}: {reason}"
    _logger.error(message)
    raise AssetReconciliationError(message)
