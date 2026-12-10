"""Decide how planned assets reconcile with existing destination assets."""

from collections import defaultdict
from itertools import combinations
from typing import Dict, Iterable, List, Mapping, Optional, Set, Tuple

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
    AssetIdentification,
    AssetReconciliation,
    DiscoveredAsset,
    OwnershipCheckpoint,
)
from slcli.migration.flows.batching import partition_by_weight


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


def batch_assets(assets: Iterable[DiscoveredAsset], size: int) -> List[List[DiscoveredAsset]]:
    """Split included assets into stable batches that keep each serial number together.

    Assets that Asset Service treats as the same asset share a serial number, so
    keeping them in one batch lets :func:`reconcile_assets` report them as conflicts.
    A serial number with more than ``size`` assets forms a batch of its own.
    """
    by_serial: Dict[str, List[DiscoveredAsset]] = {}
    for asset in assets:
        if asset.decision == "include":
            by_serial.setdefault(identify(asset).serial_number, []).append(asset)
    return [
        [asset for group in batch for asset in group]
        for batch in partition_by_weight(list(by_serial.values()), size, len)
    ]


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
