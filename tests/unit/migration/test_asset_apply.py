"""Tests for writing planned assets to the destination."""

from typing import Any, Dict, List, Optional, Sequence, Tuple

import pytest

from slcli.migration.annotations import (
    INCOMPLETE,
    MIGRATION_ID,
    SOURCE_HOSTNAME,
    SOURCE_ID,
    STARTED_AT,
    STATUS,
)
from slcli.migration.assets.apply import apply_assets
from slcli.migration.assets.client import DestinationAsset
from slcli.migration.assets.models import (
    AssetApplication,
    AssetBatchReconciliation,
    DiscoveredAsset,
    MigratedAsset,
)
from slcli.migration.assets.transform import TransformContext
from slcli.migration.assets.writer import (
    AssetCreate,
    AssetUpdate,
    CreateResult,
    DeleteResult,
    ItemFailure,
    UpdateResult,
)

MIGRATION = "migration-1"
CONTEXT = TransformContext(
    migration_id=MIGRATION,
    source_hostname="sls.example.com",
    started_at="2026-01-01T00:00:00+00:00",
    destination_workspace_ids={"Target": "target-id"},
    file_id_map={"f1": "d-f1", "f2": "d-f2"},
)


def _annotations(source_id: str) -> Dict[str, str]:
    return {
        SOURCE_ID: source_id,
        SOURCE_HOSTNAME: "sls.example.com",
        MIGRATION_ID: MIGRATION,
        STARTED_AT: "2026-01-01T00:00:00+00:00",
        STATUS: INCOMPLETE,
    }


def _planned(source_id: str, **fields: object) -> DiscoveredAsset:
    values: Dict[str, Any] = {
        "id": source_id,
        "workspace": "Lab",
        "decision": "include",
        "destination_workspace": "Target",
        "serial_number": f"sn-{source_id}",
        "model_name": "M",
        "vendor_name": "V",
    }
    return DiscoveredAsset.model_validate({**values, **fields})


def _accepting(source_id: str, destination_id: str, **fields: object) -> DiscoveredAsset:
    return _planned(source_id, existing_destination_id=destination_id, **fields)


def _existing(source_id: str, destination_id: str, **fields: object) -> DestinationAsset:
    values: Dict[str, Any] = {
        "id": destination_id,
        "serial_number": f"sn-{source_id}",
        "model_name": "M",
        "vendor_name": "V",
    }
    return DestinationAsset.model_validate({**values, **fields})


class FakeDestination:
    """Record writes, with every request succeeding unless configured to fail."""

    def __init__(self) -> None:
        """Start with every request succeeding."""
        self.calls: List[Tuple[str, Any]] = []
        self.create_failures: Dict[str, ItemFailure] = {}
        self.annotation_failures: Dict[str, ItemFailure] = {}
        self.file_link_failures: Dict[str, ItemFailure] = {}
        self.delete_failures: Dict[str, ItemFailure] = {}
        self.raises_on: Optional[str] = None

    def _request(self, name: str, payload: Any) -> None:
        self.calls.append((name, payload))
        if self.raises_on == name:
            raise ConnectionError(f"{name} failed")

    def create_assets(self, assets: Sequence[AssetCreate]) -> CreateResult:
        """Create each asset as ``new-<source ID>`` unless it is configured to fail."""
        if assets:
            self._request("create", list(assets))
        source_ids = [asset.properties[SOURCE_ID] for asset in assets]
        return CreateResult(
            created={s: f"new-{s}" for s in source_ids if s not in self.create_failures},
            failed={s: f for s, f in self.create_failures.items() if s in source_ids},
        )

    def update_assets(self, updates: Sequence[AssetUpdate]) -> UpdateResult:
        """Update each asset unless it is configured to fail."""
        if not updates:
            return UpdateResult()
        self._request("update", list(updates))
        ids = [update.id for update in updates]
        failures = (
            self.file_link_failures if updates[0].file_ids is not None else self.annotation_failures
        )
        return UpdateResult(
            updated={i for i in ids if i not in failures},
            failed={i: f for i, f in failures.items() if i in ids},
        )

    def delete_assets(self, ids: Sequence[str]) -> DeleteResult:
        """Delete each asset unless it is configured to fail."""
        if ids:
            self._request("delete", list(ids))
        return DeleteResult(
            deleted={i for i in ids if i not in self.delete_failures},
            failed={i: f for i, f in self.delete_failures.items() if i in ids},
        )


