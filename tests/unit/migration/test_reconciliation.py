"""Tests for batch-scoped Test Monitor destination reconciliation."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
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
from slcli.migration.flows.batching import merge_reconciliation
from slcli.migration.testmonitor.client import Product, Result, ResultStatus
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
    ProductReconciliation,
    ResultReconciliation,
    reconcile_products,
    reconcile_results,
    split_result_batches,
)
from slcli.migration.workspaces import MappedWorkspace, WorkspaceMapping

MIGRATION = "00000000-0000-4000-8000-000000000001"
SOURCE = "source.example"
STARTED_AT = datetime(2026, 1, 1, tzinfo=timezone.utc)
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


def test_merge_reconciliation_preserves_all_batch_outcomes() -> None:
    """Merge recovered writes without losing new successes, errors, or conflicts."""
    migrated = MigratedItem(source_id="new", destination_id="dest-new")
    accepted = MigratedItem(source_id="accepted", destination_id="dest-accepted")
    deleted = MigratedItem(source_id="deleted", destination_id="dest-deleted")
    result = BatchResult(
        resource="results",
        batch=3,
        migrated=(migrated,),
        failed=(FailedItem(source_id="failed", stage="steps", error_type="HTTPError"),),
        conflicts=(
            ProductConflict(source_id="conflict", part_number="PN", expected_workspace="Lab"),
        ),
    )

    merged = merge_reconciliation(result, (accepted,), (deleted,))

    assert merged == BatchResult(
        resource="results",
        batch=3,
        migrated=(migrated,),
        accepted=(accepted,),
        deleted=(deleted,),
        failed=result.failed,
        conflicts=result.conflicts,
    )


def _properties(source_id: str, *, migration_id: str = MIGRATION) -> dict[str, Optional[str]]:
    return {
        SOURCE_ID: source_id,
        SOURCE_HOSTNAME: SOURCE,
        MIGRATION_ID: migration_id,
    }


def _result(
    source_id: str,
    status: str,
    destination_id: str,
    *,
    migration_id: str = MIGRATION,
    source_hostname: str = SOURCE,
) -> Result:
    return Result(
        id=destination_id,
        status=ResultStatus(status_type="PASSED"),
        updated_at=STARTED_AT,
        properties={
            **_properties(source_id, migration_id=migration_id),
            SOURCE_HOSTNAME: source_hostname,
            STATUS: status,
        },
    )


def _discovered_result(
    source_id: str, started_at: Optional[datetime] = STARTED_AT, workspace: str = "Lab"
) -> DiscoveredResult:
    return DiscoveredResult(
        id=source_id,
        product_id=None,
        workspace=workspace,
        status="PASSED",
        updated_at=STARTED_AT,
        started_at=started_at,
    )


@dataclass
class FakeDestination:
    """Destination state and write operations for reconciliation tests."""

    products: List[Product] = field(default_factory=list)
    results: List[Result] = field(default_factory=list)
    deleted_ids: List[str] = field(default_factory=list)

    def query_products(self) -> Iterable[Product]:
        return self.products

    def query_reconciliation_results(
        self,
        workspace_id: str,
        source_ids: Sequence[str],
        migration_id: str,
        source_hostname: str,
        started_at: Sequence[datetime],
    ) -> Iterable[Result]:
        return [result for result in self.results if result.properties.get(SOURCE_ID) in source_ids]

    def delete_results(self, ids: Sequence[str]) -> None:
        self.deleted_ids.extend(ids)


def test_reconcile_products_accepts_only_existing_product_from_this_migration() -> None:
    destination = FakeDestination(
        products=[
            Product(id="dest-p1", part_number="PN-1", properties=_properties("p1")),
        ]
    )

    outcome = reconcile_products(
        destination,
        CONTEXT,
        [DiscoveredProduct(id="p1", workspace="Lab"), DiscoveredProduct(id="p2", workspace="Lab")],
    )

    assert outcome == ProductReconciliation(
        pending=(DiscoveredProduct(id="p2", workspace="Lab"),),
        accepted=(MigratedItem(source_id="p1", destination_id="dest-p1"),),
    )


def test_reconcile_products_ignores_foreign_matches() -> None:
    foreign = Product(
        id="dest-p1",
        part_number="PN-1",
        properties=_properties("p1", migration_id="another-migration"),
    )
    owned = Product(id="owned-p1", part_number="PN-1", properties=_properties("p1"))
    destination = FakeDestination(products=[foreign, owned])
    requested = [DiscoveredProduct(id="p1", workspace="Lab")]

    assert reconcile_products(destination, CONTEXT, requested) == ProductReconciliation(
        pending=(), accepted=(MigratedItem(source_id="p1", destination_id="owned-p1"),)
    )
    assert reconcile_products(
        FakeDestination(products=[foreign]), CONTEXT, requested
    ) == ProductReconciliation(pending=tuple(requested), accepted=())


def test_reconcile_results_accepts_complete_and_deletes_incomplete() -> None:
    destination = FakeDestination(
        results=[
            _result("complete", COMPLETE, "dest-complete"),
            _result("incomplete", INCOMPLETE, "dest-incomplete"),
        ]
    )
    requested = [
        _discovered_result(source_id) for source_id in ("complete", "incomplete", "missing")
    ]

    outcome = reconcile_results(destination, destination, CONTEXT, requested)

    assert outcome == ResultReconciliation(
        pending=(_discovered_result("incomplete"), _discovered_result("missing")),
        accepted=(MigratedItem(source_id="complete", destination_id="dest-complete"),),
        deleted=(MigratedItem(source_id="incomplete", destination_id="dest-incomplete"),),
    )
    assert destination.deleted_ids == ["dest-incomplete"]


def test_reconcile_results_ignores_other_migrations_and_hosts() -> None:
    destination = FakeDestination(
        results=[
            _result("r1", INCOMPLETE, "foreign-r1", migration_id="other"),
            _result("r1", COMPLETE, "owned-r1"),
            _result("r2", INCOMPLETE, "foreign-r2", source_hostname="other.example"),
        ]
    )

    outcome = reconcile_results(
        destination, destination, CONTEXT, [_discovered_result("r1"), _discovered_result("r2")]
    )

    assert outcome == ResultReconciliation(
        pending=(_discovered_result("r2"),),
        accepted=(MigratedItem(source_id="r1", destination_id="owned-r1"),),
        deleted=(),
    )
    assert destination.deleted_ids == []


@pytest.mark.parametrize("duplicate", [False, True])
def test_reconcile_results_validates_entire_batch_before_deleting(duplicate: bool) -> None:
    """Even an owned incomplete result stays untouched when another match conflicts."""
    destination = FakeDestination(
        results=[
            _result("owned", INCOMPLETE, "dest-owned"),
            _result("conflict", COMPLETE if duplicate else "PENDING", "dest-conflict"),
        ]
    )
    if duplicate:
        destination.results.append(_result("conflict", COMPLETE, "duplicate"))
    requested = [_discovered_result("owned"), _discovered_result("conflict")]

    with pytest.raises(
        click.ClickException,
        match="multiple destination matches" if duplicate else "unexpected status",
    ):
        reconcile_results(destination, destination, CONTEXT, requested)

    assert destination.deleted_ids == []


def test_result_batches_keep_execution_windows_and_null_dates_separate() -> None:
    """Dates, workspace boundaries, and missing dates define stable small query ranges."""
    earlier = datetime(2025, 1, 1, tzinfo=timezone.utc)
    results = [
        _discovered_result("null-b", None),
        _discovered_result("later"),
        _discovered_result("other", earlier, "Other"),
        _discovered_result("early-b", earlier),
        _discovered_result("null-a", None),
        _discovered_result("early-a", earlier),
    ]

    batches = split_result_batches(results, 2)

    assert [[result.id for result in batch] for batch in batches] == [
        ["early-a", "early-b"],
        ["later"],
        ["null-a", "null-b"],
        ["other"],
    ]
