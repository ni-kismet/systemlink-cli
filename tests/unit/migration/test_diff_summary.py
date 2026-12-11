"""Tests for the human-readable migration diff summary."""

from pathlib import Path

import pytest

from slcli.migration.diff import (
    DiffState,
    Inconsistency,
    ItemDiff,
    MigratedCopy,
    MigrationDiff,
    ResourceDiff,
)
from slcli.migration.diff_summary import format_diff
from slcli.migration.summary import MAX_LISTED_ITEMS

PATH = Path("diff.json")


def _item(source_id: str, state: DiffState, *migration_ids: str) -> ItemDiff:
    copies = tuple(
        MigratedCopy(destination_id=f"dest-{source_id}-{index}", migration_id=migration_id)
        for index, migration_id in enumerate(migration_ids)
    )
    return ItemDiff(source_id=source_id, workspace="Lab", state=state, migrated_copies=copies)


def test_fully_migrated_source_reports_no_differences() -> None:
    diff = MigrationDiff(
        source_hostname="source.example",
        results=ResourceDiff(items=(_item("r1", DiffState.COMPLETE, "first"),)),
    )

    assert format_diff(diff, PATH, detail=False).splitlines() == [
        "Compared 0 files, 0 products, 1 result from source.example.",
        "\u2705 No differences. Source fully migrated.",
        "Details: diff.json",
    ]


def test_differences_are_counted_then_listed() -> None:
    diff = MigrationDiff(
        source_hostname="source.example",
        files=ResourceDiff(
            items=(_item("f1", DiffState.MISSING), _item("f2", DiffState.MISSING)),
            unmatched_destination_ids=("other",),
        ),
        results=ResourceDiff(
            items=(
                _item("r1", DiffState.COMPLETE, "first"),
                _item("r2", DiffState.CONFLICTING, "first", "second"),
            ),
            inconsistencies=(
                Inconsistency(
                    source_id="r1",
                    destination_id="dest-r1-0",
                    check="steps",
                    detail="2 in source, 1 in destination",
                ),
            ),
        ),
    )

    assert format_diff(diff, PATH, detail=False).splitlines() == [
        "Compared 2 files, 0 products, 2 results from source.example.",
        "Only in source: 2 files",
        "Migrated more than once: 1 result",
        "Differs from source: 1 result",
        "Destination copies come from 2 migrations:",
        "  first: 2",
        "  second: 1",
        "Differences:",
        "  Files/f1 (Lab): only in source",
        "  Files/f2 (Lab): only in source",
        "  Results/r2 (Lab): migrated 2 times: dest-r2-0, dest-r2-1",
        "  Results/r1 -> dest-r1-0: step count differs: 2 in source, 1 in destination",
        "The destination also contains resources that are not in the source.",
        "Details: diff.json",
    ]


def test_detail_lists_resources_only_in_the_destination() -> None:
    diff = MigrationDiff(
        source_hostname="source.example",
        files=ResourceDiff(unmatched_destination_ids=("plain", "foreign")),
    )

    assert format_diff(diff, PATH, detail=True).splitlines()[1:] == [
        "\u2705 No differences. Source fully migrated.",
        "The destination also contains resources that are not in the source.",
        "Only in destination:",
        "  Files/plain",
        "  Files/foreign",
        "Details: diff.json",
    ]


@pytest.mark.parametrize(("detail", "listed"), [(False, MAX_LISTED_ITEMS), (True, 12)])
def test_differences_are_listed_up_to_the_limit_unless_detailed(detail: bool, listed: int) -> None:
    missing = tuple(_item(f"f{index:02}", DiffState.MISSING) for index in range(12))
    diff = MigrationDiff(source_hostname="source.example", files=ResourceDiff(items=missing))

    output = format_diff(diff, PATH, detail)

    assert (output.count(": only in source"), "use --detail" in output) == (listed, not detail)
