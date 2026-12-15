"""Tests for reconciling planned assets with existing destination assets."""

from typing import Any, Dict, Iterable, List, Optional, Tuple

import pytest

from slcli.migration.annotations import (
    COMPLETE,
    INCOMPLETE,
    MIGRATION_ID,
    SOURCE_HOSTNAME,
    SOURCE_ID,
    STATUS,
)
from slcli.migration.assets.client import DestinationAsset
from slcli.migration.assets.models import (
    AssetBatchReconciliation,
    AssetReconciliation,
    DiscoveredAsset,
    MigratedAsset,
    OwnershipCheckpoint,
    OwnershipKind,
)
from slcli.migration.assets.reconciliation import (
    AssetReconciliationError,
    reconcile_assets,
    reconcile_batch,
)

MIGRATION = "migration-1"
SOURCE_HOST = "sls"
WORKSPACE_IDS = {"Lab": "lab-id", "Other": "other-id"}


def _planned(**fields: object) -> DiscoveredAsset:
    values: Dict[str, object] = {
        "id": "a1",
        "workspace": "Lab",
        "decision": "include",
        "destination_workspace": "Lab",
        "serial_number": "sn-1",
        "model_name": "PXIe-6368",
        "vendor_name": "NI",
    }
    return DiscoveredAsset.model_validate({**values, **fields})


def _destination(properties: Optional[Dict[str, str]] = None, **fields: object) -> DestinationAsset:
    values: Dict[str, object] = {
        "id": "d1",
        "serial_number": "sn-1",
        "model_name": "PXIe-6368",
        "vendor_name": "NI",
        "workspace": "lab-id",
        "properties": properties or {},
    }
    return DestinationAsset.model_validate({**values, **fields})


def _annotations(
    status: str, migration_id: str = MIGRATION, source_id: str = "a1"
) -> Dict[str, str]:
    return {
        SOURCE_ID: source_id,
        SOURCE_HOSTNAME: SOURCE_HOST,
        MIGRATION_ID: migration_id,
        STATUS: status,
    }


def _checkpoint(kind: OwnershipKind) -> OwnershipCheckpoint:
    return OwnershipCheckpoint(source_id="a1", kind=kind)


def _reconcile(
    *candidates: DestinationAsset,
    planned: Optional[DiscoveredAsset] = None,
    checkpoint: Optional[OwnershipCheckpoint] = None,
) -> AssetReconciliation:
    [reconciliation] = reconcile_assets(
        [planned or _planned()],
        candidates,
        {"a1": checkpoint} if checkpoint else {},
        MIGRATION,
        WORKSPACE_IDS,
    )
    return reconciliation


def test_reconciliation_creates_unmatched_assets() -> None:
    """An asset with no destination match is created."""
    assert _reconcile() == AssetReconciliation(source_id="a1", decision="create")


@pytest.mark.parametrize(
    "properties, checkpoint, decision, reason",
    [
        (_annotations(COMPLETE, "migration-0"), None, "skipped", None),
        (_annotations(INCOMPLETE), _checkpoint("create"), "recreate", None),
        (_annotations(INCOMPLETE), _checkpoint("adopt"), "resume-merge", None),
        (
            _annotations(INCOMPLETE),
            None,
            "conflict",
            "annotated by this migration without an ownership checkpoint",
        ),
        (
            _annotations("PENDING"),
            _checkpoint("create"),
            "conflict",
            "annotated by this migration with status 'PENDING'",
        ),
        (
            _annotations(INCOMPLETE, "migration-0"),
            None,
            "conflict",
            "incomplete from migration migration-0",
        ),
        (
            {SOURCE_ID: "a1", SOURCE_HOSTNAME: SOURCE_HOST, STATUS: INCOMPLETE},
            None,
            "conflict",
            "incomplete from migration (unknown)",
        ),
        (
            _annotations(COMPLETE, source_id="a2"),
            None,
            "conflict",
            "migrated from a different source asset",
        ),
        (
            {MIGRATION_ID: MIGRATION, STATUS: INCOMPLETE},
            _checkpoint("create"),
            "conflict",
            "migration annotations without a source asset ID",
        ),
    ],
)
def test_reconciliation_follows_migration_annotations(
    properties: Dict[str, str],
    checkpoint: Optional[OwnershipCheckpoint],
    decision: str,
    reason: Optional[str],
) -> None:
    """Annotated assets are skipped, recovered with a checkpoint, or reported as conflicts."""
    reconciliation = _reconcile(_destination(properties), checkpoint=checkpoint)

    assert (reconciliation.decision, reconciliation.destination_id, reconciliation.reason) == (
        decision,
        "d1",
        reason,
    )


