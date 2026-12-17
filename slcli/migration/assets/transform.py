"""Transform planned assets into destination Asset Service requests."""

from dataclasses import dataclass
from typing import Dict, List, Mapping, Optional

from slcli.migration.annotations import (
    INCOMPLETE,
    MIGRATION_ID,
    SOURCE_HOSTNAME,
    SOURCE_ID,
    STARTED_AT,
    STATUS,
)
from slcli.migration.assets.client import DestinationAsset
from slcli.migration.assets.models import DiscoveredAsset
from slcli.migration.assets.writer import (
    AssetCreate,
    AssetLocationRequest,
    AssetPresenceState,
    AssetUpdate,
)

MIN_CALIBRATION_INTERVAL_MONTHS = 1
MAX_CALIBRATION_INTERVAL_MONTHS = 120


@dataclass(frozen=True)
class TransformContext:
    """What every asset of one migration batch is transformed with."""

    migration_id: str
    source_hostname: str
    started_at: str
    destination_workspace_ids: Mapping[str, str]
    """Destination workspace IDs by workspace name."""
    file_id_map: Mapping[str, str]
    """Destination file IDs by source file ID."""


def annotations(asset: DiscoveredAsset, context: TransformContext) -> Dict[str, str]:
    """Return the properties that mark an asset as this migration's, not yet complete."""
    return {
        SOURCE_ID: asset.id,
        SOURCE_HOSTNAME: context.source_hostname,
        MIGRATION_ID: context.migration_id,
        STARTED_AT: context.started_at,
        STATUS: INCOMPLETE,
    }


def mapped_file_ids(asset: DiscoveredAsset, context: TransformContext) -> List[str]:
    """Return the distinct destination IDs of the asset's mapped files, omitting unmapped links."""
    mapped = (context.file_id_map.get(file_id) for file_id in asset.file_ids)
    return list(dict.fromkeys(file_id for file_id in mapped if file_id))


def _valid_interval(interval: Optional[int]) -> Optional[int]:
    if interval is not None and (
        MIN_CALIBRATION_INTERVAL_MONTHS <= interval <= MAX_CALIBRATION_INTERVAL_MONTHS
    ):
        return interval
    return None


def _location(asset: DiscoveredAsset) -> Optional[AssetLocationRequest]:
    source = asset.location
    location = AssetLocationRequest(
        minion_id=source.minion_id,
        physical_location=source.physical_location,
        resource_uri=source.resource_uri,
        slot_number=source.slot_number,
        state=(
            AssetPresenceState(asset_presence=source.asset_presence)
            if source.asset_presence
            else None
        ),
    )
    return location if location.model_dump(exclude_none=True) else None


def create_request(asset: DiscoveredAsset, context: TransformContext) -> AssetCreate:
    """Transform a planned asset into a request that creates it, incomplete.

    Source IDs, update times, computed status, and calibration data are not sent. The
    location's parent is a source asset ID, so it is not sent either. A source
    ``assetType`` that is unset stays unset, so the destination defaults it. A custom
    calibration interval outside the destination's range is not sent.

    Raises:
        ValueError: If the asset's destination workspace has no destination ID.
    """
    workspace = context.destination_workspace_ids.get(asset.destination_workspace or "")
    if workspace is None:
        raise ValueError(f"Asset {asset.id} has no destination workspace ID")
    file_ids = mapped_file_ids(asset, context)
    return AssetCreate(
        workspace=workspace,
        discovery_type=asset.discovery_type,
        name=asset.name,
        model_name=asset.model_name,
        model_number=asset.model_number,
        serial_number=asset.serial_number,
        vendor_name=asset.vendor_name,
        vendor_number=asset.vendor_number,
        bus_type=asset.bus_type,
        part_number=asset.part_number,
        firmware_version=asset.firmware_version,
        hardware_version=asset.hardware_version,
        visa_resource_name=asset.visa_resource_name,
        isNIAsset=asset.is_ni_asset,
        asset_type=asset.asset_type,
        custom_calibration_interval=_valid_interval(asset.custom_calibration_interval),
        location=_location(asset),
        file_ids=file_ids or None,
        keywords=list(asset.keywords) or None,
        properties={
            **{k: v for k, v in asset.properties.items() if not k.startswith("Migration.")},
            **annotations(asset, context),
        },
    )


def annotate_request(
    asset: DiscoveredAsset, existing: DestinationAsset, context: TransformContext
) -> AssetUpdate:
    """Return the update that annotates an accepted existing asset as incomplete.

    The update carries only properties. Asset Service replaces the property collection
    when one is sent, so the destination's own properties are sent back with the
    annotations. Source metadata, keywords, and properties are not sent.
    """
    return AssetUpdate(
        id=existing.id, properties={**(existing.properties or {}), **annotations(asset, context)}
    )
