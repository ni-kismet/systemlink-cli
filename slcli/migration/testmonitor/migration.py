"""Migrate Test Monitor products, results, and steps one batch at a time.

Records pass through unchanged apart from server-owned fields, destination
routing, source identity annotations, and mapped file references. Data table
references are not migrated yet. Results remain incomplete until the separate
completion stage runs after file transfer.
"""

import json
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import (
    Callable,
    Dict,
    Iterable,
    Iterator,
    List,
    Mapping,
    NamedTuple,
    Optional,
    Sequence,
    Set,
    Tuple,
    Type,
    TypeVar,
)

from slcli.migration.annotations import (
    INCOMPLETE,
    MIGRATION_ID,
    SOURCE_HOSTNAME,
    SOURCE_ID,
    STARTED_AT,
    STATUS,
    UNRESOLVED_FILE_IDS,
)
from slcli.migration.testmonitor.client import TestMonitorSource
from slcli.migration.testmonitor.models import (
    BatchResult,
    DiscoveredProduct,
    DiscoveredResult,
    FailedItem,
    MigratedItem,
    ProductConflict,
)
from slcli.migration.testmonitor.records import Product, Result, Step, TestMonitorRecord
from slcli.migration.testmonitor.writer import ApiError, DestinationWriter, WriteResponse
from slcli.migration.workspaces import MappedWorkspace, WorkspaceMapping

_logger = logging.getLogger(__name__)

# Create requests are bounded by bytes first, to stay under common 1 MB proxy body
# limits; the item count only bounds requests of many small records.
CREATE_MAX_BYTES = 768 * 1024
CREATE_MAX_ITEMS = 500
ROOT_STEP_ID = "root"
FILTER_CHUNK_SIZE = 100
_SERVER_ID = re.compile(r"^[A-Za-z0-9-]+$")


DUPLICATE_PART_NUMBER = "TestMonitor.DuplicatePartNumber"


class SourceRecordNotFound(LookupError):
    """A discovered source record no longer exists."""


class NotCreated(RuntimeError):
    """The destination did not create or update an item it was sent."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class MigrationContext:
    """Identity and workspace routing shared by every batch of one migration."""

    migration_id: str
    source_hostname: str
    mapping: WorkspaceMapping

    def annotate(self, record: TestMonitorRecord, **extra: str) -> Dict[str, str]:
        """Return a record's properties with its source identity added."""
        return {
            **record.properties,
            SOURCE_ID: record.key,
            SOURCE_HOSTNAME: self.source_hostname,
            MIGRATION_ID: self.migration_id,
            STARTED_AT: _now(),
            **extra,
        }


_T = TypeVar("_T")
_R = TypeVar("_R", bound=TestMonitorRecord)
_RequestBody = Dict[str, object]


