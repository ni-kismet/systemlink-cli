"""Diff discovered Test Monitor resources with their migrated destination copies."""

from datetime import timezone
from typing import Iterable, Iterator, Mapping, Protocol, Sequence, Set, Tuple

from pydantic import BaseModel, ConfigDict

from slcli.migration.annotations import COMPLETE, STATUS, UNRESOLVED_FILE_IDS
from slcli.migration.diff import (
    Check,
    DiffScope,
    DiffState,
    Inconsistency,
    ItemDiff,
    MigratedCopy,
    ResourceDiff,
    classify,
    migrated_copy,
    resource_diff,
    scan_destination,
)
from slcli.migration.testmonitor.client import Product, Result
from slcli.migration.testmonitor.models import (
    DiscoveredProduct,
    DiscoveredResult,
    TestMonitorDiscovery,
)

STEP_COUNT_BATCH_SIZE = 100


class TestMonitorDiff(BaseModel):
    """The diff of Test Monitor products and results."""

    __test__ = False
    model_config = ConfigDict(frozen=True)

    products: ResourceDiff
    results: ResourceDiff


class StepCounts(Protocol):
    """Step counts of results on one server."""

    def count_steps(self, result_ids: Sequence[str]) -> int:
        """Return how many steps the given results have in total."""
        ...

    def count_steps_by_result(self, result_ids: Sequence[str]) -> Mapping[str, int]:
        """Return how many steps each of the given results has."""
        ...


class DestinationTestMonitor(StepCounts, Protocol):
    """Destination Test Monitor reads needed by a diff."""

    def query_products_in_workspace(self, workspace_id: str) -> Iterable[Product]:
        """Return every product in one workspace."""
        ...

    def query_results_in_workspace(self, workspace_id: str) -> Iterable[Result]:
        """Return every result in one workspace."""
        ...


class DestinationFiles(Protocol):
    """Destination file reads needed to check result file links."""

    def query_existing_ids(self, ids: Sequence[str]) -> Set[str]:
        """Return which of the given file IDs exist."""
        ...


def diff_test_monitor(
    source: StepCounts,
    destination: DestinationTestMonitor,
    files: DestinationFiles,
    discovery: TestMonitorDiscovery,
    scope: DiffScope,
) -> TestMonitorDiff:
    """Diff products and results, then check the steps and files of complete results."""
    product_scan = scan_destination(
        discovery.products, scope, destination.query_products_in_workspace, migrated_copy
    )
    result_scan = scan_destination(
        discovery.results, scope, destination.query_results_in_workspace, _result_copy
    )
    results = classify(discovery.results, result_scan, result_name)
    # Incomplete results are already reported by their state, so only complete ones are checked.
    complete = [item for item in results if item.state is DiffState.COMPLETE]
    inconsistencies = (
        *_step_mismatches(source, destination, complete),
        *_file_link_issues(files, complete, {r.id: r for r in discovery.results}),
    )
    return TestMonitorDiff(
        products=resource_diff(
            classify(discovery.products, product_scan, product_name), product_scan
        ),
        results=resource_diff(results, result_scan, inconsistencies),
    )


def product_name(product: DiscoveredProduct) -> str:
    """Return a product's part number, which identifies it to users."""
    return product.part_number or product.id


def result_name(result: DiscoveredResult) -> str:
    """Return ``program name [part number] (started at)`` for a result."""
    started = result.started_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return f"{result.program_name or 'Unnamed program'} [{result.part_number or 'no part number'}] ({started})"


def _result_copy(result: Result) -> MigratedCopy:
    unresolved = result.properties.get(UNRESOLVED_FILE_IDS)
    return migrated_copy(
        result,
        complete=result.properties.get(STATUS) == COMPLETE,
        file_ids=tuple(result.file_ids),
        unresolved_file_ids=tuple(unresolved.split(",")) if unresolved else (),
    )


def _step_mismatches(
    source: StepCounts, destination: StepCounts, items: Sequence[ItemDiff]
) -> Iterator[Inconsistency]:
    """Compare step totals per batch, counting each result's steps only in uneven batches.

    Most batches match, costing two count requests each. A mismatch on a complete result means
    its steps changed on either server after migration, or a migration bug.

    Differences that exactly cancel out within a batch go unnoticed. Since any mismatch is
    already unlikely, that tradeoff keeps the common case cheap.
    """
    for start in range(0, len(items), STEP_COUNT_BATCH_SIZE):
        batch = items[start : start + STEP_COUNT_BATCH_SIZE]
        source_ids = [item.source_id for item in batch]
        destination_ids = [_destination_id(item) for item in batch]
        if source.count_steps(source_ids) == destination.count_steps(destination_ids):
            continue
        source_counts = source.count_steps_by_result(source_ids)
        destination_counts = destination.count_steps_by_result(destination_ids)
        for item in batch:
            expected = source_counts.get(item.source_id, 0)
            actual = destination_counts.get(_destination_id(item), 0)
            if expected != actual:
                yield _inconsistency(
                    item, "steps", f"{expected} in source, {actual} in destination"
                )


def _file_link_issues(
    files: DestinationFiles,
    items: Sequence[ItemDiff],
    discovered: Mapping[str, DiscoveredResult],
) -> Iterator[Inconsistency]:
    """Report results whose file links are not all intact.

    ``linked-files-missing``: the result links destination files that do not exist, so their
    file migration failed or has not completed. ``source-files-unlinked``: the migration could
    not link these source files because they were missing or inaccessible on the source.
    ``linked-files-removed``: the copy links fewer files than the source result's linkable
    files, so links were removed after migration, by a manual edit or a migration bug.
    """
    linked = sorted({file_id for item in items for file_id in item.migrated_copies[0].file_ids})
    existing = files.query_existing_ids(linked)
    for item in items:
        copy = item.migrated_copies[0]
        missing = [file_id for file_id in copy.file_ids if file_id not in existing]
        if missing:
            yield _inconsistency(item, "linked-files-missing", file_ids=tuple(missing))
        expected = set(discovered[item.source_id].file_ids) - set(copy.unresolved_file_ids)
        if len(set(copy.file_ids)) < len(expected):
            yield _inconsistency(
                item,
                "linked-files-removed",
                f"{len(expected)} in source, {len(set(copy.file_ids))} in destination",
            )
        if copy.unresolved_file_ids:
            yield _inconsistency(item, "source-files-unlinked", file_ids=copy.unresolved_file_ids)


def _destination_id(item: ItemDiff) -> str:
    return item.migrated_copies[0].destination_id


def _inconsistency(
    item: ItemDiff, check: Check, detail: str = "", file_ids: Tuple[str, ...] = ()
) -> Inconsistency:
    return Inconsistency(
        source_id=item.source_id,
        name=item.name,
        destination_id=_destination_id(item),
        check=check,
        detail=detail,
        file_ids=file_ids,
    )
