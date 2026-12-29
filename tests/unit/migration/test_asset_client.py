"""Contract tests for the Asset Service migration client."""

from typing import Any, Dict, List

import pytest
from pydantic import ValidationError
from requests.adapters import HTTPAdapter

from slcli.migration.assets.client import (
    PAGE_SIZE,
    SERIAL_NUMBERS_PER_QUERY,
    AssetClient,
    DestinationAsset,
)
from slcli.migration.connection import MigrationConnection


class FakeResponse:
    """A successful response with a JSON body."""

    def __init__(self, body: Any) -> None:
        """Store the response body."""
        self._body = body

    def raise_for_status(self) -> None:
        """Succeed."""

    def json(self) -> Any:
        """Return the response body."""
        return self._body


class FakeSession:
    """Record Asset Service requests and return configured response pages."""

    def __init__(self, pages: List[Any]) -> None:
        """Store the pending response pages."""
        self._pages = pages
        self.calls: List[Dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> FakeResponse:
        """Record a request and return the next response page."""
        self.calls.append({"url": url, **kwargs})
        return FakeResponse(self._pages.pop(0))


CONNECTION = MigrationConnection("source", "https://source", {"x-ni-api-key": "secret"})


def test_query_assets_follows_offset_pages() -> None:
    """Asset discovery reads every offset page with the migration page size."""
    first_page = [{"id": f"asset-{index}"} for index in range(PAGE_SIZE)]
    session = FakeSession([{"assets": first_page}, {"assets": [{"id": "last"}]}])
    client = AssetClient(CONNECTION, session)  # type: ignore[arg-type]

    assets = list(client.query_assets())

    assert len(assets) == PAGE_SIZE + 1
    assert assets[-1].id == "last"
    assert [call["json"] for call in session.calls] == [
        {"skip": 0, "take": PAGE_SIZE, "descending": False},
        {"skip": PAGE_SIZE, "take": PAGE_SIZE, "descending": False},
    ]
    assert session.calls[0]["url"] == "https://source/niapm/v1/query-assets"


def test_query_assets_parses_camel_case_asset_fields() -> None:
    """Asset records are parsed from Asset Service camelCase field names."""
    asset = {
        "id": "asset-1",
        "modelName": "PXIe-6368",
        "busType": "PCI_PXI",
        "isNIAsset": True,
        "customCalibrationInterval": 24,
        "supportsExternalCalibration": True,
        "fileIds": ["file-1"],
        "location": {"minionId": "minion-1", "state": {"assetPresence": "PRESENT"}},
        "unusedField": "ignored",
    }
    client = AssetClient(CONNECTION, FakeSession([{"assets": [asset]}]))  # type: ignore[arg-type]

    [parsed] = list(client.query_assets())

    assert (parsed.model_name, parsed.supports_external_calibration) == ("PXIe-6368", True)
    assert (parsed.bus_type, parsed.is_ni_asset, parsed.custom_calibration_interval) == (
        "PCI_PXI",
        True,
        24,
    )
    assert parsed.file_ids == ["file-1"]
    assert parsed.location is not None
    assert parsed.location.minion_id == "minion-1"
    assert parsed.location.state is not None
    assert parsed.location.state.asset_presence == "PRESENT"


def test_query_assets_rejects_malformed_response() -> None:
    """Asset discovery rejects a response whose assets field is not a collection."""
    client = AssetClient(CONNECTION, FakeSession([{"assets": "not a list"}]))  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        list(client.query_assets())


def test_retries_query_assets_posts() -> None:
    """The default session retries the read-only query POST on transient failures."""
    adapter = AssetClient(CONNECTION)._session.get_adapter("https://source/niapm/v1/query-assets")

    assert isinstance(adapter, HTTPAdapter)
    assert "POST" in (adapter.max_retries.allowed_methods or ())


def test_serial_number_query_escapes_quotes_and_backslashes() -> None:
    """Serial numbers are written into the filter as escaped string literals."""
    session = FakeSession([{"assets": []}])
    client = AssetClient(CONNECTION, session)  # type: ignore[arg-type]

    list(client.query_by_serial_numbers(["c\\d", 'a"b']))

    assert session.calls[0]["json"]["filter"] == (
        'SerialNumber == "a\\"b" || SerialNumber == "c\\\\d"'
    )


def test_serial_number_query_matches_trimmed_serial_numbers() -> None:
    """Serial numbers are trimmed, as Asset Service stores them, and blank ones skipped."""
    session = FakeSession([{"assets": []}])
    client = AssetClient(CONNECTION, session)  # type: ignore[arg-type]

    list(client.query_by_serial_numbers([" sn-1 ", "sn-1", "  "]))

    assert [call["json"]["filter"] for call in session.calls] == ['SerialNumber == "sn-1"']


def test_serial_number_query_chunks_distinct_serial_numbers() -> None:
    """Each distinct serial number is queried once, in chunks."""
    serial_numbers = [f"sn-{index:03}" for index in range(SERIAL_NUMBERS_PER_QUERY + 1)]
    session = FakeSession([{"assets": []}, {"assets": []}])
    client = AssetClient(CONNECTION, session)  # type: ignore[arg-type]

    list(client.query_by_serial_numbers(serial_numbers + serial_numbers[:1]))

    filters = [call["json"]["filter"] for call in session.calls]
    assert [query.count("SerialNumber ==") for query in filters] == [SERIAL_NUMBERS_PER_QUERY, 1]
    assert filters[1] == f'SerialNumber == "{serial_numbers[-1]}"'


def test_serial_number_query_follows_offset_pages() -> None:
    """Each chunk reads every page and parses the fields reconciliation uses."""
    first_page = [{"id": f"asset-{index}"} for index in range(PAGE_SIZE)]
    last = {
        "id": "last",
        "serialNumber": "sn-1",
        "modelName": "PXIe-6368",
        "modelNumber": 0,
        "vendorName": "NI",
        "vendorNumber": 4243,
        "workspace": "workspace-1",
        "properties": {"Migration.SourceId": "source-1"},
    }
    session = FakeSession([{"assets": first_page}, {"assets": [last]}])
    client = AssetClient(CONNECTION, session)  # type: ignore[arg-type]

    assets = list(client.query_by_serial_numbers(["sn-1"]))

    assert [call["json"]["skip"] for call in session.calls] == [0, PAGE_SIZE]
    assert {call["json"]["filter"] for call in session.calls} == {'SerialNumber == "sn-1"'}
    assert assets[-1] == DestinationAsset(
        id="last",
        serial_number="sn-1",
        model_name="PXIe-6368",
        model_number=0,
        vendor_name="NI",
        vendor_number=4243,
        workspace="workspace-1",
        properties={"Migration.SourceId": "source-1"},
    )
