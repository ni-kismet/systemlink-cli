"""Tests for planning assets around existing destination assets."""

from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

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
from slcli.migration.assets.models import AssetDiscovery, DiscoveredAsset
from slcli.migration.assets.planning import COLLISION, reconcile_assets
from slcli.migration.global_reconciliation import ReconciliationScope

MIGRATION = "migration-1"
EARLIER = "migration-0"
SOURCE_HOST = "sls"
SCOPE = ReconciliationScope(
    migration_id=MIGRATION,
    source_hostname=SOURCE_HOST,
    destination_workspace_ids={"Lab": "lab-id"},
)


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


def _annotations(status: str, migration_id: str = EARLIER, source_id: str = "a1") -> Dict[str, str]:
    return {
        SOURCE_ID: source_id,
        SOURCE_HOSTNAME: SOURCE_HOST,
        MIGRATION_ID: migration_id,
        STATUS: status,
    }


class _Destination:
    def __init__(self, *assets: DestinationAsset) -> None:
        self._assets = assets

    def query_by_serial_numbers(self, serial_numbers: Iterable[str]) -> List[DestinationAsset]:
        serials = set(serial_numbers)
        return [asset for asset in self._assets if asset.serial_number in serials]


def _plan(*candidates: DestinationAsset, planned: Sequence[DiscoveredAsset] = ()) -> AssetDiscovery:
    discovery = AssetDiscovery(assets=tuple(planned) or (_planned(),))
    return reconcile_assets(_Destination(*candidates), discovery, SCOPE)


def _single(
    *candidates: DestinationAsset, planned: Optional[DiscoveredAsset] = None
) -> DiscoveredAsset:
    [asset] = _plan(*candidates, planned=[planned or _planned()]).assets
    return asset


def _matched(asset: DiscoveredAsset) -> Tuple[Optional[str], Optional[str]]:
    return asset.decision, asset.existing_destination_id


def test_planning_creates_unmatched_assets() -> None:
    """An asset with no destination match stays included, to be created."""
    assert _single() == _planned()


def test_planning_accepts_unannotated_assets_as_existing() -> None:
    """An existing asset that no migration annotated is accepted in its mapped workspace."""
    asset = _single(_destination())

    assert (_matched(asset), asset.existing_in_other_workspace) == (("include", "d1"), False)


@pytest.mark.parametrize(
    "workspace, destination_workspace", [("Lab", "other-id"), ("New", "lab-id")]
)
def test_planning_flags_accepted_existing_assets_outside_their_mapped_workspace(
    workspace: str, destination_workspace: str
) -> None:
    """An accepted asset elsewhere, or with a mapped workspace not created yet, is flagged."""
    asset = _single(
        _destination(workspace=destination_workspace), planned=_planned(workspace=workspace)
    )

    assert asset.existing_in_other_workspace


def test_planning_moves_assets_completed_by_earlier_migrations() -> None:
    """An asset an earlier migration completed from this source is previously migrated."""
    plan = _plan(_destination(_annotations(COMPLETE)))

    assert (plan.assets, plan.previously_migrated) == ((), (_planned(),))


def test_planning_leaves_this_migrations_writes_to_batch_reconciliation() -> None:
    """A destination asset this migration wrote does not change the plan."""
    assert _single(_destination(_annotations(INCOMPLETE, migration_id=MIGRATION))) == _planned()


@pytest.mark.parametrize(
    "properties, reason",
    [
        (_annotations(INCOMPLETE), "incomplete from migration migration-0"),
        (
            {SOURCE_ID: "a1", SOURCE_HOSTNAME: SOURCE_HOST, STATUS: INCOMPLETE},
            "incomplete from migration (unknown)",
        ),
        (_annotations("PENDING"), "status 'PENDING' from migration migration-0"),
        (_annotations(COMPLETE, source_id="a2"), "migrated from a different source asset"),
        (
            {**_annotations(COMPLETE), SOURCE_HOSTNAME: "other-sls"},
            "migrated from a different source server",
        ),
        (
            {MIGRATION_ID: EARLIER, STATUS: INCOMPLETE},
            "migration annotations without a source asset ID",
        ),
    ],
)
def test_planning_excludes_assets_annotated_by_other_migrations_as_conflicts(
    properties: Dict[str, str], reason: str
) -> None:
    """Assets another migration left incomplete, or wrote from another source, are conflicts."""
    asset = _single(_destination(properties))

    assert (asset.decision, asset.exclusion_reason) == (
        "exclude",
        f"destination conflict: {reason} (destination asset d1)",
    )