@pytest.fixture
def destination() -> FakeDestination:
    return FakeDestination()


def _apply(
    destination: FakeDestination,
    planned: Sequence[DiscoveredAsset],
    existing: Sequence[DestinationAsset] = (),
    incomplete: Optional[Dict[str, str]] = None,
    migrated: Sequence[str] = (),
) -> Tuple[AssetApplication, ...]:
    """Apply a batch in which each planned asset is to migrate unless it is ``migrated``."""
    reconciliation = AssetBatchReconciliation(
        batch=0,
        to_migrate=tuple(asset.id for asset in planned if asset.id not in migrated),
        incomplete=tuple(
            MigratedAsset(source_id=source_id, destination_id=destination_id)
            for source_id, destination_id in (incomplete or {}).items()
        ),
    )
    return apply_assets(
        planned, reconciliation, {asset.id: asset for asset in existing}, destination, CONTEXT
    )


def test_create_writes_incomplete_assets_without_calibration_data(
    destination: FakeDestination,
) -> None:
    """New assets carry their annotations and mapped file links but no calibration data."""
    planned = [_planned("a1", file_ids=["f1", "other"]), _planned("a2")]

    applications = _apply(destination, planned)

    assert applications == (
        AssetApplication(source_id="a1", action="created", destination_id="new-a1"),
        AssetApplication(source_id="a2", action="created", destination_id="new-a2"),
    )
    [(name, requests)] = destination.calls
    assert name == "create"
    assert [r.properties for r in requests] == [_annotations("a1"), _annotations("a2")]
    assert requests[0].file_ids == ["d-f1"]
    assert all(r.custom_calibration_interval is None for r in requests)


def test_create_reports_partial_failures_per_asset(destination: FakeDestination) -> None:
    """Assets that fail or already exist do not stop the rest of the batch."""
    destination.create_failures = {
        "a2": ItemFailure("Skyline.Invalid", "bad"),
        "a3": ItemFailure("Skyline.AlreadyExists", "already exists"),
    }

    applications = _apply(destination, [_planned("a1"), _planned("a2"), _planned("a3")])

    assert applications == (
        AssetApplication(source_id="a1", action="created", destination_id="new-a1"),
        AssetApplication(source_id="a2", action="failed", reason="Skyline.Invalid: bad"),
        AssetApplication(
            source_id="a3", action="conflict", reason="Skyline.AlreadyExists: already exists"
        ),
    )


def test_assets_that_cannot_be_transformed_fail_and_the_rest_of_the_batch_is_written(
    destination: FakeDestination,
) -> None:
    """An asset with no destination workspace ID is not sent."""
    applications = _apply(
        destination, [_planned("a1", destination_workspace="Unknown"), _planned("a2")]
    )

    assert [(a.source_id, a.action) for a in applications] == [("a1", "failed"), ("a2", "created")]
    assert [r.properties[SOURCE_ID] for r in destination.calls[0][1]] == ["a2"]


def test_migrated_assets_are_left_unchanged(destination: FakeDestination) -> None:
    """Assets that this migration already completed have no application and no request."""
    applications = _apply(destination, [_planned("a1")], migrated=["a1"])

    assert applications == ()
    assert destination.calls == []


def test_request_errors_propagate(destination: FakeDestination) -> None:
    """A request that raises is not swallowed, so the next reconciliation recovers."""
    destination.raises_on = "create"

    with pytest.raises(ConnectionError):
        _apply(destination, [_planned("a1")])


def test_recreate_deletes_the_incomplete_asset_this_migration_created_then_creates_it_again(
    destination: FakeDestination,
) -> None:
    """An incomplete asset that the plan did not accept is deleted and written again."""
    existing = _existing("a1", "d1", properties=_annotations("a1"))

    applications = _apply(destination, [_planned("a1")], [existing], incomplete={"a1": "d1"})

    assert applications == (
        AssetApplication(source_id="a1", action="recreated", destination_id="new-a1"),
    )
    assert [
        (name, payload if name == "delete" else None) for name, payload in destination.calls
    ] == [
        ("delete", ["d1"]),
        ("create", None),
    ]


