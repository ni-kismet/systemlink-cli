"""Tests for diffing discovered source resources with their destination migrated_copies."""

from datetime import datetime, timezone
from typing import Dict, List, Optional

import pytest

from slcli.migration import diff as diff_module
from slcli.migration.annotations import MIGRATION_ID, SOURCE_HOSTNAME, SOURCE_ID, STARTED_AT
from slcli.migration.diff import (
    NOT_MIGRATED,
    DiffScope,
    DiffState,
    ItemDiff,
    MigratedCopy,
    MigrationCopies,
    ResourceDiff,
    classify,
    migrated_copy,
    resource_diff,
    scan_destination,
)
from slcli.migration.testmonitor.client import Product
from slcli.migration.testmonitor.models import DiscoveredProduct

SOURCE = "source.example"


def _product(
    destination_id: str,
    source_id: Optional[str] = None,
    hostname: Optional[str] = SOURCE,
    migration_id: str = "first",
    started_at: Optional[str] = None,
) -> Product:
    properties: Dict[str, Optional[str]] = (
        {SOURCE_ID: source_id, SOURCE_HOSTNAME: hostname, MIGRATION_ID: migration_id}
        if source_id
        else {}
    )
    if started_at:
        properties[STARTED_AT] = started_at
    return Product(id=destination_id, part_number="PN", properties=properties)


def _diff(items: List[DiscoveredProduct], destination: Dict[str, List[Product]]) -> ResourceDiff:
    scope = DiffScope(SOURCE, {"Lab": "lab-dest", "Other": "other-dest"})
    scan = scan_destination(items, scope, lambda workspace: destination[workspace], migrated_copy)
    return resource_diff(classify(items, scan, lambda item: f"PN-{item.id}"), scan)


def test_items_are_classified_by_their_copies_from_any_migration() -> None:
    items = [DiscoveredProduct(id=item, workspace="Lab") for item in ("a", "b", "c")]
    destination = {
        "lab-dest": [
            _product("dest-a", "a"),
            _product("dest-b1", "b"),
            _product("dest-b2", "b", migration_id="second"),
        ],
        "other-dest": [],
    }

    diff = _diff(items, destination)

    assert (diff.compared, diff.state_counts, diff.differences) == (
        3,
        {DiffState.COMPLETE: 1, DiffState.CONFLICTING: 1, DiffState.MISSING: 1},
        (
            ItemDiff(
                source_id="b",
                name="PN-b",
                workspace="Lab",
                state=DiffState.CONFLICTING,
                migrated_copies=(
                    MigratedCopy(destination_id="dest-b1", migration_id="first"),
                    MigratedCopy(destination_id="dest-b2", migration_id="second"),
                ),
            ),
            ItemDiff(source_id="c", name="PN-c", workspace="Lab", state=DiffState.MISSING),
        ),
    )


def test_every_destination_resource_is_counted_by_origin_and_unmatched_ones_kept() -> None:
    """Copies in another workspace, or of another source, count only as origins."""
    items = [DiscoveredProduct(id="a", workspace="Lab")]
    destination = {
        "lab-dest": [_product("unrelated"), _product("elsewhere", "x", hostname="other.example")],
        "other-dest": [_product("misplaced-a", "a")],
    }

    diff = _diff(items, destination)

    assert (
        diff.destination_origins,
        diff.unmatched_destination_ids,
        diff.state_counts,
    ) == (
        {NOT_MIGRATED: 1, "other.example": 1, SOURCE: 1},
        ("unrelated", "elsewhere", "misplaced-a"),
        {DiffState.MISSING: 1},
    )


def test_items_of_a_workspace_missing_from_the_destination_are_missing() -> None:
    items = [DiscoveredProduct(id="a", workspace="NotOnDestination")]

    diff = _diff(items, {"lab-dest": [], "other-dest": []})

    assert diff.state_counts == {DiffState.MISSING: 1}


def test_only_a_bounded_number_of_flagged_items_and_destination_ids_are_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unmigrated scope can flag millions of items; they are counted, not all kept."""
    monkeypatch.setattr(diff_module, "MAX_SAVED_DIFFERENCES", 2)
    items = [DiscoveredProduct(id=f"s{index}", workspace="Lab") for index in range(3)]
    destination = {"lab-dest": [_product(f"d{index}") for index in range(3)], "other-dest": []}

    diff = _diff(items, destination)

    assert (
        diff.difference_count,
        [item.source_id for item in diff.differences],
        diff.unmatched_destination_count,
        diff.unmatched_destination_ids,
    ) == (3, ["s0", "s1"], 3, ("d0", "d1"))


def test_migrations_are_counted_with_their_earliest_recorded_start() -> None:
    items = [DiscoveredProduct(id=item, workspace="Lab") for item in ("a", "b", "c")]
    destination = {
        "lab-dest": [
            _product("dest-a", "a", started_at="2026-01-02T03:04:00+00:00"),
            _product("dest-b", "b", started_at="2026-01-02T03:00:00+00:00"),
            _product("dest-c", "c", migration_id="second"),
        ],
        "other-dest": [],
    }

    diff = _diff(items, destination)

    assert diff.migrations == {
        "first": MigrationCopies(
            copies=2, started_at=datetime(2026, 1, 2, 3, 0, tzinfo=timezone.utc)
        ),
        "second": MigrationCopies(copies=1),
    }
