"""Destination Asset Service writes for migration."""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Protocol, Sequence, Set

import requests
from pydantic import Field

from slcli.migration.annotations import SOURCE_ID
from slcli.migration.api import REQUEST_TIMEOUT_SECONDS, ApiModel
from slcli.migration.connection import MigrationConnection

_NOT_ACKNOWLEDGED = "NotAcknowledged"


class AssetPresenceState(ApiModel):
    """The presence state of a new asset's location."""

    asset_presence: Optional[str] = None


class AssetLocationRequest(ApiModel):
    """The supported location fields of a new asset."""

    minion_id: Optional[str] = None
    physical_location: Optional[str] = None
    resource_uri: Optional[str] = None
    slot_number: Optional[int] = None
    state: Optional[AssetPresenceState] = None


class AssetCreate(ApiModel):
    """One asset in a ``POST /niapm/v1/assets`` request, without calibration data.

    Unset fields are left out of the request so Asset Service applies its defaults.
    """

    workspace: str
    discovery_type: Optional[str] = None
    name: Optional[str] = None
    model_name: Optional[str] = None
    model_number: Optional[int] = None
    serial_number: Optional[str] = None
    vendor_name: Optional[str] = None
    vendor_number: Optional[int] = None
    bus_type: Optional[str] = None
    part_number: Optional[str] = None
    firmware_version: Optional[str] = None
    hardware_version: Optional[str] = None
    visa_resource_name: Optional[str] = None
    is_ni_asset: Optional[bool] = Field(default=None, alias="isNIAsset")
    asset_type: Optional[str] = None
    custom_calibration_interval: Optional[int] = None
    location: Optional[AssetLocationRequest] = None
    file_ids: Optional[List[str]] = None
    keywords: Optional[List[str]] = None
    properties: Dict[str, str] = Field(default_factory=dict)


class AssetUpdate(ApiModel):
    """One asset in a ``POST /niapm/v1/update-assets`` request.

    Asset Service changes only the fields that are set. Setting ``properties``
    replaces the asset's whole property collection.
    """

    id: str
    properties: Optional[Dict[str, str]] = None
    file_ids: Optional[List[str]] = None


class AssetApiError(ApiModel):
    """A SystemLink error and the per-item errors it contains."""

    name: Optional[str] = None
    message: Optional[str] = None
    resource_id: Optional[str] = None
    inner_errors: List["AssetApiError"] = Field(default_factory=list)


class _CreatedAsset(ApiModel):
    id: str
    properties: Dict[str, str] = Field(default_factory=dict)


class _FailedCreate(ApiModel):
    """A create request that Asset Service echoed back as failed."""

    properties: Dict[str, str] = Field(default_factory=dict)


class _CreateResponse(ApiModel):
    assets: List[_CreatedAsset] = Field(default_factory=list)
    failed: List[_FailedCreate] = Field(default_factory=list)
    error: Optional[AssetApiError] = None


class _UpdatedAsset(ApiModel):
    id: str


class _FailedUpdate(ApiModel):
    id: Optional[str] = None


class _UpdateResponse(ApiModel):
    assets: List[_UpdatedAsset] = Field(default_factory=list)
    failed: List[_FailedUpdate] = Field(default_factory=list)
    error: Optional[AssetApiError] = None


class _DeleteResponse(ApiModel):
    ids: List[str] = Field(default_factory=list)
    failed: List[str] = Field(default_factory=list)
    error: Optional[AssetApiError] = None


def is_already_exists(description: str) -> bool:
    """Return whether an error says an asset's identification is already in use.

    Asset Service names the create error ``CreateAssetsAlreadyExistingAsset``.
    """
    return "alreadyexist" in description.lower()


@dataclass(frozen=True)
class ItemFailure:
    """Why Asset Service did not write one asset of a request."""

    name: str
    message: Optional[str] = None

    @property
    def already_exists(self) -> bool:
        """Return whether the asset's identification is already in use."""
        return is_already_exists(self.description)

    @property
    def description(self) -> str:
        """Return the error name, with its message when there is one."""
        return f"{self.name}: {self.message}" if self.message else self.name


@dataclass(frozen=True)
class CreateResult:
    """Per-asset outcomes of one create request, keyed by ``Migration.SourceId``.

    Every requested asset is in exactly one of ``created`` and ``failed``.
    """

    created: Dict[str, str] = field(default_factory=dict)
    """Destination asset IDs of the created assets."""
    failed: Dict[str, ItemFailure] = field(default_factory=dict)


@dataclass(frozen=True)
class UpdateResult:
    """Per-asset outcomes of one update request, keyed by destination asset ID.

    Every requested asset is in exactly one of ``updated`` and ``failed``.
    """

    updated: Set[str] = field(default_factory=set)
    failed: Dict[str, ItemFailure] = field(default_factory=dict)


@dataclass(frozen=True)
class DeleteResult:
    """Per-asset outcomes of one delete request, keyed by destination asset ID.

    Every requested asset is in exactly one of ``deleted`` and ``failed``.
    """

    deleted: Set[str] = field(default_factory=set)
    failed: Dict[str, ItemFailure] = field(default_factory=dict)


class AssetDestination(Protocol):
    """Destination asset writes needed by migration."""

    def create_assets(self, assets: Sequence[AssetCreate]) -> CreateResult:
        """Create assets."""
        ...

    def update_assets(self, updates: Sequence[AssetUpdate]) -> UpdateResult:
        """Update assets."""
        ...

    def delete_assets(self, ids: Sequence[str]) -> DeleteResult:
        """Delete assets with their calibration history."""
        ...


