"""Tests for diffing Test Monitor resources and checking complete results."""

from collections import Counter
from datetime import datetime, timezone
from typing import FrozenSet, List, Mapping, Sequence, Set, Tuple

from slcli.migration.annotations import (
    COMPLETE,
    INCOMPLETE,
    MIGRATION_ID,
    SOURCE_HOSTNAME,
    SOURCE_ID,
    STATUS,
    UNRESOLVED_FILE_IDS,
)
from slcli.migration.diff import DiffScope, DiffState, Inconsistency
from slcli.migration.testmonitor.client import Product, Result, ResultStatus
from slcli.migration.testmonitor.diff import TestMonitorDiff, diff_test_monitor
from slcli.migration.testmonitor.models import DiscoveredResult, TestMonitorDiscovery

SCOPE = DiffScope("source.example", {"Lab": "lab-dest"})
UPDATED = datetime(2026, 1, 1, tzinfo=timezone.utc)
STARTED = datetime(2025, 12, 31, 23, 30, tzinfo=timezone.utc)
NAME = "Functional [PN-1] (2025-12-31 23:30 UTC)"


class FakeSteps:
    """Step counts by result ID that record which counting requests were made."""

    def __init__(self, steps: Mapping[str, int]) -> None:
        """Store step counts by result ID."""
        self.steps = steps
        self.counted_by_result: List[Tuple[str, ...]] = []

    def count_steps(self, result_ids: Sequence[str]) -> int:
        return sum(self.steps.get(result_id, 0) for result_id in result_ids)

    def count_steps_by_result(self, result_ids: Sequence[str]) -> Mapping[str, int]:
        self.counted_by_result.append(tuple(result_ids))
        return Counter({result_id: self.steps.get(result_id, 0) for result_id in result_ids})


class FakeDestination(FakeSteps):
    """Destination results in the Lab workspace, steps, and existing files."""

    def __init__(
        self, results: List[Result], steps: Mapping[str, int], files: FrozenSet[str] = frozenset()
    ) -> None:
        """Store the destination's results, step counts, and file IDs."""
        super().__init__(steps)
        self.results = {"lab-dest": results}
        self.files = files

    def query_products_in_workspace(self, workspace_id: str) -> List[Product]:
        return []

    def query_results_in_workspace(self, workspace_id: str) -> List[Result]:
        return self.results[workspace_id]

    def query_existing_ids(self, ids: Sequence[str]) -> Set[str]:
        return set(self.files.intersection(ids))


def _discovered(*source_ids: str, file_ids: Sequence[str] = ()) -> TestMonitorDiscovery:
    return TestMonitorDiscovery(
        results=tuple(
            DiscoveredResult(
                id=source_id,
                product_id=None,
                workspace="Lab",
                status="PASSED",
                updated_at=UPDATED,
                started_at=STARTED,
                program_name="Functional",
                part_number="PN-1",
                file_ids=tuple(file_ids),
            )
            for source_id in source_ids
        )
    )


def _migrated(
    source_id: str, status: str = COMPLETE, file_ids: Sequence[str] = (), **properties: str
) -> Result:
    return Result.model_validate(
        {
            "id": f"dest-{source_id}",
            "status": ResultStatus(status_type="PASSED"),
            "updatedAt": UPDATED,
            "startedAt": STARTED,
            "fileIds": list(file_ids),
            "properties": {
                SOURCE_ID: source_id,
                SOURCE_HOSTNAME: "source.example",
                MIGRATION_ID: "earlier",
                STATUS: status,
                **properties,
            },
        }
    )


def _diff(
    destination: FakeDestination, source: FakeSteps, discovery: TestMonitorDiscovery
) -> TestMonitorDiff:
    return diff_test_monitor(source, destination, destination, discovery, SCOPE)


def test_results_not_marked_complete_are_incomplete() -> None:
    destination = FakeDestination([_migrated("done"), _migrated("partial", INCOMPLETE)], {})

    diff = _diff(destination, FakeSteps({}), _discovered("done", "partial"))

    assert (diff.results.state_counts, [item.name for item in diff.results.differences]) == (
        {DiffState.COMPLETE: 1, DiffState.INCOMPLETE: 1},
        [NAME],
    )


def test_even_step_totals_skip_counting_steps_by_result() -> None:
    """A batch whose totals match is accepted without per-result counts."""
    source = FakeSteps({"r1": 2, "r2": 3})
    destination = FakeDestination([_migrated("r1"), _migrated("r2")], {"dest-r1": 3, "dest-r2": 2})

    diff = _diff(destination, source, _discovered("r1", "r2"))

    assert (diff.results.inconsistencies, source.counted_by_result) == ((), [])


def test_uneven_step_totals_report_each_result_whose_steps_differ() -> None:
    source = FakeSteps({"r1": 2, "r2": 3})
    destination = FakeDestination([_migrated("r1"), _migrated("r2")], {"dest-r1": 2, "dest-r2": 1})

    diff = _diff(destination, source, _discovered("r1", "r2"))

    assert diff.results.inconsistencies == (
        Inconsistency(
            source_id="r2",
            name=NAME,
            destination_id="dest-r2",
            check="steps",
            detail="3 in source, 1 in destination",
        ),
    )


def test_file_links_missing_from_the_destination_or_unresolved_are_inconsistent() -> None:
    destination = FakeDestination(
        [
            _migrated("linked", file_ids=["kept", "lost"]),
            _migrated("partial-links", **{UNRESOLVED_FILE_IDS: "s1,s2"}),
        ],
        {},
        files=frozenset({"kept"}),
    )

    diff = _diff(destination, FakeSteps({}), _discovered("linked", "partial-links"))

    assert diff.results.inconsistencies == (
        Inconsistency(
            source_id="linked",
            name=NAME,
            destination_id="dest-linked",
            check="linked-files-missing",
            file_ids=("lost",),
        ),
        Inconsistency(
            source_id="partial-links",
            name=NAME,
            destination_id="dest-partial-links",
            check="source-files-unlinked",
            file_ids=("s1", "s2"),
        ),
    )


def test_links_removed_from_a_complete_copy_are_inconsistent() -> None:
    """Linkable source files the copy no longer links are reported, even if the files exist."""
    destination = FakeDestination(
        [_migrated("r", file_ids=["dest-a"], **{UNRESOLVED_FILE_IDS: "c"})],
        {},
        files=frozenset({"dest-a", "dest-b"}),
    )

    diff = _diff(destination, FakeSteps({}), _discovered("r", file_ids=["a", "b", "c"]))

    assert [(issue.check, issue.detail) for issue in diff.results.inconsistencies] == [
        ("linked-files-removed", "2 in source, 1 in destination"),
        ("source-files-unlinked", ""),
    ]
    assert diff.results.inconsistent_count == 1
