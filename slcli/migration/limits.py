"""Prefect concurrency and rate limits that bound migration requests."""

from typing import Any

import requests
from prefect.client.orchestration import get_client
from prefect.concurrency.sync import rate_limit
from requests.adapters import HTTPAdapter

FEED_REQUEST_RATE_LIMIT = "migration-destination-feeds"
FEED_REQUEST_RATE = 10
"""Destination feed requests per second: half the feed service's global budget."""
FEED_UPLOAD_CONCURRENCY_LIMIT = "migration-feed-uploads"
FEED_UPLOAD_CONCURRENCY = 4
"""Package uploads, each with its source download, that may run at once."""
FEED_SERVICE_PATH = "nifeed/"


class LimitedAdapter(HTTPAdapter):
    """An HTTP adapter that takes a Prefect rate-limit slot before every request.

    Mounting it on a URL prefix limits every request to that prefix, so callers
    cannot omit the limit. Retries within one ``send`` are slowed by their backoff,
    not by the limit.
    """

    def __init__(self, limit_name: str, **kwargs: Any) -> None:
        """Initialize the adapter.

        Args:
            limit_name: Name of the Prefect global concurrency limit used as a rate limit.
            **kwargs: Passed to :class:`HTTPAdapter`, for example ``max_retries``.
        """
        self.limit_name = limit_name
        super().__init__(**kwargs)

    def send(  # type: ignore[override]
        self, request: requests.PreparedRequest, *args: Any, **kwargs: Any
    ) -> requests.Response:
        """Wait for a rate-limit slot, then send the request."""
        rate_limit(self.limit_name, strict=True)
        return super().send(request, *args, **kwargs)


def ensure_migration_limits() -> None:
    """Create or update the migration's global limits on the current Prefect server.

    Call with the run's Prefect API URL configured, before running a flow.
    """
    with get_client(sync_client=True) as client:
        client.upsert_global_concurrency_limit_by_name(
            FEED_REQUEST_RATE_LIMIT,
            FEED_REQUEST_RATE,
            slot_decay_per_second=float(FEED_REQUEST_RATE),
        )
        client.upsert_global_concurrency_limit_by_name(
            FEED_UPLOAD_CONCURRENCY_LIMIT, FEED_UPLOAD_CONCURRENCY
        )
