"""Contract tests for the destination Asset Service writer."""

from typing import Any, Dict, List, Tuple

import pytest
import requests

from slcli.migration.annotations import SOURCE_ID
from slcli.migration.assets.writer import (
    AssetCreate,
    AssetLocationRequest,
    AssetUpdate,
    AssetWriter,
    CreateResult,
    DeleteResult,
    ItemFailure,
    UpdateResult,
)
from slcli.migration.connection import MigrationConnection

CONNECTION = MigrationConnection("destination", "https://destination", {"x-ni-api-key": "secret"})


class FakeResponse:
    """A response with a JSON body and an optional HTTP failure."""

    def __init__(self, body: Any, status: int = 200) -> None:
        """Store the body and status."""
        self._body = body
        self._status = status
        self.content = b"{}" if body is not None else b""

    def raise_for_status(self) -> None:
        """Raise for an error status."""
        if self._status >= 400:
            raise requests.HTTPError(f"{self._status} error")

    def json(self) -> Any:
        """Return the body."""
        return self._body


class FakeSession:
    """Record writes and return the configured responses."""

    def __init__(self, *responses: FakeResponse) -> None:
        """Store the pending responses."""
        self._responses = list(responses)
        self.calls: List[Dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> FakeResponse:
        """Record a request and return the next response."""
        self.calls.append({"url": url, **kwargs})
        return self._responses.pop(0)


def _writer(*responses: FakeResponse) -> Tuple[AssetWriter, FakeSession]:
    session = FakeSession(*responses)
    return AssetWriter(CONNECTION, session), session  # type: ignore[arg-type]


def _asset(source_id: str, **fields: Any) -> AssetCreate:
    return AssetCreate(workspace="ws", properties={SOURCE_ID: source_id}, **fields)


def test_create_sends_only_set_fields_with_service_names() -> None:
    """A create request uses Asset Service field names and leaves unset fields out."""
    writer, session = _writer(
        FakeResponse({"assets": [{"id": "d1", "properties": {SOURCE_ID: "a1"}}]})
    )

    writer.create_assets(
        [
            _asset(
                "a1",
                model_name="PXIe-6368",
                isNIAsset=True,
                location=AssetLocationRequest(minion_id="minion-1", slot_number=0),
                file_ids=["f1"],
            )
        ]
    )

    assert session.calls == [
        {
            "url": "https://destination/niapm/v1/assets",
            "json": {
                "assets": [
                    {
                        "workspace": "ws",
                        "modelName": "PXIe-6368",
                        "isNIAsset": True,
                        "location": {"minionId": "minion-1", "slotNumber": 0},
                        "fileIds": ["f1"],
                        "properties": {SOURCE_ID: "a1"},
                    }
                ]
            },
            "timeout": 30,
        }
    ]


def test_create_reports_each_asset_by_source_id() -> None:
    """Created and failed assets are matched to the request by source ID, in any order."""
    writer, _ = _writer(
        FakeResponse(
            {
                "assets": [{"id": "d3", "properties": {SOURCE_ID: "a3"}}],
                "failed": [{"properties": {SOURCE_ID: "a2"}}, {"properties": {SOURCE_ID: "a1"}}],
                "error": {
                    "name": "Skyline.OneOrMoreErrorsOccurred",
                    "innerErrors": [
                        {"name": "Skyline.Invalid", "message": "bad model"},
                        {"name": "Skyline.AlreadyExists", "message": "already exists"},
                    ],
                },
            }
        )
    )

    result = writer.create_assets([_asset("a1"), _asset("a2"), _asset("a3")])

    assert result == CreateResult(
        created={"a3": "d3"},
        failed={
            "a2": ItemFailure("Skyline.Invalid", "bad model"),
            "a1": ItemFailure("Skyline.AlreadyExists", "already exists"),
        },
    )
    assert result.failed["a1"].already_exists
    assert not result.failed["a2"].already_exists


def test_create_fails_assets_the_response_does_not_mention() -> None:
    """An asset that is neither created nor reported failed is failed with the response error."""
    writer, _ = _writer(
        FakeResponse(
            {
                "assets": [{"id": "d1", "properties": {SOURCE_ID: "a1"}}],
                "error": {"name": "Skyline.InternalError", "message": "boom"},
            }
        )
    )

    result = writer.create_assets([_asset("a1"), _asset("a2")])

    assert result == CreateResult(
        created={"a1": "d1"}, failed={"a2": ItemFailure("Skyline.InternalError", "boom")}
    )


def test_create_shares_the_response_error_when_errors_do_not_pair_with_failures() -> None:
    """Without one inner error per failed asset, each failure reports the response error."""
    writer, _ = _writer(
        FakeResponse(
            {
                "failed": [{"properties": {SOURCE_ID: "a1"}}, {"properties": {SOURCE_ID: "a2"}}],
                "error": {"name": "Skyline.OneOrMoreErrorsOccurred"},
            }
        )
    )

    result = writer.create_assets([_asset("a1"), _asset("a2")])

    assert result.failed == {
        "a1": ItemFailure("Skyline.OneOrMoreErrorsOccurred"),
        "a2": ItemFailure("Skyline.OneOrMoreErrorsOccurred"),
    }


@pytest.mark.parametrize(
    "assets",
    [
        [AssetCreate(workspace="ws")],
        [_asset("a1"), _asset("a1")],
    ],
)
def test_create_requires_distinct_source_ids_before_sending(assets: List[AssetCreate]) -> None:
    """Without distinct source IDs, the response could not be matched to the request."""
    writer, session = _writer()

    with pytest.raises(ValueError, match="distinct"):
        writer.create_assets(assets)

    assert session.calls == []


def test_create_rejects_an_unrequested_asset_in_the_response() -> None:
    """A created asset that no request explains is an error, not a silently ignored asset."""
    writer, _ = _writer(FakeResponse({"assets": [{"id": "d9", "properties": {SOURCE_ID: "x"}}]}))

    with pytest.raises(ValueError, match="d9"):
        writer.create_assets([_asset("a1")])


def test_update_sends_only_set_fields_and_reports_partial_failures() -> None:
    """An update carries only its set fields; failures pair with inner errors by asset ID."""
    writer, session = _writer(
        FakeResponse(
            {
                "assets": [{"id": "d1"}],
                "failed": [{"id": "d3"}, {"id": "d2"}],
                "error": {
                    "name": "Skyline.OneOrMoreErrorsOccurred",
                    "innerErrors": [
                        {"name": "Skyline.Invalid", "resourceId": "d2"},
                        {"name": "Skyline.NotFound", "resourceId": "d3"},
                    ],
                },
            }
        )
    )

    result = writer.update_assets(
        [
            AssetUpdate(id="d1", properties={"k": "v"}),
            AssetUpdate(id="d2", file_ids=["f1"]),
            AssetUpdate(id="d3", file_ids=[]),
        ]
    )

    assert session.calls[0]["url"] == "https://destination/niapm/v1/update-assets"
    assert session.calls[0]["json"] == {
        "assets": [
            {"id": "d1", "properties": {"k": "v"}},
            {"id": "d2", "fileIds": ["f1"]},
            {"id": "d3", "fileIds": []},
        ]
    }
    assert result == UpdateResult(
        updated={"d1"},
        failed={
            "d3": ItemFailure("Skyline.NotFound"),
            "d2": ItemFailure("Skyline.Invalid"),
        },
    )


def test_update_fails_assets_the_response_does_not_mention() -> None:
    """An asset that is neither updated nor reported failed is failed."""
    writer, _ = _writer(FakeResponse({"assets": [{"id": "d1"}]}))

    result = writer.update_assets([AssetUpdate(id="d1"), AssetUpdate(id="d2")])

    assert result == UpdateResult(updated={"d1"}, failed={"d2": ItemFailure("NotAcknowledged")})


def test_delete_reports_deleted_and_failed_assets() -> None:
    """A delete reports each asset that was deleted or failed."""
    writer, session = _writer(
        FakeResponse(
            {
                "ids": ["d1"],
                "failed": ["d2"],
                "error": {
                    "name": "Skyline.OneOrMoreErrorsOccurred",
                    "innerErrors": [{"name": "Skyline.Forbidden"}],
                },
            }
        )
    )

    result = writer.delete_assets(["d1", "d2", "d3"])

    assert session.calls[0]["url"] == "https://destination/niapm/v1/delete-assets"
    assert session.calls[0]["json"] == {"ids": ["d1", "d2", "d3"]}
    assert result == DeleteResult(
        deleted={"d1"},
        failed={
            "d2": ItemFailure("Skyline.Forbidden"),
            "d3": ItemFailure("Skyline.OneOrMoreErrorsOccurred"),
        },
    )


def test_empty_writes_send_no_requests() -> None:
    """Nothing to write sends no request."""
    writer, session = _writer()

    assert writer.create_assets([]) == CreateResult()
    assert writer.update_assets([]) == UpdateResult()
    assert writer.delete_assets([]) == DeleteResult()
    assert session.calls == []


@pytest.mark.parametrize("operation", ["create", "update", "delete"])
def test_rejected_requests_raise(operation: str) -> None:
    """A request that Asset Service rejects raises instead of reporting per-asset failures."""
    writer, _ = _writer(FakeResponse({"error": {"name": "Skyline.Forbidden"}}, status=403))

    with pytest.raises(requests.HTTPError):
        if operation == "create":
            writer.create_assets([_asset("a1")])
        elif operation == "update":
            writer.update_assets([AssetUpdate(id="d1")])
        else:
            writer.delete_assets(["d1"])
