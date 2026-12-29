"""Tests for planning discovered Test Monitor resources against the destination."""

from datetime import datetime, timezone
from typing import List

from slcli.migration.annotations import COMPLETE, INCOMPLETE, MIGRATION_ID, SOURCE_ID, STATUS
from slcli.migration.global_reconciliation import ReconciliationScope
from slcli.migration.testmonitor.client import Product, Result, ResultStatus
from slcli.migration.testmonitor.models import (
    DiscoveredProduct,
    DiscoveredResult,
    TestMonitorDiscovery,
)
from slcli.migration.testmonitor.planning import plan_test_monitor

SCOPE = ReconciliationScope(
    migration_id="this",
    source_hostname="source.example",
    destination_workspace_ids={"Lab": "lab-dest"},
)
UPDATED = datetime(2026, 1, 1, tzinfo=timezone.utc)


class FakeDestination:
    """Products and results that an earlier migration created in the Lab destination."""

    def query_products_migrated_from(
        self, source_hostname: str, workspace_id: str
    ) -> List[Product]:
        return [
            Product(
                id="dest-p1",
                part_number="PN",
                properties={SOURCE_ID: "p1", MIGRATION_ID: "earlier"},
            )
        ]

    def query_results_migrated_from(self, source_hostname: str, workspace_id: str) -> List[Result]:
        return [_migrated_result("complete", COMPLETE), _migrated_result("partial", INCOMPLETE)]


def _migrated_result(source_id: str, status: str) -> Result:
    return Result(
        id=f"dest-{source_id}",
        status=ResultStatus(status_type="PASSED"),
        updated_at=UPDATED,
        started_at=UPDATED,
        properties={SOURCE_ID: source_id, MIGRATION_ID: "earlier", STATUS: status},
    )


def _result(result_id: str) -> DiscoveredResult:
    return DiscoveredResult(
        id=result_id,
        product_id=None,
        workspace="Lab",
        status="PASSED",
        updated_at=UPDATED,
        started_at=UPDATED,
    )


def test_plan_leaves_out_products_and_complete_results_from_earlier_migrations() -> None:
    """Incomplete results stay planned so batch-wise reconciliation recreates them."""
    p1, p2 = DiscoveredProduct(id="p1", workspace="Lab"), DiscoveredProduct(
        id="p2", workspace="Lab"
    )
    complete, partial, new = _result("complete"), _result("partial"), _result("new")
    discovery = TestMonitorDiscovery(products=(p1, p2), results=(complete, partial, new))

    plan = plan_test_monitor(FakeDestination(), discovery, SCOPE)

    assert plan == TestMonitorDiscovery(
        products=(p2,),
        results=(partial, new),
        previously_migrated_products=(p1,),
        previously_migrated_results=(complete,),
    )
