"""Tests for diffing discovered source resources with their destination migrated_copies."""

from typing import Dict, List, Optional

from slcli.migration.annotations import MIGRATION_ID, SOURCE_HOSTNAME, SOURCE_ID
from slcli.migration.diff import (
    NOT_MIGRATED,
    MigratedCopy,
    DiffScope,
    DiffState,
    ItemDiff,
    ResourceDiff,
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
) -> Product:
    properties = (
        {SOURCE_ID: source_id, SOURCE_HOSTNAME: hostname, MIGRATION_ID: migration_id}
        if source_id
        else {}
    )
    return Product(id=destination_id, part_number="PN", properties=properties)


def _diff(items: List[DiscoveredProduct], destination: Dict[str, List[Product]]) -> ResourceDiff:
    scope = DiffScope(SOURCE, {"Lab": "lab-dest", "Other": "other-dest"})
    scan = scan_destination(items, scope, lambda workspace: destination[workspace], migrated_copy)
    return resource_diff(items, scan)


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

    assert diff.items == (
        ItemDiff(
            source_id="a",
            workspace="Lab",
            state=DiffState.COMPLETE,
            migrated_copies=(MigratedCopy(destination_id="dest-a", migration_id="first"),),
        ),
        ItemDiff(
            source_id="b",
            workspace="Lab",
            state=DiffState.CONFLICTING,
            migrated_copies=(
                MigratedCopy(destination_id="dest-b1", migration_id="first"),
                MigratedCopy(destination_id="dest-b2", migration_id="second"),
            ),
        ),
        ItemDiff(source_id="c", workspace="Lab", state=DiffState.MISSING),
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
        [item.state for item in diff.items],
    ) == (
        {NOT_MIGRATED: 1, "other.example": 1, SOURCE: 1},
        ("unrelated", "elsewhere", "misplaced-a"),
        [DiffState.MISSING],
    )


def test_items_of_a_workspace_missing_from_the_destination_are_missing() -> None:
    items = [DiscoveredProduct(id="a", workspace="NotOnDestination")]

    diff = _diff(items, {"lab-dest": [], "other-dest": []})

    assert [item.state for item in diff.items] == [DiffState.MISSING]
