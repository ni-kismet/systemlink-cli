"""Profile-bound Test Monitor queries for migration discovery."""

import logging
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Protocol, Sequence, Tuple, Type, TypeVar

import requests
from pydantic import AwareDatetime

from slcli.migration.annotations import MIGRATION_ID, SOURCE_HOSTNAME, SOURCE_ID
from slcli.migration.api import REQUEST_TIMEOUT_SECONDS, ApiModel
from slcli.migration.connection import MigrationConnection

_logger = logging.getLogger(__name__)

PAGE_SIZE = 1000
TEST_MONITOR_BASE_PATH = "nitestmonitor/v2"
# POST query-products and query-results are read-only, so their retries are safe.
TEST_MONITOR_QUERY_PATHS = (f"{TEST_MONITOR_BASE_PATH}/query-",)
_MIGRATED_FROM = f'workspace == @0 && properties["{SOURCE_HOSTNAME}"] == @1'


@dataclass(frozen=True)
class MigratedResultQuery:
    """Bounds of one result batch: a single workspace and its execution-date range."""

    source_hostname: str
    workspace_id: str
    source_ids: Tuple[str, ...]
    started_at: Tuple[datetime, datetime]


class Product(ApiModel):
    """A Test Monitor product. SLS products have no workspace of their own."""

    id: str
    part_number: str
    workspace: Optional[str] = None
    properties: Dict[str, Optional[str]] = {}


class ResultStatus(ApiModel):
    """The status of a Test Monitor result."""

    status_type: str


class Result(ApiModel):
    """A Test Monitor result, associated with a product by part number."""

    id: str
    program_name: Optional[str] = None
    part_number: Optional[str] = None
    workspace: Optional[str] = None
    status: ResultStatus
    updated_at: AwareDatetime
    started_at: AwareDatetime
    file_ids: List[str] = []
    properties: Dict[str, Optional[str]] = {}


class _Page(ApiModel):
    continuation_token: Optional[str] = None

    def __len__(self) -> int:
        return 0


class _ProductPage(_Page):
    products: List[Product] = []

    def __len__(self) -> int:
        return len(self.products)


class _ResultPage(_Page):
    results: List[Dict[str, Any]] = []

    def __len__(self) -> int:
        return len(self.results)


class _RecordPage(_Page):
    """Unmodeled records; a response populates only its own collection."""

    products: List[Dict[str, Any]] = []
    results: List[Dict[str, Any]] = []
    steps: List[Dict[str, Any]] = []

    def __len__(self) -> int:
        return len(self.products) + len(self.results) + len(self.steps)


_PageT = TypeVar("_PageT", bound=_Page)


class TestMonitorSource(Protocol):
    """Source Test Monitor queries used by discovery and migration."""

    def query_products(
        self,
        filter_expr: Optional[str] = None,
        substitutions: Optional[Sequence[str]] = None,
    ) -> Iterable[Product]:
        """Return Test Monitor products matching an optional filter."""
        ...

    def query_results(
        self,
        filter_expr: Optional[str] = None,
        substitutions: Optional[Sequence[str]] = None,
    ) -> Iterable[Result]:
        """Return Test Monitor results matching a parameterized filter."""
        ...

    def query_records(
        self, collection: str, filter_expr: str, substitutions: Sequence[object]
    ) -> Iterable[Dict[str, Any]]:
        """Return complete records of a collection matching a filter."""
        ...


