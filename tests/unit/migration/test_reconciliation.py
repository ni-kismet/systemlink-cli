"""Tests for batch-scoped Test Monitor destination reconciliation."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Iterable, List, Optional, Sequence

import click
import pytest

from slcli.migration.annotations import (
    COMPLETE,
    INCOMPLETE,
    MIGRATION_ID,
    SOURCE_HOSTNAME,
    SOURCE_ID,
    STATUS,
)
from slcli.migration.testmonitor.client import (
    MigratedResultQuery,
    Product,
    Result,
    ResultStatus,
)
from slcli.migration.testmonitor.migration import MigrationContext
from slcli.migration.testmonitor.models import (
    BatchResult,
    DiscoveredProduct,
    DiscoveredResult,
    FailedItem,
    MigratedItem,
    ProductConflict,
)
from slcli.migration.testmonitor.reconciliation import (
    Reconciliation,
    merge_reconciliation,
    reconcile_products,
    reconcile_results,
    split_result_batches,
)
from slcli.migration.workspaces import MappedWorkspace, WorkspaceMapping

MIGRATION = "00000000-0000-4000-8000-000000000001"
SOURCE = "source.example"
EARLIER = datetime(2025, 1, 1, tzinfo=timezone.utc)
LATER = datetime(2026, 1, 1, tzinfo=timezone.utc)
CONTEXT = MigrationContext(
    migration_id=MIGRATION,
    source_hostname=SOURCE,
    mapping=WorkspaceMapping(
        workspaces=(
            MappedWorkspace(
                source_name="Lab",
                source_id="source-ws",
                destination_name="Dest",
                destination_id="destination-ws",
            ),
        )
    ),
)


def _product(
    source_id: str,
    destination_id: str,
    migration_id: str = MIGRATION,
    source_hostname: str = SOURCE,
) -> Product:
    return Product(
        id=destination_id,
        part_number="PN",
        properties={
            SOURCE_ID: source_id,
            MIGRATION_ID: migration_id,
            SOURCE_HOSTNAME: source_hostname,
        },
    )


def _result(
    source_id: str,
    destination_id: str,
    status: str = COMPLETE,
    *,
    workspace: str = "destination-ws",
    started_at: Optional[datetime] = LATER,
    migration_id: str = MIGRATION,
    source_hostname: str = SOURCE,
) -> Result:
    return Result(
        id=destination_id,
        workspace=workspace,
        started_at=started_at,
        status=ResultStatus(status_type="PASSED"),
        updated_at=LATER,
        properties={
            SOURCE_ID: source_id,
            STATUS: status,
            MIGRATION_ID: migration_id,
            SOURCE_HOSTNAME: source_hostname,
        },
    )


def _discovered(
    source_id: str, started_at: Optional[datetime] = LATER, workspace: str = "Lab"
) -> DiscoveredResult:
    return DiscoveredResult(
        id=source_id,
        product_id=None,
        workspace=workspace,
        status="PASSED",
        updated_at=LATER,
        started_at=started_at,
    )


@dataclass
class FakeDestination:
    """Destination records filtered as they would be by the migration queries."""

    products: List[Product] = field(default_factory=list)
    results: List[Result] = field(default_factory=list)
    result_queries: List[MigratedResultQuery] = field(default_factory=list)
    deleted_ids: List[str] = field(default_factory=list)

    def query_migrated_products(
        self, migration_id: str, source_hostname: str, source_ids: Sequence[str]
    ) -> Iterable[Product]:
        return [
            p
            for p in self.products
            if p.properties.get(SOURCE_ID) in source_ids
            and p.properties.get(MIGRATION_ID) == migration_id
            and p.properties.get(SOURCE_HOSTNAME) == source_hostname
        ]

    def query_migrated_results(self, query: MigratedResultQuery) -> Iterable[Result]:
        self.result_queries.append(query)
        matches = []
        for result in self.results:
            if (
                result.properties.get(SOURCE_ID) not in query.source_ids
                or result.properties.get(SOURCE_HOSTNAME) != query.source_hostname
                or result.workspace != query.workspace_id
            ):
                continue
            if query.started_at is None:
                if result.started_at is not None:
                    continue
            else:
                lower, upper = query.started_at
                lower = lower.replace(microsecond=0)
                upper = upper.replace(microsecond=0) + timedelta(seconds=1)
                if result.started_at is None or not lower <= result.started_at <= upper:
                    continue
            matches.append(result)
        return matches

    def delete_results(self, ids: Sequence[str]) -> None:
        self.deleted_ids.extend(ids)


def test_reconcile_products_skips_products_already_migrated() -> None:
    destination = FakeDestination(
        products=[
            _product("p1", "dest-p1"),
            _product("p1", "other-migration", migration_id="other"),
            _product("p1", "other-source", source_hostname="other.example"),
        ]
    )
    p1, p2 = DiscoveredProduct(id="p1", workspace="Lab"), DiscoveredProduct(
        id="p2", workspace="Lab"
    )

    outcome = reconcile_products(destination, CONTEXT, [p1, p2])

    assert outcome == Reconciliation(
        to_migrate=(p2,),
        already_migrated=(MigratedItem(source_id="p1", destination_id="dest-p1"),),
    )


def test_reconcile_results_skips_complete_and_deletes_incomplete() -> None:
    destination = FakeDestination(
        results=[
            _result("complete", "dest-complete"),
            _result("partial", "dest-partial", INCOMPLETE),
        ]
    )
    complete, partial, missing = (
        _discovered("complete"),
        _discovered("partial"),
        _discovered("missing"),
    )

    outcome = reconcile_results(destination, destination, CONTEXT, [complete, partial, missing])

    assert (outcome, destination.deleted_ids) == (
        Reconciliation(
            to_migrate=(partial, missing),
            already_migrated=(MigratedItem(source_id="complete", destination_id="dest-complete"),),
            deleted=(MigratedItem(source_id="partial", destination_id="dest-partial"),),
        ),
        ["dest-partial"],
    )


def test_reconcile_results_deletes_every_incomplete_copy_from_any_migration() -> None:
    destination = FakeDestination(
        results=[
            _result("a", "this-migration", INCOMPLETE),
            _result("a", "other-migration", INCOMPLETE, migration_id="other"),
        ]
    )
    a = _discovered("a")

    outcome = reconcile_results(destination, destination, CONTEXT, [a])

    assert (outcome, destination.deleted_ids) == (
        Reconciliation(
            to_migrate=(a,),
            deleted=(
                MigratedItem(source_id="a", destination_id="this-migration"),
                MigratedItem(source_id="a", destination_id="other-migration"),
            ),
        ),
        ["this-migration", "other-migration"],
    )


def test_reconcile_results_ignores_records_outside_batch_scope() -> None:
    destination = FakeDestination(
        results=[
            _result("a", "dest-a", started_at=EARLIER),
            _result("b", "dest-b", started_at=LATER),
            _result("a", "other-workspace", INCOMPLETE, workspace="other"),
            _result("a", "other-source", INCOMPLETE, source_hostname="other.example"),
            _result("a", "before-window", INCOMPLETE, started_at=EARLIER - timedelta(days=1)),
            _result("a", "after-window", INCOMPLETE, started_at=LATER + timedelta(days=1)),
            _result("a", "undated", INCOMPLETE, started_at=None),
            _result("other", "other-id", INCOMPLETE, started_at=EARLIER),
        ]
    )
    a, b = _discovered("a", EARLIER), _discovered("b", LATER)

    outcome = reconcile_results(destination, destination, CONTEXT, [a, b])

    assert (outcome, destination.deleted_ids) == (
        Reconciliation(
            to_migrate=(),
            already_migrated=(
                MigratedItem(source_id="a", destination_id="dest-a"),
                MigratedItem(source_id="b", destination_id="dest-b"),
            ),
        ),
        [],
    )


def test_reconcile_undated_results_ignores_dated_records() -> None:
    destination = FakeDestination(
        results=[
            _result("a", "undated", INCOMPLETE, started_at=None),
            _result("a", "dated", INCOMPLETE),
        ]
    )
    a = _discovered("a", None)

    outcome = reconcile_results(destination, destination, CONTEXT, [a])

    assert (outcome, destination.deleted_ids) == (
        Reconciliation(
            to_migrate=(a,),
            deleted=(MigratedItem(source_id="a", destination_id="undated"),),
        ),
        ["undated"],
    )


@pytest.mark.parametrize(
    "batch, started_at",
    [
        ([_discovered("a", LATER), _discovered("b", EARLIER)], (EARLIER, LATER)),
        ([_discovered("a", None), _discovered("b", None)], None),
    ],
)
def test_reconcile_results_queries_the_batch_workspace_and_execution_window(
    batch: List[DiscoveredResult], started_at: Optional[tuple[datetime, datetime]]
) -> None:
    destination = FakeDestination()

    reconcile_results(destination, destination, CONTEXT, batch)

    assert destination.result_queries == [
        MigratedResultQuery(
            source_hostname=SOURCE,
            workspace_id="destination-ws",
            source_ids=("a", "b"),
            started_at=started_at,
        )
    ]


@pytest.mark.parametrize(
    "batch",
    [
        [_discovered("a"), _discovered("b", workspace="Other")],
        [_discovered("a"), _discovered("b", None)],
    ],
    ids=["mixed-workspaces", "mixed-dates"],
)
def test_reconcile_results_rejects_batches_it_cannot_bound(batch: List[DiscoveredResult]) -> None:
    with pytest.raises(ValueError, match="one workspace, either all dated or all undated"):
        reconcile_results(FakeDestination(), FakeDestination(), CONTEXT, batch)


@pytest.mark.parametrize(
    "conflicting, reason",
    [
        ([_result("b", "dest-b"), _result("b", "dest-b2")], "multiple destination matches"),
        ([_result("b", "dest-b", "PENDING")], "status 'PENDING'"),
    ],
    ids=["duplicate", "unknown-status"],
)
def test_reconcile_results_deletes_nothing_when_a_batch_conflicts(
    conflicting: List[Result], reason: str
) -> None:
    destination = FakeDestination(results=[_result("a", "dest-a", INCOMPLETE), *conflicting])

    with pytest.raises(click.ClickException, match=reason):
        reconcile_results(destination, destination, CONTEXT, [_discovered("a"), _discovered("b")])

    assert destination.deleted_ids == []


def test_merge_reconciliation_keeps_every_batch_outcome() -> None:
    migrated = MigratedItem(source_id="new", destination_id="dest-new")
    already_migrated = MigratedItem(source_id="old", destination_id="dest-old")
    deleted = MigratedItem(source_id="partial", destination_id="dest-partial")
    failed = FailedItem(source_id="failed", stage="steps", error_type="HTTPError")
    conflict = ProductConflict(source_id="conflict", part_number="PN", expected_workspace="Lab")

    merged = merge_reconciliation(
        BatchResult(
            resource="results",
            batch=3,
            migrated=(migrated,),
            failed=(failed,),
            conflicts=(conflict,),
        ),
        Reconciliation(to_migrate=(), already_migrated=(already_migrated,), deleted=(deleted,)),
    )

    assert merged == BatchResult(
        resource="results",
        batch=3,
        migrated=(migrated,),
        already_migrated=(already_migrated,),
        deleted=(deleted,),
        failed=(failed,),
        conflicts=(conflict,),
    )


def test_result_batches_split_by_workspace_and_dated_or_undated_in_date_order() -> None:
    results = [
        _discovered("undated-b", None),
        _discovered("later"),
        _discovered("other", EARLIER, "Other"),
        _discovered("early-b", EARLIER),
        _discovered("undated-a", None),
        _discovered("early-a", EARLIER),
    ]

    batches = split_result_batches(results, 2)

    assert [[result.id for result in batch] for batch in batches] == [
        ["early-a", "early-b"],
        ["later"],
        ["undated-a", "undated-b"],
        ["other"],
    ]
