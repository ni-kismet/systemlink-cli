"""Profile-bound Test Monitor queries for migration discovery."""

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Protocol, Sequence, Type, TypeVar

import requests
from pydantic import AwareDatetime

from slcli.migration.api import REQUEST_TIMEOUT_SECONDS, ApiModel
from slcli.migration.connection import MigrationConnection

PAGE_SIZE = 1000
TEST_MONITOR_BASE_PATH = "nitestmonitor/v2"
# POST query-products and query-results are read-only, so their retries are safe.
TEST_MONITOR_QUERY_PATHS = (f"{TEST_MONITOR_BASE_PATH}/query-",)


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
    part_number: Optional[str] = None
    workspace: Optional[str] = None
    status: ResultStatus
    updated_at: AwareDatetime
    started_at: Optional[AwareDatetime] = None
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
    results: List[Result] = []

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
            yield from page.results

    def query_reconciliation_results(
        self,
        workspace_id: str,
        source_ids: Sequence[str],
        migration_id: str,
        source_hostname: str,
        started_at: Sequence[datetime],
    ) -> Iterator[Result]:
        """Yield owned batch results in a copied execution-time range, or with no date."""
        if not source_ids:
            return
        filters = [
            "workspace == @0",
            'properties["Migration.Id"] == @1',
            'properties["Migration.SourceHostname"] == @2',
        ]
        substitutions = [workspace_id, migration_id, source_hostname]
        if started_at:
            # Widen to seconds to tolerate fractional precision differences between servers.
            lower = min(started_at).astimezone(timezone.utc).replace(microsecond=0)
            upper = max(started_at).astimezone(timezone.utc).replace(microsecond=0) + timedelta(
                seconds=1
            )
            filters.append("startedAt >= @3 && startedAt <= @4")
            substitutions.extend([lower.isoformat(), upper.isoformat()])
        else:
            filters.append("startedAt == null")
        offset = len(substitutions)
        source_id_filter = " || ".join(
            f'properties["Migration.SourceId"] == @{index + offset}'
            for index in range(len(source_ids))
        )
        filters.append(f"({source_id_filter})")
        substitutions.extend(source_ids)
        yield from self.query_results(" && ".join(filters), substitutions)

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