def test_reconciliation_accepts_unannotated_assets() -> None:
    """An existing asset that no migration annotated is adopted."""
    assert _reconcile(_destination()) == AssetReconciliation(
        source_id="a1", decision="accepted-existing", destination_id="d1"
    )


def test_reconciliation_reports_expected_workspace_of_assets_accepted_elsewhere() -> None:
    """An adopted asset stays in its workspace, and the mapped workspace is reported."""
    reconciliation = _reconcile(_destination(workspace="other-id"))

    assert (reconciliation.decision, reconciliation.expected_workspace) == (
        "accepted-existing",
        "Lab",
    )


def test_reconciliation_matches_trimmed_text_and_unset_numbers() -> None:
    """Blank text and 0 numbers match unset identification fields."""
    planned = _planned(serial_number=" sn-1 ", model_name="PXIe-6368 ", vendor_name="")
    candidate = _destination(vendor_name=None, model_number=0, vendor_number=0)

    assert _reconcile(candidate, planned=planned).decision == "accepted-existing"


def test_reconciliation_matches_on_the_full_identification() -> None:
    """An asset that shares only a serial number with the planned asset is not a match."""
    assert _reconcile(_destination(model_name="PXIe-4081")).decision == "create"


@pytest.mark.parametrize(
    "planned, candidate, decision",
    [
        ({"model_number": 30001}, {"model_number": 30001, "model_name": "X"}, "accepted-existing"),
        ({"model_number": 30001}, {"model_number": 0}, "accepted-existing"),
        ({"model_number": 30001}, {"model_number": 30002}, "create"),
        ({}, {"model_number": 30001}, "accepted-existing"),
        ({"vendor_number": 4244}, {"vendor_number": 4244, "vendor_name": "X"}, "accepted-existing"),
        ({"vendor_number": 4244}, {"vendor_number": 1}, "create"),
    ],
)
def test_reconciliation_matches_models_and_vendors_like_asset_service(
    planned: Dict[str, Any], candidate: Dict[str, Any], decision: str
) -> None:
    """A set number matches the same number or an unset one with the same name; else names."""
    reconciliation = _reconcile(_destination(**candidate), planned=_planned(**planned))

    assert reconciliation.decision == decision


@pytest.mark.parametrize("serial_number", [None, " ", "0"])
def test_reconciliation_identifies_assets_without_a_serial_number_by_minion_id(
    serial_number: Optional[str],
) -> None:
    """Asset Service stores the system's minion ID as a missing serial number."""
    planned = _planned(serial_number=serial_number, location={"minion_id": "minion-1"})

    assert _reconcile(_destination(serial_number="minion-1"), planned=planned).decision == (
        "accepted-existing"
    )


def test_reconciliation_reports_conflict_for_multiple_matches() -> None:
    """A planned asset with no model number matches each destination asset with its model name."""
    reconciliation = _reconcile(_destination(model_number=1), _destination(id="d2", model_number=2))

    assert (reconciliation.decision, reconciliation.destination_id, reconciliation.reason) == (
        "conflict",
        None,
        "multiple destination assets match",
    )


COLLISION = ("conflict", "another planned asset has the same identification")


