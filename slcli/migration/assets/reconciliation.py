"""Decide how planned assets reconcile with existing destination assets."""

import logging
from collections import defaultdict
from itertools import combinations
from typing import (
    Dict,
    Iterable,
    List,
    Mapping,
    NoReturn,
    Optional,
    Protocol,
    Sequence,
    Set,
    Tuple,
)

from slcli.migration.annotations import (
    COMPLETE,
    INCOMPLETE,
    MIGRATION_ID,
    SOURCE_ID,
    STATUS,
)
from slcli.migration.assets.client import DestinationAsset
from slcli.migration.assets.identification import identify
from slcli.migration.assets.models import (
    AssetBatchReconciliation,
    AssetIdentification,
    AssetReconciliation,
    DiscoveredAsset,
    MigratedAsset,
    OwnershipCheckpoint,
)

_logger = logging.getLogger(__name__)


class AssetReconciliationError(Exception):
    """This migration's writes for a source asset are ambiguous, so it is left unchanged."""


class DestinationAssetQuery(Protocol):
    """Destination reads that find what this migration already wrote."""

    def query_by_serial_numbers(self, serial_numbers: Iterable[str]) -> Iterable[DestinationAsset]:
        """Return every destination asset with one of the given serial numbers."""
        ...


def _same_part(
    number: Optional[int],
    name: Optional[str],
    other_number: Optional[int],
    other_name: Optional[str],
) -> bool:
    """Match a model or vendor as Asset Service does: by number when set, else by name.

    An existing asset without a number also matches by name.
    """
    if number is None:
        return other_name == name
    return other_number == number or (other_number is None and other_name == name)


def _same_asset(planned: AssetIdentification, existing: AssetIdentification) -> bool:
    """Return whether Asset Service treats ``existing`` as the same asset as ``planned``."""
    return (
        existing.serial_number == planned.serial_number
        and _same_part(
            planned.model_number, planned.model_name, existing.model_number, existing.model_name
        )
        and _same_part(
            planned.vendor_number, planned.vendor_name, existing.vendor_number, existing.vendor_name
        )
    )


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
    source_ids = {asset.id for asset in assets}
    written: Dict[str, DestinationAsset] = {}
    for candidate in destination.query_by_serial_numbers(
        identify(asset).serial_number for asset in assets
    ):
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


def reconcile_assets(
    planned: Iterable[DiscoveredAsset],
    candidates: Iterable[DestinationAsset],
    checkpoints: Mapping[str, OwnershipCheckpoint],
    migration_id: str,
    destination_workspace_ids: Mapping[str, str],
) -> Tuple[AssetReconciliation, ...]:
    """Decide what to do with each included planned asset.

    Planned assets that would create or adopt the same destination asset are conflicts.

    Args:
        planned: Planned assets; only included assets are reconciled.
        candidates: Destination assets whose serial number is a planned asset's
            identification serial number (see :func:`identify`).
        checkpoints: This migration's ownership checkpoints by source asset ID.
        migration_id: This migration's ID.
        destination_workspace_ids: Destination workspace IDs by name.
    """
    candidates_by_serial = _index_by_serial(candidates)
    reconciled: List[Tuple[AssetIdentification, AssetReconciliation]] = []
    for asset in planned:
        if asset.decision != "include":
            continue
        identification = identify(asset)
        matches = [
            candidate
            for existing, candidate in candidates_by_serial.get(identification.serial_number, [])
            if _same_asset(identification, existing)
        ]
        reconciled.append(
            (
                identification,
                _reconcile(
                    asset,
                    matches,
                    migration_id,
                    destination_workspace_ids,
                    checkpoint=checkpoints.get(asset.id),
                ),
            )
        )
    colliding = _colliding_source_ids(reconciled)
    return tuple(
        (
            reconciliation.model_copy(
                update={
                    "decision": "conflict",
                    "reason": "another planned asset has the same identification",
                    "expected_workspace": None,
                }
            )
            if reconciliation.source_id in colliding
            else reconciliation
        )
        for _, reconciliation in reconciled
    )


def _index_by_serial(
    candidates: Iterable[DestinationAsset],
) -> Mapping[str, List[Tuple[AssetIdentification, DestinationAsset]]]:
    """Return each destination asset with its identification, by serial number."""
    by_serial: Dict[str, List[Tuple[AssetIdentification, DestinationAsset]]] = defaultdict(list)
    for candidate in candidates:
        identification = identify(candidate)
        by_serial[identification.serial_number].append((identification, candidate))
    return by_serial


def _colliding_source_ids(
    reconciled: Iterable[Tuple[AssetIdentification, AssetReconciliation]],
) -> Set[str]:
    """Return the planned assets that would create, recreate, or adopt a destination asset."""
    adopters: Dict[Optional[str], List[str]] = defaultdict(list)
    creators: Dict[str, List[Tuple[AssetIdentification, str]]] = defaultdict(list)
    for identification, reconciliation in reconciled:
        if reconciliation.decision == "accepted-existing":
            adopters[reconciliation.destination_id].append(reconciliation.source_id)
        elif reconciliation.decision in ("create", "recreate"):
            creators[identification.serial_number].append(
                (identification, reconciliation.source_id)
            )
    colliding = {source_id for ids in adopters.values() if len(ids) > 1 for source_id in ids}
    for group in creators.values():
        for (identification, source_id), (other, other_id) in combinations(group, 2):
            if _same_asset(identification, other) or _same_asset(other, identification):
                colliding.update((source_id, other_id))
    return colliding


def _reconcile(
    asset: DiscoveredAsset,
    matches: List[DestinationAsset],
    migration_id: str,
    destination_workspace_ids: Mapping[str, str],
    checkpoint: Optional[OwnershipCheckpoint] = None,
) -> AssetReconciliation:
    if not matches:
        return AssetReconciliation(source_id=asset.id, decision="create")
    if len(matches) > 1:
        return _conflict(asset, "multiple destination assets match")
    [match] = matches
    properties = match.properties or {}
    if SOURCE_ID not in properties:
        if any(name.startswith("Migration.") for name in properties):
            return _conflict(asset, "migration annotations without a source asset ID", match)
        expected = asset.destination_workspace
        return AssetReconciliation(
            source_id=asset.id,
            decision="accepted-existing",
            destination_id=match.id,
            expected_workspace=(
                expected
                if match.workspace != destination_workspace_ids.get(expected or "")
                else None
            ),
        )
    if properties[SOURCE_ID] != asset.id:
        return _conflict(asset, "migrated from a different source asset", match)
    status = properties.get(STATUS)
    if status == COMPLETE:
        return AssetReconciliation(source_id=asset.id, decision="skipped", destination_id=match.id)
    other_migration = properties.get(MIGRATION_ID)
    if other_migration != migration_id:
        return _conflict(
            asset, f"incomplete from migration {other_migration or '(unknown)'}", match
        )
    if status != INCOMPLETE:
        return _conflict(asset, f"annotated by this migration with status {status!r}", match)
    if checkpoint is None:
        return _conflict(
            asset, "annotated by this migration without an ownership checkpoint", match
        )
    return AssetReconciliation(
        source_id=asset.id,
        decision="recreate" if checkpoint.kind == "create" else "resume-merge",
        destination_id=match.id,
    )


def _conflict(
    asset: DiscoveredAsset, reason: str, match: Optional[DestinationAsset] = None
) -> AssetReconciliation:
    return AssetReconciliation(
        source_id=asset.id,
        decision="conflict",
        destination_id=match.id if match else None,
        reason=reason,
    )
