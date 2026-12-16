"""Plan discovered Test Monitor resources by reconciling them globally."""

from typing import Iterable, Protocol

from slcli.migration.annotations import COMPLETE, STATUS
from slcli.migration.global_reconciliation import (
    ReconciliationScope,
    previously_migrated,
    source_id,
    split,
)
from slcli.migration.testmonitor.client import Product, Result
from slcli.migration.testmonitor.models import TestMonitorDiscovery


class PlanningQueries(Protocol):
    """Destination reads needed to plan Test Monitor resources."""

    def query_products_migrated_from(
        self, source_hostname: str, workspace_id: str
    ) -> Iterable[Product]:
        """Return the products in one workspace that were migrated from a source server."""
        ...

    def query_results_migrated_from(
        self, source_hostname: str, workspace_id: str
    ) -> Iterable[Result]:
        """Return the results in one workspace that were migrated from a source server."""
        ...


def plan_test_monitor(
    destination: PlanningQueries,
    discovery: TestMonitorDiscovery,
    scope: ReconciliationScope,
) -> TestMonitorDiscovery:
    """Leave out products and complete results that earlier migrations created.

    Incomplete results stay in the plan; batch-wise reconciliation deletes and
    migrates them again.
    """
    migrated_products = {
        source_id(product)
        for product in previously_migrated(
            discovery.products, scope, destination.query_products_migrated_from
        )
    }
    migrated_results = {
        source_id(result)
        for result in previously_migrated(
            discovery.results, scope, destination.query_results_migrated_from
        )
        if result.properties.get(STATUS) == COMPLETE
    }
    products, previous_products = split(discovery.products, migrated_products)
    results, previous_results = split(discovery.results, migrated_results)
    return discovery.model_copy(
        update={
            "products": products,
            "results": results,
            "previously_migrated_products": previous_products,
            "previously_migrated_results": previous_results,
        }
    )