def test_planning_excludes_assets_with_multiple_destination_matches_as_conflicts() -> None:
    """A planned asset with no model number matches each destination asset with its model name."""
    asset = _single(_destination(model_number=1), _destination(id="d2", model_number=2))

    assert (asset.decision, asset.exclusion_reason) == (
        "exclude",
        "destination conflict: multiple destination assets match",
    )


def test_planning_matches_trimmed_text_and_unset_numbers() -> None:
    """Blank text and 0 numbers match unset identification fields."""
    planned = _planned(serial_number=" sn-1 ", model_name="PXIe-6368 ", vendor_name="")
    candidate = _destination(vendor_name=None, model_number=0, vendor_number=0)

    assert _matched(_single(candidate, planned=planned)) == ("include", "d1")


def test_planning_matches_on_the_full_identification() -> None:
    """An asset that shares only a serial number with the planned asset is not a match."""
    assert _single(_destination(model_name="PXIe-4081")) == _planned()


@pytest.mark.parametrize(
    "planned, candidate, matched_id",
    [
        ({"model_number": 30001}, {"model_number": 30001, "model_name": "X"}, "d1"),
        ({"model_number": 30001}, {"model_number": 0}, "d1"),
        ({"model_number": 30001}, {"model_number": 30002}, None),
        ({}, {"model_number": 30001}, "d1"),
        ({"vendor_number": 4244}, {"vendor_number": 4244, "vendor_name": "X"}, "d1"),
        ({"vendor_number": 4244}, {"vendor_number": 1}, None),
    ],
)
def test_planning_matches_models_and_vendors_like_asset_service(
    planned: Dict[str, Any], candidate: Dict[str, Any], matched_id: Optional[str]
) -> None:
    """A set number matches the same number or an unset one with the same name; else names."""
    asset = _single(_destination(**candidate), planned=_planned(**planned))

    assert asset.existing_destination_id == matched_id


@pytest.mark.parametrize("serial_number", [None, " ", "0"])
def test_planning_identifies_assets_without_a_serial_number_by_minion_id(
    serial_number: Optional[str],
) -> None:
    """Asset Service stores the system's minion ID as a missing serial number."""
    planned = _planned(serial_number=serial_number, location={"minion_id": "minion-1"})

    assert _matched(_single(_destination(serial_number="minion-1"), planned=planned)) == (
        "include",
        "d1",
    )


@pytest.mark.parametrize(
    "other, candidates, colliding",
    [
        ({}, [_destination()], True),
        ({"model_number": 30001}, [], True),
        ({"model_name": "PXIe-4081"}, [], False),
    ],
)
def test_planning_excludes_planned_assets_with_the_same_identification_as_conflicts(
    other: Dict[str, Any], candidates: List[DestinationAsset], colliding: bool
) -> None:
    """Planned assets that would create or accept the same destination asset are conflicts."""
    plan = _plan(*candidates, planned=[_planned(), _planned(id="a2", **other)])

    outcome = ("exclude", f"destination conflict: {COLLISION}") if colliding else ("include", None)
    assert [(asset.decision, asset.exclusion_reason) for asset in plan.assets] == [
        outcome,
        outcome,
    ]


def test_planning_leaves_excluded_assets_unchanged() -> None:
    """Assets excluded earlier in planning are not reconciled."""
    excluded = _planned(id="a2", decision="exclude", exclusion_reason="no destination workspace")

    plan = _plan(_destination(), planned=[_planned(), excluded])

    assert plan.assets[1] == excluded
