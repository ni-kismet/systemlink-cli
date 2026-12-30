"""Tests for the human-readable migration diff summary."""

from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

import pytest

from slcli.migration.diff import (
    DestinationScan,
    DiffState,
    Inconsistency,
    ItemDiff,
    MigratedCopy,
    MigrationDiff,
    ResourceDiff,
    UnreadableSource,
    resource_diff,
)
from slcli.migration.diff_summary import format_diff
from slcli.migration.summary import MAX_LISTED_ITEMS

PATH = Path("diff.json")
FIRST_STARTED = datetime(2026, 3, 4, 5, 6, tzinfo=timezone.utc)


def _item(source_id: str, state: DiffState, *migration_ids: str) -> ItemDiff:
    copies = tuple(
        MigratedCopy(destination_id=f"dest-{source_id}-{index}", migration_id=migration_id)
        for index, migration_id in enumerate(migration_ids)
    )
    return ItemDiff(
        source_id=source_id,
        name=f"name-{source_id}",
        workspace="Lab",
        state=state,
        migrated_copies=copies,
    )


def _resource(
    *items: ItemDiff,
    inconsistencies: Sequence[Inconsistency] = (),
    unmatched: Sequence[str] = (),
) -> ResourceDiff:
    scan = DestinationScan(
        origins={}, migrated_copies={}, unmatched_count=len(unmatched), unmatched=unmatched
    )
    return resource_diff(items, scan, inconsistencies)


def test_fully_migrated_source_reports_no_differences() -> None:
    diff = MigrationDiff(
        source_hostname="source.example",
        results=_resource(_item("r1", DiffState.COMPLETE, "first")),
        migration_started_at={"first": FIRST_STARTED},
    )

    assert format_diff(diff, PATH, detail=False).splitlines() == [
        "",
        "\u2705 No differences. Source fully migrated.",
        "Compared 1 resource (0 files, 0 products, 1 result) from source.example.",
        "Destination copies come from 1 migration:",
        "  2026-03-04 05:06 UTC (first): 1 resource (0 files, 0 products, 1 result)",
        "Details: diff.json",
    ]


def test_unreadable_source_fails_the_diff_and_still_reports_what_was_compared() -> None:
    diff = MigrationDiff(
        source_hostname="source.example",
        results=_resource(_item("r1", DiffState.COMPLETE)),
        unreadable_source=(
            UnreadableSource(resource="results", workspace="Private"),
            UnreadableSource(resource="products"),
        ),
    )

    assert format_diff(diff, PATH, detail=False).splitlines() == [
        "",
        "\u274c Diff failed: some source resources could not be read.",
        "Not compared, because the source profile has no permission to read them:",
        "  results in Private",
        "  products",
        "Compared 1 resource (0 files, 0 products, 1 result) from source.example.",
        "Details: diff.json",
    ]


def _differing() -> MigrationDiff:
    return MigrationDiff(
        source_hostname="source.example",
        files=_resource(
            _item("f1", DiffState.MISSING), _item("f2", DiffState.MISSING), unmatched=("other",)
        ),
        results=_resource(
            _item("r1", DiffState.COMPLETE, "first"),
            _item("r2", DiffState.CONFLICTING, "first", "second"),
            inconsistencies=(
                Inconsistency(
                    source_id="r1",
                    name="name-r1",
                    destination_id="dest-r1-0",
                    check="steps",
                    detail="2 in source, 1 in destination",
                ),
                Inconsistency(
                    source_id="r1",
                    name="name-r1",
                    destination_id="dest-r1-0",
                    check="linked-files-missing",
                    file_ids=("file-1",),
                ),
            ),
        ),
        migration_started_at={"first": FIRST_STARTED},
    )


def test_differences_are_counted_then_listed_by_name() -> None:
    assert format_diff(_differing(), PATH, detail=False).splitlines() == [
        "",
        "\u274c Source is not fully migrated.",
        "Compared 4 resources (2 files, 0 products, 2 results) from source.example.",
        "Only in source: 2 resources (2 files, 0 products, 0 results)",
        "Migrated more than once: 1 resource (0 files, 0 products, 1 result)",
        "Differs from source: 1 resource (0 files, 0 products, 1 result)",
        "Destination copies come from 2 migrations:",
        "  2026-03-04 05:06 UTC (first): 2 resources (0 files, 0 products, 2 results)",
        "  Unknown time (second): 1 resource (0 files, 0 products, 1 result)",
        "Differences:",
        "  Files:",
        "    name-f1 (Lab): only in source",
        "    name-f2 (Lab): only in source",
        "  Test Monitor results:",
        "    name-r2 (Lab): migrated 2 times",
        "    name-r1: step count differs (2 in source, 1 in destination)",
        "    name-r1: 1 linked file missing in destination",
        "The destination also contains 1 resource (1 file, 0 products, 0 results) "
        "that are not in the source.",
        "Details: diff.json",
    ]


def test_detail_adds_ids_and_resources_only_in_the_destination() -> None:
    lines = format_diff(_differing(), PATH, detail=True).splitlines()

    assert lines[lines.index("Differences:") :] == [
        "Differences:",
        "  Files:",
        "    name-f1 (Lab): only in source [source f1]",
        "    name-f2 (Lab): only in source [source f2]",
        "  Test Monitor results:",
        "    name-r2 (Lab): migrated 2 times [source r2; destination dest-r2-0, dest-r2-1]",
        "    name-r1: step count differs (2 in source, 1 in destination) "
        "[source r1; destination dest-r1-0]",
        "    name-r1: 1 linked file missing in destination "
        "[source r1; destination dest-r1-0; files file-1]",
        "The destination also contains 1 resource (1 file, 0 products, 0 results) "
        "that are not in the source.",
        "Only in destination:",
        "  Files:",
        "    other",
        "Details: diff.json",
    ]


@pytest.mark.parametrize(("detail", "listed"), [(False, MAX_LISTED_ITEMS), (True, 12)])
def test_differences_are_listed_up_to_the_limit_unless_detailed(detail: bool, listed: int) -> None:
    missing = [_item(f"f{index:02}", DiffState.MISSING) for index in range(12)]
    diff = MigrationDiff(source_hostname="source.example", files=_resource(*missing))

    output = format_diff(diff, PATH, detail)

    assert (output.count(": only in source"), "use --detail" in output) == (listed, not detail)