@pytest.mark.parametrize(
    "other, candidates, outcome",
    [
        ({}, [_destination()], COLLISION),
        ({"model_number": 30001}, [], COLLISION),
        ({"model_name": "PXIe-4081"}, [], ("create", None)),
    ],
)
def test_reconciliation_reports_conflicts_for_planned_assets_with_the_same_identification(
    other: Dict[str, Any],
    candidates: List[DestinationAsset],
    outcome: Tuple[str, Optional[str]],
) -> None:
    """Planned assets that would create or adopt the same destination asset are conflicts."""
    reconciliations = reconcile_assets(
        [_planned(), _planned(id="a2", **other)],
        candidates,
        {},
        MIGRATION,
        WORKSPACE_IDS,
    )

    assert [(r.decision, r.reason) for r in reconciliations] == [outcome, outcome]


def test_reconciliation_reports_conflicts_between_recreated_and_created_assets() -> None:
    """A recreated asset takes its planned identification, so a created asset can collide."""
    recreated = _planned(model_name="New", model_number=5)
    created = _planned(id="a2", model_name="New")
    existing = _destination(_annotations(INCOMPLETE), model_name="Old", model_number=5)

    reconciliations = reconcile_assets(
        [recreated, created],
        [existing],
        {"a1": _checkpoint("create")},
        MIGRATION,
        WORKSPACE_IDS,
    )

    assert [(r.decision, r.reason) for r in reconciliations] == [COLLISION, COLLISION]


def test_reconciliation_covers_only_included_assets() -> None:
    """Excluded assets are not reconciled."""
    reconciliations = reconcile_assets(
        [_planned(), _planned(id="a2", decision="exclude")], [], {}, MIGRATION, {}
    )

    assert [reconciliation.source_id for reconciliation in reconciliations] == ["a1"]


class _Destination:
    def __init__(self, *assets: DestinationAsset) -> None:
        self._assets = assets

    def query_by_serial_numbers(self, serial_numbers: Iterable[str]) -> List[DestinationAsset]:
        serials = set(serial_numbers)
        return [asset for asset in self._assets if asset.serial_number in serials]


def _reconcile_batch(*candidates: DestinationAsset) -> AssetBatchReconciliation:
    return reconcile_batch(_Destination(*candidates), MIGRATION, 0, [_planned()])


@pytest.mark.parametrize(
    "properties",
    [
        {},
        _annotations(COMPLETE, migration_id="migration-0"),
        _annotations(COMPLETE, source_id="a2"),
    ],
)
def test_batch_reconciliation_migrates_assets_this_migration_has_not_written(
    properties: Dict[str, str],
) -> None:
    """Destination assets from other migrations, other source assets, or users are ignored."""
    assert _reconcile_batch(_destination(properties)) == AssetBatchReconciliation(
        batch=0, to_migrate=("a1",)
    )


def test_batch_reconciliation_skips_assets_this_migration_completed() -> None:
    """A complete asset from this migration is already migrated."""
    assert _reconcile_batch(_destination(_annotations(COMPLETE))) == AssetBatchReconciliation(
        batch=0, already_migrated=(MigratedAsset(source_id="a1", destination_id="d1"),)
    )


def test_batch_reconciliation_migrates_assets_this_migration_left_incomplete_again() -> None:
    """An incomplete asset from this migration is reported and still to migrate."""
    assert _reconcile_batch(_destination(_annotations(INCOMPLETE))) == AssetBatchReconciliation(
        batch=0,
        to_migrate=("a1",),
        incomplete=(MigratedAsset(source_id="a1", destination_id="d1"),),
    )


@pytest.mark.parametrize(
    "candidates, reason",
    [
        (
            [_destination(_annotations(COMPLETE)), _destination(_annotations(INCOMPLETE), id="d2")],
            "multiple destination assets",
        ),
        ([_destination(_annotations("PENDING"))], "status 'PENDING'"),
    ],
)
def test_batch_reconciliation_rejects_ambiguous_writes_by_this_migration(
    candidates: List[DestinationAsset], reason: str
) -> None:
    """This migration's writes that cannot be classified fail the batch."""
    with pytest.raises(AssetReconciliationError, match=f"asset a1: {reason}"):
        _reconcile_batch(*candidates)
