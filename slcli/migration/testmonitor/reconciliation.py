"""Batch-scoped destination reconciliation for Test Monitor migration."""

import logging
from dataclasses import dataclass
from datetime import datetime
from itertools import groupby
from typing import Dict, Iterable, List, Mapping, Protocol, Sequence, Tuple

import click

from slcli.migration.annotations import (
    COMPLETE,
    INCOMPLETE,
    MIGRATION_ID,
    SOURCE_HOSTNAME,
    SOURCE_ID,
    STATUS,
)
from slcli.migration.flows.batching import partition
from slcli.migration.testmonitor.client import Product, Result
from slcli.migration.testmonitor.migration import MigrationContext
from slcli.migration.testmonitor.models import (
    DiscoveredProduct,
    DiscoveredResult,
    MigratedItem,
)

_logger = logging.getLogger(__name__)


class ResultDeleter(Protocol):
    """Deletion operation needed to reconcile incomplete results."""

    def delete_results(self, ids: Sequence[str]) -> None:
        """Delete results and their steps."""
        ...


class DestinationQueries(Protocol):
    """Destination reads needed for batch reconciliation."""

    def query_products(self) -> Iterable[Product]:
        """Return destination products."""
        ...

    def query_reconciliation_results(
        self,
        workspace_id: str,
        source_ids: Sequence[str],
        migration_id: str,
        source_hostname: str,
        started_at: Sequence[datetime],
    ) -> Iterable[Result]:
        """Return owned destination results for one batch's execution-time range."""
        ...


@dataclass(frozen=True)
class ProductReconciliation:
    """Products already on the destination and those still to migrate."""

    pending: Tuple[DiscoveredProduct, ...]
    accepted: Tuple[MigratedItem, ...]


@dataclass(frozen=True)
class ResultReconciliation:
    """Results to migrate after accepting complete and deleting incomplete ones."""

    pending: Tuple[DiscoveredResult, ...]
    accepted: Tuple[MigratedItem, ...]
    deleted: Tuple[MigratedItem, ...]


def split_result_batches(
    results: Sequence[DiscoveredResult], size: int
) -> List[List[DiscoveredResult]]:
    """Batch each workspace by execution time, keeping missing dates in separate batches."""
    ordered = sorted(
        results,
        key=lambda result: (
            result.workspace,
            result.started_at is None,
            result.started_at,
            result.id,
        ),
    )
    return [
        batch
        for _, group in groupby(
            ordered, key=lambda result: (result.workspace, result.started_at is None)
        )
        for batch in partition(list(group), size)
    ]


def reconcile_products(
    destination: DestinationQueries,
    context: MigrationContext,
    products: Sequence[DiscoveredProduct],
) -> ProductReconciliation:
    """Accept products created by this migration and leave foreign products alone."""
    source_ids = {product.id for product in products}
    existing_by_source: Dict[str, list[Product]] = {}
    for existing_product in destination.query_products():
        source_id = existing_product.properties.get(SOURCE_ID)
        if source_id in source_ids and _belongs_to_migration(existing_product.properties, context):
            existing_by_source.setdefault(source_id, []).append(existing_product)

    accepted: list[MigratedItem] = []
    accepted_source_ids = set()
    for discovered_product in products:
        matches = existing_by_source.get(discovered_product.id, [])
        if not matches:
            continue
        if len(matches) != 1:
            _raise_conflict("product", discovered_product.id, "multiple destination matches")
        existing = matches[0]
        accepted.append(MigratedItem(source_id=discovered_product.id, destination_id=existing.id))
        accepted_source_ids.add(discovered_product.id)

    return ProductReconciliation(
        pending=tuple(product for product in products if product.id not in accepted_source_ids),
        accepted=tuple(accepted),
    )


def reconcile_results(
    query_client: DestinationQueries,
    writer: ResultDeleter,
    context: MigrationContext,
    results: Sequence[DiscoveredResult],
) -> ResultReconciliation:
    """Accept complete results and delete this migration's incomplete results."""
    results_by_source_id = {result.id: result for result in results}
    existing_by_source: Dict[str, list[Result]] = {}
    workspaces: Dict[tuple[str, bool], list[DiscoveredResult]] = {}
    for discovered_result in results:
        workspace_id = context.mapping.workspace(discovered_result.workspace).destination_id
        key = (workspace_id, discovered_result.started_at is None)
        workspaces.setdefault(key, []).append(discovered_result)

    for (workspace_id, _), workspace_results in workspaces.items():
        source_ids = [result.id for result in workspace_results]
        for existing_result in query_client.query_reconciliation_results(
            workspace_id,
            source_ids,
            context.migration_id,
            context.source_hostname,
            [result.started_at for result in workspace_results if result.started_at is not None],
        ):
            source_id = existing_result.properties.get(SOURCE_ID)
            if source_id in source_ids and _belongs_to_migration(
                existing_result.properties, context
            ):
                existing_by_source.setdefault(source_id, []).append(existing_result)

    accepted: list[MigratedItem] = []
    to_delete: list[MigratedItem] = []
    accepted_source_ids = set()
    for source_id in results_by_source_id:
        matches = existing_by_source.get(source_id, [])
        if not matches:
            continue
        if len(matches) != 1:
            _raise_conflict("result", source_id, "multiple destination matches")
        existing = matches[0]
        status = existing.properties.get(STATUS)
        item = MigratedItem(source_id=source_id, destination_id=existing.id)
        if status == COMPLETE:
            accepted.append(item)
            accepted_source_ids.add(source_id)
        elif status == INCOMPLETE:
            to_delete.append(item)
        else:
            _raise_conflict("result", source_id, f"unexpected status {status!r}")

    if to_delete:
        writer.delete_results([item.destination_id for item in to_delete])
        for item in to_delete:
            _logger.warning("Deleted: result=%s source=%s", item.destination_id, item.source_id)

    return ResultReconciliation(
        pending=tuple(result for result in results if result.id not in accepted_source_ids),
        accepted=tuple(accepted),
        deleted=tuple(to_delete),
    )


def _belongs_to_migration(
    properties: Mapping[str, str | None],
    context: MigrationContext,
) -> bool:
    return (
        properties.get(SOURCE_HOSTNAME) == context.source_hostname
        and properties.get(MIGRATION_ID) == context.migration_id
    )


def _raise_conflict(resource: str, source_id: str, reason: str) -> None:
    """Log a reconciliation conflict and stop without changing the resource."""
    message = f"Cannot reconcile {resource} {source_id}: {reason}"
    _logger.error(message)
    raise click.ClickException(message)