def test_recreate_does_not_delete_an_asset_it_cannot_create_again(
    destination: FakeDestination,
) -> None:
    """An asset whose create request cannot be built is left in place."""
    existing = _existing("a1", "d1", properties=_annotations("a1"))

    applications = _apply(
        destination,
        [_planned("a1", destination_workspace="Unknown")],
        [existing],
        incomplete={"a1": "d1"},
    )

    assert [a.action for a in applications] == ["failed"]
    assert destination.calls == []


def test_recreate_does_not_create_an_asset_whose_deletion_failed(
    destination: FakeDestination,
) -> None:
    """A failed delete leaves the asset in place and does not block other recreates."""
    destination.delete_failures = {"d1": ItemFailure("Skyline.Forbidden")}
    existing = [
        _existing("a1", "d1", properties=_annotations("a1")),
        _existing("a2", "d2", properties=_annotations("a2")),
    ]

    applications = _apply(
        destination,
        [_planned("a1"), _planned("a2")],
        existing,
        incomplete={"a1": "d1", "a2": "d2"},
    )

    assert applications == (
        AssetApplication(
            source_id="a1", action="failed", destination_id="d1", reason="Skyline.Forbidden"
        ),
        AssetApplication(source_id="a2", action="recreated", destination_id="new-a2"),
    )
    assert [r.properties[SOURCE_ID] for r in destination.calls[-1][1]] == ["a2"]


def test_accepted_existing_annotates_in_place_keeping_destination_metadata_and_merging_file_links(
    destination: FakeDestination,
) -> None:
    """An accepted-existing asset gets annotations and missing mapped links, and nothing else."""
    existing = _existing(
        "a1",
        "d1",
        properties={"Owner": "Customer"},
        file_ids=["d-f2", "destination-only"],
        custom_calibration_interval=6,
    )
    planned = _accepting(
        "a1",
        "d1",
        name="Source name",
        keywords=["source"],
        properties={"Owner": "Source"},
        file_ids=["f1", "f2", "unmapped"],
        custom_calibration_interval=6,
    )

    applications = _apply(destination, [planned], [existing])

    assert applications == (
        AssetApplication(source_id="a1", action="accepted-existing", destination_id="d1"),
    )
    assert destination.calls == [
        ("update", [AssetUpdate(id="d1", properties={"Owner": "Customer", **_annotations("a1")})]),
        ("update", [AssetUpdate(id="d1", file_ids=["d-f2", "destination-only", "d-f1"])]),
    ]


def test_accepted_existing_reports_a_calibration_interval_mismatch_and_keeps_the_destination_interval(
    destination: FakeDestination,
) -> None:
    """A differing destination interval is customer configuration, so it is reported."""
    existing = _existing("a1", "d1", custom_calibration_interval=6)

    applications = _apply(
        destination, [_accepting("a1", "d1", custom_calibration_interval=12)], [existing]
    )

    assert applications == (
        AssetApplication(
            source_id="a1",
            action="accepted-existing",
            destination_id="d1",
            conflicts=("custom-calibration-interval",),
        ),
    )
    assert all("customCalibrationInterval" not in str(call[1]) for call in destination.calls)


def test_accepted_existing_keeps_the_asset_annotated_when_the_file_link_merge_fails(
    destination: FakeDestination,
) -> None:
    """A failed link merge is a file-link conflict that leaves the annotated asset incomplete."""
    destination.file_link_failures = {"d1": ItemFailure("Skyline.Invalid")}

    applications = _apply(
        destination, [_accepting("a1", "d1", file_ids=["f1"])], [_existing("a1", "d1")]
    )

    assert applications == (
        AssetApplication(
            source_id="a1",
            action="accepted-existing",
            destination_id="d1",
            conflicts=("file-links",),
        ),
    )
    assert [call[1][0].properties is not None for call in destination.calls] == [True, False]


