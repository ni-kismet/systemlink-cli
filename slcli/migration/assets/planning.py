"""Plan discovered assets around destination assets that already exist.

Asset Service identifies an asset by its serial number, model, and vendor, uniquely
across the destination, so each planned asset matches at most one destination asset in
any workspace. Planning queries the destination by serial number rather than by
workspace because an accepted-existing asset may be unannotated and outside its mapped
workspace.
Planning never changes the destination.
"""

from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations
from typing import Dict, Iterable, List, Literal, Mapping, Optional, Protocol, Set, Tuple

from slcli.migration.annotations import (
    COMPLETE,
    INCOMPLETE,
    MIGRATION_ID,
    SOURCE_HOSTNAME,
    SOURCE_ID,
    STATUS,
)
from slcli.migration.assets.client import DestinationAsset
from slcli.migration.assets.identification import identify
from slcli.migration.assets.models import AssetDiscovery, AssetIdentification, DiscoveredAsset
from slcli.migration.global_reconciliation import ReconciliationScope

COLLISION = "another planned asset has the same identification"
_Decision = Literal["create", "accepted-existing", "previously-migrated", "conflict"]


class PlanningQueries(Protocol):
    """Destination reads needed to plan assets."""

    def query_by_serial_numbers(self, serial_numbers: Iterable[str]) -> Iterable[DestinationAsset]:
        """Return every destination asset with one of the given serial numbers."""
        ...


@dataclass(frozen=True)
class _Reconciled:
    asset: DiscoveredAsset
    """The asset with its planned outcome."""
    decision: _Decision
    identification: AssetIdentification


def reconcile_assets(
    destination: PlanningQueries, mapped: AssetDiscovery, scope: ReconciliationScope
) -> AssetDiscovery:
    """Reconcile each included asset with the destination asset that has its identification.

    An unmatched asset is created, and an unannotated match is accepted as existing. An
    asset that an earlier migration completed from this source moves to
    ``previously_migrated``. Other matches, and planned assets that would create or accept
    the same destination asset, are excluded as conflicts. Destination assets that this
    migration wrote are left to batch-wise reconciliation.
    """
    included = [asset for asset in mapped.assets if asset.decision == "include"]
    candidates = _index_by_serial(
        candidate
        for candidate in destination.query_by_serial_numbers(
            identify(asset).serial_number for asset in included
        )
        if (candidate.properties or {}).get(MIGRATION_ID) != scope.migration_id
    )
    reconciled: Dict[str, _Reconciled] = {}
    for asset in included:
        identification = identify(asset)
        matches = [
            candidate
            for existing, candidate in candidates.get(identification.serial_number, [])
            if _same_asset(identification, existing)
        ]
        reconciled[asset.id] = _reconcile(asset, identification, matches, scope)
    colliding = _colliding_source_ids(reconciled.values())
    assets: List[DiscoveredAsset] = []
    previously_migrated: List[DiscoveredAsset] = []
    for asset in mapped.assets:
        outcome = reconciled.get(asset.id)
        if outcome is None:
            assets.append(asset)
        elif asset.id in colliding:
            assets.append(_excluded(asset, COLLISION))
        elif outcome.decision == "previously-migrated":
            previously_migrated.append(asset)
        else:
            assets.append(outcome.asset)
    return mapped.model_copy(
        update={
            "assets": tuple(assets),
            "previously_migrated": mapped.previously_migrated + tuple(previously_migrated),
        }
    )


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


def _index_by_serial(
    candidates: Iterable[DestinationAsset],
) -> Mapping[str, List[Tuple[AssetIdentification, DestinationAsset]]]:
    """Return each destination asset with its identification, by serial number."""
    by_serial: Dict[str, List[Tuple[AssetIdentification, DestinationAsset]]] = defaultdict(list)
    for candidate in candidates:
        identification = identify(candidate)
        by_serial[identification.serial_number].append((identification, candidate))
    return by_serial


def _colliding_source_ids(reconciled: Iterable[_Reconciled]) -> Set[str]:
    """Return the planned assets that would create or accept the same destination asset."""
    accepters: Dict[Optional[str], List[str]] = defaultdict(list)
    creators: Dict[str, List[Tuple[AssetIdentification, str]]] = defaultdict(list)
    for outcome in reconciled:
        if outcome.decision == "accepted-existing":
            accepters[outcome.asset.existing_destination_id].append(outcome.asset.id)
        elif outcome.decision == "create":
            creators[outcome.identification.serial_number].append(
                (outcome.identification, outcome.asset.id)
            )
    colliding = {source_id for ids in accepters.values() if len(ids) > 1 for source_id in ids}
    for group in creators.values():
        for (identification, source_id), (other, other_id) in combinations(group, 2):
            if _same_asset(identification, other) or _same_asset(other, identification):
                colliding.update((source_id, other_id))
    return colliding


def _reconcile(
    asset: DiscoveredAsset,
    identification: AssetIdentification,
    matches: List[DestinationAsset],
    scope: ReconciliationScope,
) -> _Reconciled:
    def decided(decision: _Decision, planned: DiscoveredAsset = asset) -> _Reconciled:
        return _Reconciled(asset=planned, decision=decision, identification=identification)

    def conflict(reason: str, match: Optional[DestinationAsset] = None) -> _Reconciled:
        if match is not None:
            reason = f"{reason} (destination asset {match.id})"
        return decided("conflict", _excluded(asset, reason))

    if not matches:
        return decided("create")
    if len(matches) > 1:
        return conflict("multiple destination assets match")
    [match] = matches
    properties = match.properties or {}
    if SOURCE_ID not in properties:
        if any(name.startswith("Migration.") for name in properties):
            return conflict("migration annotations without a source asset ID", match)
        return decided(
            "accepted-existing",
            asset.model_copy(
                update={
                    "existing_destination_id": match.id,
                    "existing_in_other_workspace": (
                        match.workspace != scope.destination_workspace_ids.get(asset.workspace)
                    ),
                }
            ),
        )
    if properties[SOURCE_ID] != asset.id:
        return conflict("migrated from a different source asset", match)
    if properties.get(SOURCE_HOSTNAME) != scope.source_hostname:
        return conflict("migrated from a different source server", match)
    status = properties.get(STATUS)
    if status == COMPLETE:
        return decided("previously-migrated")
    other_migration = properties.get(MIGRATION_ID) or "(unknown)"
    if status == INCOMPLETE:
        return conflict(f"incomplete from migration {other_migration}", match)
    return conflict(f"status {status!r} from migration {other_migration}", match)


def _excluded(asset: DiscoveredAsset, reason: str) -> DiscoveredAsset:
    return asset.model_copy(
        update={
            "decision": "exclude",
            "exclusion_reason": f"destination conflict: {reason}",
            "existing_destination_id": None,
            "existing_in_other_workspace": False,
        }
    )
