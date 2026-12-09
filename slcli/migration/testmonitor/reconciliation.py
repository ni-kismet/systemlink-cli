"""Batch-scoped destination reconciliation for Test Monitor migration.

Before a batch migrates, reconciliation finds what this migration already wrote
for it, for example before a cancel or crash. Products written by other
migrations are out of scope. Results that any migration left incomplete are
deleted and migrated again; planning already left out the results other
migrations completed. Migrated results are final, so their execution dates
bound where a batch's results can be on the destination.
"""

import logging
from dataclasses import dataclass
from itertools import groupby
from typing import (
    Any,
    Dict,
    Generic,
    Iterable,
    List,
    NoReturn,
    Optional,
    Protocol,
    Sequence,
    Tuple,
    TypeVar,
)

import click

from slcli.migration.annotations import COMPLETE, INCOMPLETE, SOURCE_ID, STATUS
from slcli.migration.flows.batching import partition
from slcli.migration.testmonitor.client import MigratedResultQuery, Product, Result
from slcli.migration.testmonitor.migration import MigrationContext
from slcli.migration.testmonitor.models import (
    BatchResult,
    DiscoveredProduct,
    DiscoveredResult,
    MigratedItem,
)

_logger = logging.getLogger(__name__)
_Discovered = TypeVar("_Discovered", DiscoveredProduct, DiscoveredResult)
_Record = TypeVar("_Record", Product, Result)


class MigratedQueries(Protocol):
    """Destination reads that find what this migration already wrote."""

    def query_migrated_products(
        self, migration_id: str, source_hostname: str, source_ids: Sequence[str]
    ) -> Iterable[Product]:
        """Return products this migration created from the given source products."""
        ...

    def query_migrated_results(self, query: MigratedResultQuery) -> Iterable[Result]:
        """Return results any migration created from one batch of source results."""
        ...


class ResultDeleter(Protocol):
    """Deletion needed to remove incomplete results."""

    def delete_results(self, ids: Sequence[str]) -> None:
        """Delete results and their steps."""
        ...


@dataclass(frozen=True)
class Reconciliation(Generic[_Discovered]):
    """A batch split by what this migration already wrote to the destination.

    Attributes:
        to_migrate: Items to migrate now.
        already_migrated: Items this migration completed earlier.
        deleted: Incomplete results removed so they can be migrated again.
    """

    to_migrate: Tuple[_Discovered, ...]
    already_migrated: Tuple[MigratedItem, ...] = ()
    deleted: Tuple[MigratedItem, ...] = ()


def split_result_batches(
    results: Sequence[DiscoveredResult], size: int
) -> List[List[DiscoveredResult]]:
    """Batch results by workspace and execution date; undated results form their own batches."""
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
    destination: MigratedQueries,
    context: MigrationContext,
    products: Sequence[DiscoveredProduct],
) -> Reconciliation[DiscoveredProduct]:
    """Skip products this migration already created."""
    migrated = _by_source_id(
        "product",
        destination.query_migrated_products(
            context.migration_id, context.source_hostname, [product.id for product in products]
        ),
    )
    return Reconciliation(
        to_migrate=tuple(product for product in products if product.id not in migrated),
        already_migrated=_migrated_items(products, migrated),
    )


def reconcile_results(
    destination: MigratedQueries,
    writer: ResultDeleter,
    context: MigrationContext,
    results: Sequence[DiscoveredResult],
) -> Reconciliation[DiscoveredResult]:
    """Skip results already completed and delete every copy a migration left incomplete."""
    migrated = list(destination.query_migrated_results(_result_batch_query(context, results)))
    complete = _by_source_id(
        "result", (result for result in migrated if _result_status(result) == COMPLETE)
    )
    incomplete = tuple(
        MigratedItem(source_id=str(result.properties[SOURCE_ID]), destination_id=result.id)
        for result in migrated
        if _result_status(result) == INCOMPLETE
    )
    return Reconciliation(
        to_migrate=tuple(result for result in results if result.id not in complete),
        already_migrated=_migrated_items(results, complete),
        deleted=_delete_results(writer, incomplete),
    )


def merge_reconciliation(result: BatchResult, reconciliation: Reconciliation[Any]) -> BatchResult:
    """Add a batch's reconciled items to the outcome of migrating the rest of it."""
    return BatchResult(
        resource=result.resource,
        batch=result.batch,
        migrated=result.migrated,
        already_migrated=reconciliation.already_migrated,
        deleted=reconciliation.deleted,
        failed=result.failed,
        conflicts=result.conflicts,
    )


def _result_batch_query(
    context: MigrationContext, results: Sequence[DiscoveredResult]
) -> MigratedResultQuery:
    """Bound a batch by its workspace and execution dates.

    Raises:
        ValueError: If the batch spans workspaces or mixes dated and undated results.
            ``split_result_batches`` never builds such a batch.
    """
    workspaces = {result.workspace for result in results}
    dates = [result.started_at for result in results if result.started_at is not None]
    if len(workspaces) != 1 or len(dates) not in (0, len(results)):
        raise ValueError("A result batch must be one workspace, either all dated or all undated")
    return MigratedResultQuery(
        source_hostname=context.source_hostname,
        workspace_id=context.mapping.workspace(workspaces.pop()).destination_id,
        source_ids=tuple(result.id for result in results),
        started_at=(min(dates), max(dates)) if dates else None,
    )


def _by_source_id(resource: str, records: Iterable[_Record]) -> Dict[Optional[str], _Record]:
    """Index destination records by source ID; a source written twice is a conflict."""
    by_source_id: Dict[Optional[str], _Record] = {}
    for record in records:
        source_id = record.properties.get(SOURCE_ID)
        if source_id in by_source_id:
            _raise_conflict(resource, str(source_id), "multiple destination matches")
        by_source_id[source_id] = record
    return by_source_id


def _result_status(result: Result) -> str:
    status = result.properties.get(STATUS)
    if status not in (COMPLETE, INCOMPLETE):
        _raise_conflict("result", str(result.properties.get(SOURCE_ID)), f"status {status!r}")
    return str(status)


def _migrated_items(
    items: Sequence[_Discovered], records: Dict[Optional[str], _Record]
) -> Tuple[MigratedItem, ...]:
    return tuple(
        MigratedItem(source_id=item.id, destination_id=records[item.id].id)
        for item in items
        if item.id in records
    )


def _delete_results(
    writer: ResultDeleter, items: Tuple[MigratedItem, ...]
) -> Tuple[MigratedItem, ...]:
    if items:
        writer.delete_results([item.destination_id for item in items])
    for item in items:
        _logger.warning("Deleted: result=%s source=%s", item.destination_id, item.source_id)
    return items


def _raise_conflict(resource: str, source_id: str, reason: str) -> NoReturn:
    """Log a reconciliation conflict and stop without changing the resource."""
    message = f"Cannot reconcile {resource} {source_id}: {reason}"
    _logger.error(message)
    raise click.ClickException(message)