def test_accepted_existing_reports_a_file_link_conflict_for_a_destination_link_that_is_invalid(
    destination: FakeDestination,
) -> None:
    """A merged set the destination would reject is reported, and no link is removed."""
    existing = _existing("a1", "d1", file_ids=["  "])

    applications = _apply(destination, [_accepting("a1", "d1", file_ids=["f1"])], [existing])

    assert [(a.action, a.conflicts) for a in applications] == [
        ("accepted-existing", ("file-links",))
    ]
    assert [call[1][0].file_ids for call in destination.calls] == [None]


def test_accepted_existing_fails_assets_the_annotation_does_not_reach(
    destination: FakeDestination,
) -> None:
    """An asset that could not be annotated is not merged, and others still are."""
    destination.annotation_failures = {"d1": ItemFailure("Skyline.Forbidden")}

    applications = _apply(
        destination,
        [_accepting("a1", "d1", file_ids=["f1"]), _accepting("a2", "d2")],
        [_existing("a1", "d1"), _existing("a2", "d2")],
    )

    assert applications == (
        AssetApplication(
            source_id="a1", action="failed", destination_id="d1", reason="Skyline.Forbidden"
        ),
        AssetApplication(source_id="a2", action="accepted-existing", destination_id="d2"),
    )
    assert [update.id for call in destination.calls for update in call[1]] == ["d1", "d2"]


@pytest.mark.parametrize(
    "existing, reason",
    [
        ([], "the destination asset the plan accepts no longer exists"),
        (
            [_existing("a1", "d1", properties={SOURCE_ID: "other"})],
            "the destination asset the plan accepts has been annotated since planning",
        ),
        (
            [_existing("a1", "d1", properties={MIGRATION_ID: "migration-0"})],
            "the destination asset the plan accepts has been annotated since planning",
        ),
    ],
)
def test_accepted_existing_conflicts_when_the_planned_destination_asset_changed_since_planning(
    destination: FakeDestination, existing: List[DestinationAsset], reason: str
) -> None:
    """An asset that is gone or annotated by another migration is not accepted."""
    applications = _apply(destination, [_accepting("a1", "d1")], existing)

    assert applications == (
        AssetApplication(source_id="a1", action="conflict", destination_id="d1", reason=reason),
    )
    assert destination.calls == []


def test_resume_merges_file_links_in_place_without_deleting_the_asset(
    destination: FakeDestination,
) -> None:
    """An accepted-existing asset this migration annotated keeps its annotations and gains links."""
    existing = _existing("a1", "d1", properties=_annotations("a1"), file_ids=["destination-only"])

    applications = _apply(
        destination,
        [_accepting("a1", "d1", file_ids=["f1"])],
        [existing],
        incomplete={"a1": "d1"},
    )

    assert applications == (
        AssetApplication(source_id="a1", action="resumed", destination_id="d1"),
    )
    assert destination.calls == [
        ("update", [AssetUpdate(id="d1", file_ids=["destination-only", "d-f1"])])
    ]


def test_resume_sends_nothing_when_every_mapped_link_is_present(
    destination: FakeDestination,
) -> None:
    """An accepted-existing asset that already has every mapped link needs no request."""
    existing = _existing("a1", "d1", properties=_annotations("a1"), file_ids=["d-f1"])

    applications = _apply(
        destination,
        [_accepting("a1", "d1", file_ids=["f1"])],
        [existing],
        incomplete={"a1": "d1"},
    )

    assert [a.action for a in applications] == ["resumed"]
    assert destination.calls == []


def test_conflict_when_this_migration_annotated_a_different_asset_than_the_plan_accepts(
    destination: FakeDestination,
) -> None:
    """The plan and the destination disagree about which asset this migration owns."""
    existing = [
        _existing("a1", "d1"),
        _existing("a1", "d2", properties=_annotations("a1")),
    ]

    applications = _apply(destination, [_accepting("a1", "d1")], existing, incomplete={"a1": "d2"})

    assert applications == (
        AssetApplication(
            source_id="a1",
            action="conflict",
            destination_id="d2",
            reason="this migration annotated destination asset d2, but the plan accepts d1",
        ),
    )
    assert destination.calls == []