def _chunks(items: Sequence[_T], size: int) -> Iterator[Sequence[_T]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def literal_id_filter(ids: Sequence[str]) -> str:
    """Return a filter matching server-generated IDs without substitutions.

    SystemLink Server ``query-products`` does not accept substitutions, so IDs
    are validated and inlined for every collection.

    Raises:
        ValueError: If an ID is not a server-generated identifier.
    """
    for item in ids:
        if not _SERVER_ID.match(item):
            raise ValueError(f"Unexpected resource ID format: {item!r}")
    return " || ".join(f'id == "{item}"' for item in ids)


def _fetch_by_id(
    source: TestMonitorSource, collection: str, model: Type[_R], ids: Sequence[str]
) -> Dict[str, _R]:
    records = (
        model.model_validate(record)
        for chunk in _chunks(ids, FILTER_CHUNK_SIZE)
        for record in source.query_records(collection, literal_id_filter(chunk), [])
    )
    return {record.key: record for record in records}


def _missing(ids: Iterable[str], records: Dict[str, _R]) -> List[FailedItem]:
    """Report discovered items whose source record no longer exists."""
    return [
        _failed(source_id, "fetch", SourceRecordNotFound(source_id))
        for source_id in ids
        if source_id not in records
    ]


def _failed(
    source_id: str, stage: str, exc: Exception, destination_id: Optional[str] = None
) -> FailedItem:
    return FailedItem(
        source_id=source_id,
        stage=stage,
        error_type=type(exc).__name__,
        detail=str(exc) or None,
        destination_id=destination_id,
    )


def _created_ids(model: Type[TestMonitorRecord], response: WriteResponse) -> Dict[str, str]:
    """Map each created record's source ID annotation to its destination ID."""
    created = (model.model_validate(record) for record in response.created)
    return {record.properties[SOURCE_ID]: record.key for record in created}


def _not_created(
    source_ids: Iterable[str], created: Dict[str, str], error: Optional[ApiError]
) -> List[FailedItem]:
    exc = NotCreated(", ".join(error.names() if error else []))
    return [
        _failed(source_id, "create", exc) for source_id in source_ids if source_id not in created
    ]


def _duplicate_part_numbers(error: Optional[ApiError]) -> Set[str]:
    inner = error.inner_errors if error else []
    return {str(arg) for e in inner if e.name == DUPLICATE_PART_NUMBER for arg in e.args}


def migrate_products(
    source: TestMonitorSource,
    destination: DestinationWriter,
    context: MigrationContext,
    batch: int,
    products: Sequence[DiscoveredProduct],
) -> BatchResult:
    """Migrate a batch of products into their mapped destination workspaces.

    A product whose part number already exists on the destination is not changed
    and is reported as a conflict.

    Raises:
        requests.RequestException: If a batch-wide read or create fails.
        KeyError: If a product's workspace is not mapped.
    """
    records = _fetch_by_id(source, "products", Product, [p.id for p in products])
    workspaces = {p.id: context.mapping.workspace(p.workspace) for p in products}
    product_id_to_creation_request_map = {
        record.id: _build_creation_request(record, workspaces, context)
        for record in records.values()
    }
    creation_requests = list(product_id_to_creation_request_map.values())

    response = destination.create_products(creation_requests)
    created = _created_ids(Product, response)
    duplicates = _duplicate_part_numbers(response.error)
    conflicts = [
        ProductConflict(
            source_id=product.id,
            part_number=product.part_number,
            expected_workspace=workspaces[product.id].destination_name,
        )
        for product in records.values()
        if product.id not in created and product.part_number in duplicates
    ]
    conflicted = {conflict.source_id for conflict in conflicts}
    return BatchResult(
        resource="products",
        batch=batch,
        migrated=tuple(MigratedItem(source_id=s, destination_id=d) for s, d in created.items()),
        failed=(
            *_missing(workspaces, records),
            *_not_created(
                set(product_id_to_creation_request_map) - conflicted, created, response.error
            ),
        ),
        conflicts=tuple(conflicts),
    )


def migrate_results(
    source: TestMonitorSource,
    destination: DestinationWriter,
    context: MigrationContext,
    batch: int,
    results: Sequence[DiscoveredResult],
    file_id_map: Mapping[str, str],
) -> BatchResult:
    """Migrate a batch of results, each with all of its steps.

    Results are created ``INCOMPLETE`` and remain so until file transfer is
    complete. A result whose steps fail is reported as failed with its
    destination ID.

    Raises:
        requests.RequestException: If a batch-wide read or create fails.
    """
    records = _fetch_by_id(source, "results", Result, [r.id for r in results])
    workspaces = {r.id: context.mapping.workspace(r.workspace) for r in results}
    unresolved_by_result: Dict[str, tuple[str, ...]] = {}
    creation_requests: Dict[str, Dict[str, object]] = {}
    for result in records.values():
        file_ids = _classify_file_ids(result, file_id_map)
        unresolved_by_result[result.id] = file_ids.unresolved_ids
        extra_annotations = _build_result_annotations(result, file_ids.unresolved_ids)
        extra_overrides = (
            {"fileIds": list(file_ids.destination_ids)} if file_ids.destination_ids else {}
        )
        creation_requests[result.id] = _build_creation_request(
            result, workspaces, context, extra_annotations, extra_overrides
        )

    created_results, not_created = _create_results(
        destination, creation_requests, unresolved_by_result
    )
    steps_result = _migrate_result_steps(source, destination, context, created_results)
    failed = (
        *_missing(workspaces, records),
        *not_created,
        *steps_result.failed,
    )

    return BatchResult(
        resource="results",
        batch=batch,
        migrated=steps_result.migrated,
        failed=failed,
    )


def _build_creation_request(
    record: Product | Result,
    workspaces: Mapping[str, MappedWorkspace],
    context: MigrationContext,
    extra_annotations: Optional[Mapping[str, str]] = None,
    extra_overrides: Optional[Mapping[str, object]] = None,
) -> Dict[str, object]:
    return record.create_request(
        {
            "workspace": workspaces[record.id].destination_id,
            "properties": context.annotate(record, **(extra_annotations or {})),
            **(extra_overrides or {}),
        }
    )


def _build_result_annotations(
    result: Result, unresolved_file_ids: tuple[str, ...]
) -> Dict[str, str]:
    extra_annotations = {STATUS: INCOMPLETE}
    if unresolved_file_ids:
        extra_annotations[UNRESOLVED_FILE_IDS] = ",".join(unresolved_file_ids)
        _logger.warning(
            "Result %s has unresolved source file IDs: %s", result.id, ",".join(unresolved_file_ids)
        )
    elif UNRESOLVED_FILE_IDS in result.properties:
        extra_annotations[UNRESOLVED_FILE_IDS] = ""
    return extra_annotations


class FilteredFileIds(NamedTuple):
    """Source file IDs split into migrated destination IDs and unresolved source IDs."""

    destination_ids: tuple[str, ...]
    unresolved_ids: tuple[str, ...]


def _classify_file_ids(result: Result, file_id_map: Mapping[str, str]) -> FilteredFileIds:
    file_ids = list(dict.fromkeys(_get_file_ids(result)))
    return FilteredFileIds(
        destination_ids=tuple(file_id_map[fid] for fid in file_ids if fid in file_id_map),
        unresolved_ids=tuple(fid for fid in file_ids if fid not in file_id_map),
    )


def _get_file_ids(result: Result) -> list[str]:
    file_ids = result.model_extra.get("fileIds", []) if result.model_extra else []
    if not isinstance(file_ids, list) or not all(isinstance(fid, str) for fid in file_ids):
        raise ValueError(f"Invalid fileIds on source result {result.id!r}")
    return file_ids


class ResultStepsOutput(NamedTuple):
    """Items whose steps migrated and failed while migrating steps."""

    migrated: tuple[MigratedItem, ...]
    failed: tuple[FailedItem, ...]


class CreatedResult(NamedTuple):
    """A result created on the destination, still waiting for its steps."""

    source_id: str
    destination_id: str
    unresolved_file_ids: tuple[str, ...]


class StepCreateRequest(NamedTuple):
    """A step create request and the step's depth in its result's step tree."""

    depth: int
    body: _RequestBody


class ResultSteps(NamedTuple):
    """A created result and the create requests for all of its steps."""

    result: CreatedResult
    step_requests: List[StepCreateRequest]


def _migrate_result_steps(
    source: TestMonitorSource,
    destination: DestinationWriter,
    context: MigrationContext,
    created_results: Sequence[CreatedResult],
) -> ResultStepsOutput:
    """Create the steps of every created result in shared, size-bounded batches.

    The destination rate-limits requests rather than steps, so steps from many
    results are combined. A rejected step fails only the result it belongs to.
    """
    result_steps, query_failures = _query_steps(source, context, created_results)
    step_batches = _batch_steps(result_steps)
    create_errors = _create_steps(destination, step_batches, created_results)
    return _merge_step_outcomes(result_steps, query_failures, create_errors)


def _query_steps(
    source: TestMonitorSource, context: MigrationContext, created_results: Sequence[CreatedResult]
) -> Tuple[List[ResultSteps], List[FailedItem]]:
    """Query each result's source steps and build their create requests.

    A query failure fails only the result whose steps could not be read.
    """
    result_steps: List[ResultSteps] = []
    failures: List[FailedItem] = []
    for result in created_results:
        try:
            steps = [
                Step.model_validate(record)
                for record in source.query_records("steps", "resultId == @0", [result.source_id])
            ]
            step_requests = _step_requests(context, result.destination_id, steps)
        except Exception as exc:
            failures.append(_step_failure(result, exc))
            continue
        result_steps.append(ResultSteps(result, step_requests))
    return result_steps, failures


def _batch_steps(result_steps: Sequence[ResultSteps]) -> List[List[_RequestBody]]:
    """Split the steps of all results into size-bounded batches, parents before children."""
    step_requests = [request for item in result_steps for request in item.step_requests]
    parents_first = sorted(step_requests, key=lambda request: request.depth)
    return _size_bounded_chunks([request.body for request in parents_first], lambda body: body)


def _create_steps(
    destination: DestinationWriter,
    step_batches: Sequence[List[_RequestBody]],
    created_results: Sequence[CreatedResult],
) -> Dict[str, Exception]:
    """Create each batch of steps, skipping steps of results that already failed.

    Returns:
        The create error for each source result ID with a rejected step.
    """
    source_ids = {result.destination_id: result.source_id for result in created_results}
    errors: Dict[str, Exception] = {}
    for step_batch in step_batches:
        remaining_steps = [
            body for body in step_batch if source_ids[str(body["resultId"])] not in errors
        ]
        if remaining_steps:
            response = destination.create_steps(remaining_steps)
            errors.update(_fail_results_with_rejected_steps(response, remaining_steps, source_ids))
    return errors


def _fail_results_with_rejected_steps(
    response: WriteResponse, step_batch: Sequence[_RequestBody], source_ids: Mapping[str, str]
) -> Dict[str, Exception]:
    """Fail each source result that owns a step the destination rejected.

    When the response does not identify rejected steps, every result in the batch fails.
    """
    if not (response.failed or response.error):
        return {}
    error = NotCreated(
        "Steps not created; " + ", ".join(response.error.names() if response.error else [])
    )
    batch_results = {source_ids[str(body["resultId"])] for body in step_batch}
    rejected = {source_ids.get(str(step.get("resultId")), "") for step in response.failed}
    return {source_id: error for source_id in (rejected & batch_results or batch_results)}


def _merge_step_outcomes(
    result_steps: Sequence[ResultSteps],
    query_failures: Sequence[FailedItem],
    create_errors: Mapping[str, Exception],
) -> ResultStepsOutput:
    migrated: List[MigratedItem] = []
    failed = list(query_failures)
    for item in result_steps:
        error = create_errors.get(item.result.source_id)
        if error:
            failed.append(_step_failure(item.result, error))
        else:
            migrated.append(
                MigratedItem(
                    source_id=item.result.source_id,
                    destination_id=item.result.destination_id,
                    steps=len(item.step_requests),
                    unresolved_file_ids=item.result.unresolved_file_ids,
                )
            )
    return ResultStepsOutput(migrated=tuple(migrated), failed=tuple(failed))


def _step_failure(result: CreatedResult, error: Exception) -> FailedItem:
    return _failed(result.source_id, "steps", error, result.destination_id).model_copy(
        update={"unresolved_file_ids": result.unresolved_file_ids}
    )


def _create_results(
    destination: DestinationWriter,
    creation_requests: Mapping[str, _RequestBody],
    unresolved_by_result: Mapping[str, tuple[str, ...]],
) -> Tuple[List[CreatedResult], List[FailedItem]]:
    """Create results in size-bounded batches.

    Returns:
        The created results, and the results that were not created.
    """
    created: List[CreatedResult] = []
    not_created: List[FailedItem] = []
    for source_ids in _size_bounded_chunks(list(creation_requests), creation_requests.__getitem__):
        response = destination.create_results([creation_requests[s] for s in source_ids])
        destination_ids = _created_ids(Result, response)
        created.extend(
            CreatedResult(source_id, destination_id, unresolved_by_result[source_id])
            for source_id, destination_id in destination_ids.items()
        )
        not_created.extend(_not_created(source_ids, destination_ids, response.error))
    return created, not_created


def _size_bounded_chunks(
    items: Sequence[_T], get_request_body: Callable[[_T], _RequestBody]
) -> List[List[_T]]:
    """Split items into chunks whose create requests fit the byte limit, then the item limit."""
    chunks: List[List[_T]] = [[]]
    chunk_bytes = 0
    for item in items:
        item_bytes = len(json.dumps(get_request_body(item)).encode("utf-8")) + 2
        chunk_full = (
            len(chunks[-1]) >= CREATE_MAX_ITEMS or chunk_bytes + item_bytes > CREATE_MAX_BYTES
        )
        if chunks[-1] and chunk_full:
            chunks.append([])
            chunk_bytes = 0
        chunks[-1].append(item)
        chunk_bytes += item_bytes
    return [chunk for chunk in chunks if chunk]


def _step_requests(
    context: MigrationContext,
    destination_result_id: str,
    steps: Sequence[Step],
) -> List[StepCreateRequest]:
    """Build create requests for a result's steps with derived step IDs.

    Step IDs are derived from the migration, destination result, and source step,
    so they are reproducible and a retried batch reuses the IDs it sent before.
    The destination accepts client-supplied step IDs and orders parents within a
    request, but a parent must exist before a later request references it. Each
    request is paired with its path depth so sorting keeps a parent in the same or an
    earlier chunk than its children. Top-level steps keep the ``root`` pseudo-parent.

    Raises:
        KeyError: If a step's parent is not ``root`` or another step of the result.
    """
    namespace = uuid.UUID(context.migration_id)
    step_ids = {
        ROOT_STEP_ID: ROOT_STEP_ID,
        **{
            step.step_id: str(uuid.uuid5(namespace, f"{destination_result_id}/{step.step_id}"))
            for step in steps
        },
    }
    return [
        StepCreateRequest(
            depth=len(step.path_ids),
            body=step.create_request(
                {
                    "stepId": step_ids[step.step_id],
                    "parentId": step_ids[step.parent_id],
                    "resultId": destination_result_id,
                    "properties": context.annotate(step),
                }
            ),
        )
        for step in steps
    ]


def log_batch(result: BatchResult) -> None:
    """Log a batch outcome with the IDs needed to follow up."""
    level = logging.WARNING if result.failed or result.conflicts else logging.INFO
    _logger.log(
        level,
        "Batch completed: task=%s[%d] already_migrated=%d deleted=%d migrated=%d "
        "conflicts=%d failed=%d",
        result.resource,
        result.batch,
        len(result.already_migrated),
        len(result.deleted),
        len(result.migrated),
        len(result.conflicts),
        len(result.failed),
    )
    for item in result.failed:
        _logger.warning(
            "Failed %s %s: stage=%s error=%s detail=%s destination_id=%s",
            result.resource,
            item.source_id,
            item.stage,
            item.error_type,
            item.detail,
            item.destination_id,
        )
    for conflict in result.conflicts:
        _logger.warning(
            "Product conflict %s: part_number=%s expected_workspace=%s",
            conflict.source_id,
            conflict.part_number,
            conflict.expected_workspace,
        )
