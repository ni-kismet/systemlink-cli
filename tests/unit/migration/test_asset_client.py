"""Contract tests for the Asset Service migration client."""

from typing import Any, Dict, List

import pytest
from pydantic import ValidationError
from requests.adapters import HTTPAdapter

from slcli.migration.assets.client import PAGE_SIZE, AssetClient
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