class AssetWriter:
    """Create, update, and delete assets on a destination.

    A request that Asset Service rejects or that fails in transit raises. A request it
    accepts can still fail for individual assets; those are returned per asset.
    """

    def __init__(
        self,
        connection: MigrationConnection,
        session: Optional[requests.Session] = None,
    ) -> None:
        """Initialize a writer with a non-replaying write session."""
        self._base_url = f"{connection.base_url}/niapm/v1"
        self._session = session or connection.create_write_session()

    def create_assets(self, assets: Sequence[AssetCreate]) -> CreateResult:
        """Create assets and return each one's outcome.

        Args:
            assets: Assets to create. Each needs a distinct ``Migration.SourceId``
                property, which identifies it in the response.

        Raises:
            ValueError: If an asset has no distinct source ID, or the response has an
                asset that was not requested.
            requests.HTTPError: If Asset Service rejects the request.
        """
        if not assets:
            return CreateResult()
        source_ids = [asset.properties.get(SOURCE_ID, "") for asset in assets]
        if "" in source_ids or len(set(source_ids)) != len(source_ids):
            raise ValueError(f"Created assets need distinct {SOURCE_ID} properties")
        body = self._post("assets", {"assets": [_dump(asset) for asset in assets]})
        response = _CreateResponse.model_validate(body)
        created: Dict[str, str] = {}
        for asset in response.assets:
            source_id = asset.properties.get(SOURCE_ID, "")
            if source_id not in source_ids:
                raise ValueError(
                    f"Asset Service created an asset that was not requested: {asset.id}"
                )
            created[source_id] = asset.id
        failed_ids = [failure.properties.get(SOURCE_ID) for failure in response.failed]
        reasons = _failure_reasons(failed_ids, response.error)
        failed = {
            source_id: reason
            for source_id, reason in zip(failed_ids, reasons)
            if source_id is not None and source_id in source_ids and source_id not in created
        }
        unacknowledged = _unacknowledged(response.error)
        for source_id in source_ids:
            if source_id not in created and source_id not in failed:
                failed[source_id] = unacknowledged
        return CreateResult(created=created, failed=failed)

    def update_assets(self, updates: Sequence[AssetUpdate]) -> UpdateResult:
        """Update assets and return each one's outcome.

        Raises:
            ValueError: If the updates have duplicate asset IDs.
            requests.HTTPError: If Asset Service rejects the request.
        """
        if not updates:
            return UpdateResult()
        ids = [update.id for update in updates]
        if len(set(ids)) != len(ids):
            raise ValueError("Updated assets need distinct IDs")
        body = self._post("update-assets", {"assets": [_dump(update) for update in updates]})
        response = _UpdateResponse.model_validate(body)
        updated = {asset.id for asset in response.assets} & set(ids)
        failed_ids = [failure.id for failure in response.failed]
        failed = {
            asset_id: reason
            for asset_id, reason in zip(failed_ids, _failure_reasons(failed_ids, response.error))
            if asset_id is not None and asset_id in ids and asset_id not in updated
        }
        unacknowledged = _unacknowledged(response.error)
        for asset_id in ids:
            if asset_id not in updated and asset_id not in failed:
                failed[asset_id] = unacknowledged
        return UpdateResult(updated=updated, failed=failed)

    def delete_assets(self, ids: Sequence[str]) -> DeleteResult:
        """Delete assets and their calibration history, and return each one's outcome.

        Raises:
            requests.HTTPError: If Asset Service rejects the request.
        """
        if not ids:
            return DeleteResult()
        response = _DeleteResponse.model_validate(self._post("delete-assets", {"ids": list(ids)}))
        deleted = set(response.ids) & set(ids)
        reasons = _failure_reasons(list(response.failed), response.error)
        failed = {
            asset_id: reason
            for asset_id, reason in zip(response.failed, reasons)
            if asset_id in ids and asset_id not in deleted
        }
        unacknowledged = _unacknowledged(response.error)
        for asset_id in ids:
            if asset_id not in deleted and asset_id not in failed:
                failed[asset_id] = unacknowledged
        return DeleteResult(deleted=deleted, failed=failed)

    def _post(self, endpoint: str, payload: Dict[str, Any]) -> Any:
        response = self._session.post(
            f"{self._base_url}/{endpoint}", json=payload, timeout=REQUEST_TIMEOUT_SECONDS
        )
        response.raise_for_status()
        return response.json() if response.content else {}


def _dump(request: ApiModel) -> Dict[str, Any]:
    return request.model_dump(mode="json", by_alias=True, exclude_none=True)


def _unacknowledged(error: Optional[AssetApiError]) -> ItemFailure:
    """Return the failure of an asset that the response neither wrote nor reported failed."""
    if error is None:
        return ItemFailure(_NOT_ACKNOWLEDGED)
    return ItemFailure(error.name or _NOT_ACKNOWLEDGED, error.message)


def _failure_reasons(
    failed_ids: Sequence[Optional[str]], error: Optional[AssetApiError]
) -> List[ItemFailure]:
    """Pair each failed asset with its inner error.

    An inner error belongs to the asset its resource ID names. Otherwise, inner errors
    pair by position when there is one per failed asset. Failed assets that stay unpaired
    get the response's own error.
    """
    inner = error.inner_errors if error else []
    by_position = len(inner) == len(failed_ids)
    reasons: List[ItemFailure] = []
    for position, failed_id in enumerate(failed_ids):
        match: Optional[AssetApiError] = next(
            (e for e in inner if failed_id is not None and e.resource_id == failed_id), None
        )
        if match is None and by_position:
            match = inner[position]
        match = match or error
        reasons.append(
            ItemFailure(match.name or _NOT_ACKNOWLEDGED, match.message)
            if match
            else ItemFailure(_NOT_ACKNOWLEDGED)
        )
    return reasons
