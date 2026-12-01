"""Pure Asset Service discovery and planning policy."""

from collections.abc import Collection, Iterable, Mapping
from typing import Dict, Optional, Tuple

from slcli.migration.assets.client import SourceAsset, SourceAssetLocation
from slcli.migration.assets.models import (
    AssetDiscovery,
    AssetLocation,
    DiscoveredAsset,
    UnmappedFileLink,
)
from slcli.migration.testmonitor.discovery import DEFAULT_WORKSPACE


def _location(location: Optional[SourceAssetLocation]) -> AssetLocation:
    if location is None:
        return AssetLocation()
    return AssetLocation(
        minion_id=location.minion_id,
        physical_location=location.physical_location,
        parent=location.parent,
        resource_uri=location.resource_uri,
        slot_number=location.slot_number,
        asset_presence=location.state.asset_presence if location.state else None,
    )


def _properties(properties: Optional[Mapping[str, str]]) -> Dict[str, str]:
    return {
        name: value
        for name, value in (properties or {}).items()
        if not name.startswith("Migration.")
    }


def _unmapped_file_links(
    file_ids: Collection[str],
    destination_file_ids_by_source_id: Mapping[str, str],
) -> Tuple[UnmappedFileLink, ...]:
    return tuple(
        UnmappedFileLink(file_id=file_id)
        for file_id in sorted(set(file_ids).difference(destination_file_ids_by_source_id))
    )


def _newest_first(asset: DiscoveredAsset) -> Tuple[bool, float, str]:
    updated_at = asset.updated_at
    return (updated_at is None, -updated_at.timestamp() if updated_at else 0.0, asset.id)


def discover_assets(
    records: Iterable[SourceAsset],
    source_system_workspaces: Mapping[str, str],
    destination_minion_ids: Collection[str],
    destination_file_ids_by_source_id: Mapping[str, str],
    workspace_mappings: Optional[Mapping[str, str]] = None,
) -> AssetDiscovery:
    """Create compact asset discovery results from source Asset Service records.

    The source workspace is determined from the owning system's minion ID. Assets
    whose system is unknown fall back to Default. When workspace mappings are
    supplied, only mapped source workspaces are retained. Assets are ordered
    newest-first by update time, then by ID; assets without an update time are last.

    A missing destination system or unmapped file link is recorded as a planning
    warning; the asset is still included.
    """
    assets = []
    out_of_scope_count = 0
    for record in records:
        location = _location(record.location)
        workspace = source_system_workspaces.get(location.minion_id or "", DEFAULT_WORKSPACE)
        if workspace_mappings is not None and workspace not in workspace_mappings:
            out_of_scope_count += 1
            continue

        file_ids = tuple(record.file_ids or ())
        assets.append(
            DiscoveredAsset(
                id=record.id,
                workspace=workspace,
                decision="include",
                discovery_type=record.discovery_type,
                name=record.name,
                model_name=record.model_name,
                model_number=record.model_number,
                serial_number=record.serial_number,
                vendor_name=record.vendor_name,
                vendor_number=record.vendor_number,
                bus_type=record.bus_type,
                part_number=record.part_number,
                firmware_version=record.firmware_version,
                hardware_version=record.hardware_version,
                visa_resource_name=record.visa_resource_name,
                is_ni_asset=record.is_ni_asset,
                asset_type=record.asset_type,
                custom_calibration_interval=record.custom_calibration_interval,
                location=location,
                supports_self_calibration=record.supports_self_calibration is True,
                supports_external_calibration=record.supports_external_calibration is True,
                file_ids=file_ids,
                updated_at=record.updated_at,
                keywords=tuple(record.keywords or ()),
                properties=_properties(record.properties),
                destination_workspace=(
                    workspace_mappings[workspace] if workspace_mappings is not None else workspace
                ),
                missing_destination_system=bool(
                    location.minion_id and location.minion_id not in destination_minion_ids
                ),
                unmapped_file_links=_unmapped_file_links(
                    file_ids, destination_file_ids_by_source_id
                ),
            )
        )
    return AssetDiscovery(
        assets=tuple(sorted(assets, key=_newest_first)),
        out_of_scope_count=out_of_scope_count,
    )