class TestMonitorClient:
    """Query Test Monitor using one profile-bound migration connection."""

    __test__ = False

    def __init__(
        self,
        connection: MigrationConnection,
        session: Optional[requests.Session] = None,
    ) -> None:
        """Initialize a Test Monitor query client."""
        self._base_url = f"{connection.base_url}/{TEST_MONITOR_BASE_PATH}"
        self._session = session or connection.create_session(TEST_MONITOR_QUERY_PATHS)

    def query_products(
        self,
        filter_expr: Optional[str] = None,
        substitutions: Optional[Sequence[str]] = None,
    ) -> Iterator[Product]:
        """Yield every product matching an optional filter."""
        query: Dict[str, object] = {}
        if filter_expr:
            query["filter"] = filter_expr
            query["substitutions"] = list(substitutions or [])
        for page in self._query_pages("products", _ProductPage, query):
            yield from page.products

    def query_results(
        self,
        filter_expr: Optional[str] = None,
        substitutions: Optional[Sequence[str]] = None,
    ) -> Iterator[Result]:
        """Yield every result matching a parameterized filter."""
        query: Dict[str, object] = {}
        if filter_expr:
            query["filter"] = filter_expr
            query["substitutions"] = list(substitutions or [])
        for page in self._query_pages("results", _ResultPage, query):
            for record in page.results:
                # Test Monitor always stores startedAt; skip a result that lacks one
                # rather than failing its whole workspace.
                if record.get("startedAt") is None:
                    _logger.warning("Skipped: result=%s reason=no startedAt", record.get("id"))
                    continue
                yield Result.model_validate(record)

    def query_migrated_products(
        self, migration_id: str, source_ids: Sequence[str]
    ) -> Iterator[Product]:
        """Yield products this migration created from the given source products.

        The migration ID implies the source server, so the hostname is not filtered.
        """
        if not source_ids:
            return
        filters = [f'properties["{MIGRATION_ID}"] == @0', _any_source_id(1, len(source_ids))]
        yield from self.query_products(" && ".join(filters), [migration_id, *source_ids])

    def query_migrated_results(self, query: MigratedResultQuery) -> Iterator[Result]:
        """Yield results any migration created from one batch of source results."""
        filters = [_MIGRATED_FROM, "startedAt >= @2 && startedAt <= @3"]
        substitutions = [
            query.workspace_id,
            query.source_hostname,
            *_whole_seconds(*query.started_at),
        ]
        filters.append(_any_source_id(len(substitutions), len(query.source_ids)))
        substitutions += query.source_ids
        yield from self.query_results(" && ".join(filters), substitutions)

    def query_products_migrated_from(
        self, source_hostname: str, workspace_id: str
    ) -> Iterator[Product]:
        """Yield the products in one workspace that were migrated from a source server."""
        return self.query_products(_MIGRATED_FROM, [workspace_id, source_hostname])

    def query_results_migrated_from(
        self, source_hostname: str, workspace_id: str
    ) -> Iterator[Result]:
        """Yield the results in one workspace that were migrated from a source server."""
        return self.query_results(_MIGRATED_FROM, [workspace_id, source_hostname])

    def query_products_in_workspace(self, workspace_id: str) -> Iterator[Product]:
        """Yield every product in one workspace."""
        return self.query_products("workspace == @0", [workspace_id])

    def query_results_in_workspace(self, workspace_id: str) -> Iterator[Result]:
        """Yield every result in one workspace."""
        return self.query_results("workspace == @0", [workspace_id])

    def count_steps(self, result_ids: Sequence[str]) -> int:
        """Return how many steps the given results have in total."""
        payload = {**_any_result_id(result_ids), "take": 0, "returnCount": True}
        response = self._session.post(
            f"{self._base_url}/query-steps", json=payload, timeout=REQUEST_TIMEOUT_SECONDS
        )
        response.raise_for_status()
        return int(response.json()["totalCount"])

    def count_steps_by_result(self, result_ids: Sequence[str]) -> Counter[str]:
        """Return how many steps each of the given results has."""
        query = {**_any_result_id(result_ids), "projection": ["RESULT_ID"]}
        return Counter(
            step["resultId"]
            for page in self._query_pages("steps", _RecordPage, query)
            for step in page.steps
        )

    def query_records(
        self,
        collection: str,
        filter_expr: str,
        substitutions: Sequence[object],
    ) -> Iterator[Dict[str, Any]]:
        """Yield complete records of a collection matching a parameterized filter.

        Records are returned as received so fields that migration does not model
        are preserved.

        Args:
            collection: ``products``, ``results``, or ``steps``.
            filter_expr: Dynamic LINQ filter.
            substitutions: Values for ``@0``, ``@1``, and so on in ``filter_expr``.
        """
        query: Dict[str, object] = {"filter": filter_expr, "substitutions": list(substitutions)}
        for page in self._query_pages(collection, _RecordPage, query):
            yield from (*page.products, *page.results, *page.steps)

    def _query_pages(
        self, collection: str, page_type: Type[_PageT], query: Dict[str, object]
    ) -> Iterator[_PageT]:
        """Yield every record of a continuation-token query on ``query-<collection>``."""
        payload: Dict[str, object] = {**query, "take": PAGE_SIZE, "descending": False}
        while True:
            response = self._session.post(
                f"{self._base_url}/query-{collection}",
                json=payload,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            page = page_type.model_validate(response.json())
            yield page

            token = page.continuation_token
            # Servers return a token even after a short final page; another request would be empty.
            if not token or len(page) < PAGE_SIZE:
                return
            payload = {**payload, "continuationToken": token}


def _any_source_id(first_substitution: int, count: int) -> str:
    """Match any of ``count`` source IDs substituted from index ``first_substitution``."""
    matches = (
        f'properties["{SOURCE_ID}"] == @{first_substitution + index}' for index in range(count)
    )
    return f"({' || '.join(matches)})"


def _any_result_id(result_ids: Sequence[str]) -> Dict[str, object]:
    """Return a step query filter matching any of the given result IDs."""
    matches = (f"resultId == @{index}" for index in range(len(result_ids)))
    return {"filter": " || ".join(matches), "substitutions": list(result_ids)}


def _whole_seconds(earliest: datetime, latest: datetime) -> List[str]:
    """Widen a range to whole UTC seconds; servers may store dates at different precisions."""
    lower = earliest.astimezone(timezone.utc).replace(microsecond=0)
    upper = latest.astimezone(timezone.utc).replace(microsecond=0) + timedelta(seconds=1)
    return [lower.isoformat(), upper.isoformat()]
