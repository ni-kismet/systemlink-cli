"""Profile-bound Asset Service queries for migration discovery."""

from collections.abc import Iterator
from typing import Dict, Iterable, List, Optional, Protocol

import requests
from pydantic import AwareDatetime, Field

from slcli.migration.api import REQUEST_TIMEOUT_SECONDS, ApiModel
from slcli.migration.connection import MigrationConnection

PAGE_SIZE = 1000


class SourceAssetState(ApiModel):
    """The presence state of a source asset location."""

    asset_presence: Optional[str] = None


class SourceAssetLocation(ApiModel):
    """The location of a source asset."""

    minion_id: Optional[str] = None
    physical_location: Optional[str] = None
    parent: Optional[str] = None
    resource_uri: Optional[str] = None
    slot_number: Optional[int] = None
    state: Optional[SourceAssetState] = None


class SourceAsset(ApiModel):
    """A source Asset Service asset, limited to the fields discovery uses."""

    id: str
    workspace: Optional[str] = None
    """Workspace ID, when the source Asset Service reports one."""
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
    location: Optional[SourceAssetLocation] = None
    supports_self_calibration: Optional[bool] = None
    supports_external_calibration: Optional[bool] = None
    file_ids: Optional[List[str]] = None
    updated_at: Optional[AwareDatetime] = None
    keywords: Optional[List[str]] = None
    properties: Optional[Dict[str, str]] = None


class AssetQuery(Protocol):
    """Asset Service queries needed by migration discovery."""

    def query_assets(self) -> Iterable[SourceAsset]:
        """Return every source asset needed for discovery."""
        ...


class _AssetPage(ApiModel):
    """One offset-paginated Asset Service response."""

    assets: List[SourceAsset] = Field(default_factory=list)


class AssetClient:
    """Query Asset Service using one profile-bound migration connection."""

    __test__ = False

    def __init__(
        self,
        connection: MigrationConnection,
        session: Optional[requests.Session] = None,
    ) -> None:
        """Initialize an Asset Service query client."""
        self._url = f"{connection.base_url}/niapm/v1/query-assets"
        self._session = session or connection.create_session(("niapm/v1/query-assets",))

    def query_assets(self) -> Iterator[SourceAsset]:
        """Yield every source asset using Asset Service offset pagination."""
        skip = 0
        while True:
            response = self._session.post(
                self._url,
                json={"skip": skip, "take": PAGE_SIZE, "descending": False},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            assets = _AssetPage.model_validate(response.json()).assets
            yield from assets
            if len(assets) < PAGE_SIZE:
                return
            skip += len(assets)
