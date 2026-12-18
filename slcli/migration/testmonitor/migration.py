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

    destination_ids, not_created = _create_results(destination, creation_requests)
    created_results = [
        CreatedResult(source_id, destination_id, unresolved_by_result[source_id])
        for source_id, destination_id in destination_ids.items()
    ]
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


class ResultWithStepRequests(NamedTuple):
    """A created result and the create requests for all of its steps."""

    result: CreatedResult
    step_requests: List[StepCreateRequest]


class StepQueryFailure(NamedTuple):
    """A created result whose steps could not be read from the source."""

    result: CreatedResult
    error: Exception


def _migrate_result_steps(
    source: TestMonitorSource,
    destination: DestinationWriter,
    context: MigrationContext,
    created_results: Sequence[CreatedResult],
) -> ResultStepsOutput:
    """Create the steps of every created result in shared, size-bounded requests.

    The destination rate-limits requests rather than steps, so steps from many
    results are combined. A rejected step fails only the result it belongs to.
    """
    results_with_step_requests, step_query_failures = _query_step_requests(
        source, context, created_results
    )
    step_create_errors = _create_steps(destination, results_with_step_requests)
    return ResultStepsOutput(
        migrated=tuple(
            _migrated_result(result_with_step_requests)
            for result_with_step_requests in results_with_step_requests
            if result_with_step_requests.result.source_id not in step_create_errors
        ),
        failed=(
            *(_step_failure(failure.result, failure.error) for failure in step_query_failures),
            *(
                _step_failure(result_with_step_requests.result, error)
                for result_with_step_requests in results_with_step_requests
                if (error := step_create_errors.get(result_with_step_requests.result.source_id))
            ),
        ),
    )


def _query_step_requests(
    source: TestMonitorSource, context: MigrationContext, created_results: Sequence[CreatedResult]
) -> Tuple[List[ResultWithStepRequests], List[StepQueryFailure]]:
    """Read each result's steps and build their create requests.

    A failure fails only the result whose steps could not be read.
    """
    results_with_step_requests: List[ResultWithStepRequests] = []
    step_query_failures: List[StepQueryFailure] = []
    for result in created_results:
        try:
            steps = [
                Step.model_validate(record)
                for record in source.query_records("steps", "resultId == @0", [result.source_id])
            ]
            step_requests = _step_requests(context, result.destination_id, steps)
        except Exception as exc:
            step_query_failures.append(StepQueryFailure(result, exc))
            continue
        results_with_step_requests.append(ResultWithStepRequests(result, step_requests))
    return results_with_step_requests, step_query_failures


def _create_steps(
    destination: DestinationWriter, results_with_step_requests: Sequence[ResultWithStepRequests]
) -> Dict[str, Exception]:
    """Create all step requests in size-bounded chunks, parents before children.

    Returns:
        The create error for each source result ID with a rejected step.
    """
    step_request_bodies = _parents_first(results_with_step_requests)
    source_result_ids = {
        item.result.destination_id: item.result.source_id for item in results_with_step_requests
    }
    return {
        source_result_id: error
        for chunk in _size_bounded_chunks(step_request_bodies, lambda body: body)
        for source_result_id, error in _rejected_results(
            destination.create_steps(chunk), chunk, source_result_ids
        ).items()
    }


def _parents_first(
    results_with_step_requests: Sequence[ResultWithStepRequests],
) -> List[_RequestBody]:
    """Combine the step requests of all results, ordered so parents precede their children."""
    step_requests = [
        step_request for item in results_with_step_requests for step_request in item.step_requests
    ]
    return [step_request.body for step_request in sorted(step_requests, key=lambda r: r.depth)]


def _rejected_results(
    response: WriteResponse,
    chunk: Sequence[_RequestBody],
    source_result_ids: Mapping[str, str],
) -> Dict[str, Exception]:
    """Return the source result IDs whose steps the destination rejected.

    When the response does not identify rejected steps, every result in the chunk fails.
    """
    if not (response.failed or response.error):
        return {}
    error = NotCreated(
        "Steps not created; " + ", ".join(response.error.names() if response.error else [])
    )
    results_in_chunk = {source_result_ids[str(body["resultId"])] for body in chunk}
    rejected_results = {
        source_result_ids.get(str(step.get("resultId")), "") for step in response.failed
    }
    return {
        source_result_id: error
        for source_result_id in (rejected_results & results_in_chunk or results_in_chunk)
    }


def _migrated_result(result_with_step_requests: ResultWithStepRequests) -> MigratedItem:
    result = result_with_step_requests.result
    return MigratedItem(
        source_id=result.source_id,
        destination_id=result.destination_id,
        steps=len(result_with_step_requests.step_requests),
        unresolved_file_ids=result.unresolved_file_ids,
    )


def _step_failure(result: CreatedResult, error: Exception) -> FailedItem:
    return _failed(result.source_id, "steps", error, result.destination_id).model_copy(
        update={"unresolved_file_ids": result.unresolved_file_ids}
    )


def _create_results(
    destination: DestinationWriter, result_request_bodies: Mapping[str, _RequestBody]
) -> Tuple[Dict[str, str], List[FailedItem]]:
    """Create results in size-bounded chunks.

    Returns:
        Destination IDs by source ID, and the results that were not created.
    """
    source_id_chunks = _size_bounded_chunks(
        list(result_request_bodies), result_request_bodies.__getitem__
    )
    chunk_responses = [
        (
            source_ids,
            destination.create_results([result_request_bodies[s] for s in source_ids]),
        )
        for source_ids in source_id_chunks
    ]
    destination_ids = {
        source_id: destination_id
        for _, response in chunk_responses
        for source_id, destination_id in _created_ids(Result, response).items()
    }
    not_created = [
        failure
        for source_ids, response in chunk_responses
        for failure in _not_created(source_ids, destination_ids, response.error)
    ]
    return destination_ids, not_created


def _size_bounded_chunks(
    items: Sequence[_T], request_body: Callable[[_T], _RequestBody]
) -> List[List[_T]]:
    """Split items into chunks whose create requests fit the byte limit, then the item limit."""
    chunks: List[List[_T]] = [[]]
    chunk_bytes = 0
    for item in items:
        item_bytes = len(json.dumps(request_body(item), separators=(",", ":"))) + 1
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
