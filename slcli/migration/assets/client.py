"""Profile-bound Asset Service queries for migration."""

from collections.abc import Iterator
from typing import Any, Dict, Generic, Iterable, List, Optional, Protocol, Type, TypeVar

import requests
from pydantic import AwareDatetime, Field

from slcli.migration.api import REQUEST_TIMEOUT_SECONDS, ApiModel
from slcli.migration.connection import MigrationConnection
from slcli.utils import escape_filter_value

PAGE_SIZE = 1000
SERIAL_NUMBERS_PER_QUERY = 500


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


class DestinationAsset(ApiModel):
    """A destination Asset Service asset, limited to the fields reconciliation uses."""

    id: str
    serial_number: Optional[str] = None
    model_name: Optional[str] = None
    model_number: Optional[int] = None
    vendor_name: Optional[str] = None
    vendor_number: Optional[int] = None
    workspace: Optional[str] = None
    custom_calibration_interval: Optional[int] = None
    file_ids: Optional[List[str]] = None
    properties: Optional[Dict[str, str]] = None


class AssetQuery(Protocol):
    """Asset Service queries needed by migration discovery."""

    def query_assets(self) -> Iterable[SourceAsset]:
        """Return every source asset needed for discovery."""
        ...


_Asset = TypeVar("_Asset", bound=ApiModel)


class _AssetPage(ApiModel, Generic[_Asset]):
    """One offset-paginated Asset Service response."""

    assets: List[_Asset] = Field(default_factory=list)


class AssetClient:
    """Query Asset Service using one profile-bound migration connection."""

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
        return self._query(_AssetPage[SourceAsset], {})

    def query_by_serial_numbers(self, serial_numbers: Iterable[str]) -> Iterator[DestinationAsset]:
        """Yield every asset whose serial number is one of the given values.

        Asset Service stores serial numbers trimmed, so the values are trimmed and blank
        ones skipped. Query filters take no substitutions, so serial numbers are escaped
        into the filter, in chunks of ``SERIAL_NUMBERS_PER_QUERY``. The service rewrites
        some filter shorthands even inside string literals, so an unusual serial number
        can be missed; creating that asset then fails as already existing.
        """
        unique = sorted({serial.strip() for serial in serial_numbers} - {""})
        for start in range(0, len(unique), SERIAL_NUMBERS_PER_QUERY):
            chunk = unique[start : start + SERIAL_NUMBERS_PER_QUERY]
            query = " || ".join(f'SerialNumber == "{escape_filter_value(s)}"' for s in chunk)
            yield from self._query(_AssetPage[DestinationAsset], {"filter": query})

    def _query(self, page: Type[_AssetPage[_Asset]], body: Dict[str, Any]) -> Iterator[_Asset]:
        skip = 0
        while True:
            response = self._session.post(
                self._url,
                json={"skip": skip, "take": PAGE_SIZE, "descending": False, **body},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            assets = page.model_validate(response.json()).assets
            yield from assets
            if len(assets) < PAGE_SIZE:
                return
            skip += len(assets)
