"""Prefect tasks that migrate Test Monitor resources in batches."""

import hashlib
import json
from typing import Dict, List
from urllib.parse import urlparse

from prefect import task, unmapped
from prefect.cache_policies import INPUTS

from slcli.migration.connection import MigrationConnection, resolve_migration_connection
from slcli.migration.flows.batching import (
    after_all,
    gather_batches,
    partition,
    shared_task_args,
)
from slcli.migration.flows.service import service_task
from slcli.migration.flows.task_log import log_task_outcome
from slcli.migration.testmonitor.client import TestMonitorClient
from slcli.migration.testmonitor.completion import complete_results
from slcli.migration.testmonitor.migration import (
    MigrationContext,
    log_batch,
    migrate_products,
    migrate_results,
)
from slcli.migration.testmonitor.models import (
    BatchResult,
    DiscoveredProduct,
    DiscoveredResult,
    TestMonitorDiscovery,
    TestMonitorMigration,
)
from slcli.migration.testmonitor.reconciliation import (
    merge_reconciliation,
    reconcile_products,
    reconcile_results,
    split_result_batches,
)
from slcli.migration.testmonitor.writer import TestMonitorWriter
from slcli.migration.workspaces import WorkspaceMapping


def _context(
    migration_id: str, source: MigrationConnection, mapping: WorkspaceMapping
) -> MigrationContext:
    return MigrationContext(
        migration_id=migration_id,
        source_hostname=urlparse(source.base_url).hostname or source.base_url,
        mapping=mapping,
    )


# Prefect only runs this body for an uncached batch. Reconciliation handles
# destination writes left by a batch that was cancelled or crashed.
@task(
    name="migrate-test-monitor-products",
    task_run_name="products-{batch}",
    persist_result=True,
    result_serializer="json",
    cache_result_in_memory=False,
    cache_policy=INPUTS,
    on_completion=[log_task_outcome],
)
def migrate_products_task(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    mapping: WorkspaceMapping,
    batch: int,
    products: List[DiscoveredProduct],
) -> BatchResult:
    """Migrate one batch of products. Inputs are references, never credentials."""
    source_connection = resolve_migration_connection(source_profile)
    destination_connection = resolve_migration_connection(destination_profile)
    context = _context(migration_id, source_connection, mapping)
    source = TestMonitorClient(source_connection)
    destination = TestMonitorWriter(destination_connection)
    reconciliation = reconcile_products(
        TestMonitorClient(destination_connection), context, products
    )
    result = migrate_products(source, destination, context, batch, reconciliation.to_migrate)
    result = merge_reconciliation(result, reconciliation)
    log_batch(result)
    return result


# Prefect only runs this body for an uncached batch. Reconciliation handles
# destination writes left by a batch that was cancelled or crashed.
@task(
    name="migrate-test-monitor-results",
    task_run_name="results-{batch}",
    persist_result=True,
    result_serializer="json",
    cache_result_in_memory=False,
    cache_policy=INPUTS - "file_id_map",
    on_completion=[log_task_outcome],
)
def migrate_results_task(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    mapping: WorkspaceMapping,
    batch: int,
    results: List[DiscoveredResult],
    file_id_map: Dict[str, str],
    file_id_map_digest: str,  # for caching purposes, we include a digest of the map instead of hashing the entire map
) -> BatchResult:
    """Migrate results; the shared file map's digest participates in the cache key."""
    source_connection = resolve_migration_connection(source_profile)
    destination_connection = resolve_migration_connection(destination_profile)
    context = _context(migration_id, source_connection, mapping)
    source = TestMonitorClient(source_connection)
    destination = TestMonitorWriter(destination_connection)
    reconciliation = reconcile_results(
        TestMonitorClient(destination_connection),
        destination,
        context,
        results,
    )
    result = migrate_results(
        source, destination, context, batch, reconciliation.to_migrate, file_id_map
    )
    result = merge_reconciliation(result, reconciliation)
    log_batch(result)
    return result


@service_task("migrate-test-monitor")
def migrate_test_monitor_task(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    mapping: WorkspaceMapping,
    discovery: TestMonitorDiscovery,
    product_batch_size: int,
    result_batch_size: int,
    file_id_map: Dict[str, str],
) -> TestMonitorMigration:
    """Migrate products, then results with their steps, in batch tasks.

    Results reference products by part number, so result batches wait for every
    product batch to finish. They run even when products failed: those results
    still migrate, but their source-to-destination product mapping is ambiguous
    and will need review. This will eventually be reported as a warning.
    Migrated results are then marked COMPLETE.

    Args:
        migration_id: Migration that scopes task cache keys.
        source_profile: Name of the source profile.
        destination_profile: Name of the destination profile.
        mapping: Resolved source-to-destination workspaces.
        discovery: Discovered Test Monitor resources.
        product_batch_size: Products per migration task.
        result_batch_size: Results, with their steps, per migration task.
        file_id_map: Pre-allocated destination IDs keyed by source file ID.

    Raises:
        ValueError: If the destination profile is readonly or a completion update fails.
    """
    destination = resolve_migration_connection(destination_profile)
    # Reject before batches run; reconciliation can delete incomplete results.
    if destination.readonly:
        raise ValueError(f"Profile '{destination_profile}' is in readonly mode")
    common = shared_task_args(migration_id, source_profile, destination_profile, mapping)
    product_batches = partition(discovery.products, product_batch_size)
    products = migrate_products_task.map(
        *common, list(range(len(product_batches))), product_batches
    )
    result_batches = split_result_batches(discovery.results, result_batch_size)
    file_id_map_digest = hashlib.sha256(
        json.dumps(file_id_map, sort_keys=True).encode("utf-8")
    ).hexdigest()
    # use `unmapped` to pass the entire file_id_map and its digest to each mapped task
    results = migrate_results_task.map(
        *common,
        list(range(len(result_batches))),
        result_batches,
        unmapped(file_id_map),
        unmapped(file_id_map_digest),
        wait_for=after_all(products),
    )
    migration = TestMonitorMigration(
        products=tuple(gather_batches("products", product_batches, products)),
        results=tuple(gather_batches("results", result_batches, results)),
    )
    complete_results(TestMonitorWriter(destination), migration)
    return migration
