"""Pure Asset Service discovery and planning policy."""

from collections.abc import Collection, Iterable, Mapping, Set
from typing import Dict, List, Optional, Tuple

from slcli.migration.assets.client import SourceAsset, SourceAssetLocation
from slcli.migration.assets.identification import identify
from slcli.migration.assets.models import (
    AssetDiscovery,
    AssetLocation,
    DiscoveredAsset,
    UnmappedFileLink,
)
from slcli.migration.progress import discovery_found
from slcli.migration.system_client import System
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
    existing_source_file_ids: Set[str],
) -> Tuple[UnmappedFileLink, ...]:
    return tuple(
        UnmappedFileLink(
            file_id=file_id,
            cause=(
                "workspace-not-selected"
                if file_id in existing_source_file_ids
                else "source-file-missing"
            ),
        )
        for file_id in sorted(set(file_ids).difference(destination_file_ids_by_source_id))
    )


def _newest_first(asset: DiscoveredAsset) -> Tuple[bool, float, str]:
    updated_at = asset.updated_at
    return (updated_at is None, -updated_at.timestamp() if updated_at else 0.0, asset.id)


def map_systems_to_workspaces(
    systems: Iterable[System], workspace_names_by_id: Mapping[str, str]
) -> Dict[str, Optional[str]]:
    """Return workspace names indexed by system minion ID.

    Systems whose workspace ID is not in ``workspace_names_by_id`` map to None.
    """
    return {system.id: workspace_names_by_id.get(system.workspace) for system in systems}


def _workspace(
    record: SourceAsset,
    location: AssetLocation,
    workspace_names_by_id: Mapping[str, str],
    system_workspaces: Mapping[str, Optional[str]],
) -> Optional[str]:
    if record.workspace:
        return workspace_names_by_id.get(record.workspace)
    return system_workspaces.get(location.minion_id or "", DEFAULT_WORKSPACE)


def discover_assets(
    records: Iterable[SourceAsset],
    workspace_names_by_id: Mapping[str, str],
    system_workspaces: Mapping[str, Optional[str]],
    selected_workspaces: Optional[Collection[str]] = None,
) -> AssetDiscovery:
    """Create compact asset discovery results from source Asset Service records.

    An asset's source workspace is its own workspace. An asset without one is mapped
    to its owning system's source workspace, or Default when it has no known system.
    Assets outside the selected source workspaces, including assets in workspaces
    missing from ``workspace_names_by_id`` or on systems mapped to None, are counted
    but not retained. Assets are ordered newest-first by update time, then by ID;
    assets without an update time are last.

    Args:
        records: Source Asset Service assets.
        workspace_names_by_id: Enabled source workspace names by ID.
        system_workspaces: Workspace name by system minion ID, or None when the
            system's workspace is disabled; used for assets without a workspace.
        selected_workspaces: Source workspace names to discover; all when None.
    """
    assets = []
    out_of_scope_count = 0
    for record in records:
        location = _location(record.location)
        workspace = _workspace(record, location, workspace_names_by_id, system_workspaces)
        if workspace is None or (
            selected_workspaces is not None and workspace not in selected_workspaces
        ):
            out_of_scope_count += 1
            continue

        assets.append(
            DiscoveredAsset(
                id=record.id,
                workspace=workspace,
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
                file_ids=tuple(record.file_ids or ()),
                updated_at=record.updated_at,
                keywords=tuple(record.keywords or ()),
                properties=_properties(record.properties),
            )
        )
        discovery_found(**{"assets (plan only)": len(assets)})
    return AssetDiscovery(
        assets=tuple(sorted(assets, key=_newest_first)),
        out_of_scope_count=out_of_scope_count,
    )


def unmapped_file_ids(
    discovery: AssetDiscovery, destination_file_ids_by_source_id: Mapping[str, str]
) -> Tuple[str, ...]:
    """Return the sorted source file IDs linked by discovered assets but absent from the map."""
    return tuple(
        sorted(
            {file_id for asset in discovery.assets for file_id in asset.file_ids}.difference(
                destination_file_ids_by_source_id
            )
        )
    )


def _identification_gaps(asset: DiscoveredAsset) -> List[str]:
    """Return the missing identification fields required by Asset Service.

    Asset Service uses the identification as a unique key and rejects an asset without a
    complete one.
    """
    identification = identify(asset)
    gaps = []
    # serial_number is the system's minion ID if the asset has no serial number, so a
    # blank or "0" here means it has neither.
    if identification.serial_number in ("", "0"):
        gaps.append("no serial number or system")
    if not (identification.model_number or identification.model_name):
        gaps.append("no model")
    if not (identification.vendor_number or identification.vendor_name):
        gaps.append("no vendor")
    return gaps


def _plan_asset(
    asset: DiscoveredAsset,
    workspace_mappings: Mapping[str, str],
    destination_minion_ids: Collection[str],
    destination_file_ids_by_source_id: Mapping[str, str],
    existing_source_file_ids: Set[str],
) -> DiscoveredAsset:
    destination_workspace = workspace_mappings.get(asset.workspace)
    if destination_workspace is None:
        return asset.model_copy(
            update={
                "decision": "exclude",
                "exclusion_reason": "no destination workspace mapping",
            }
        )
    gaps = _identification_gaps(asset)
    if gaps:
        return asset.model_copy(
            update={
                "decision": "exclude",
                "exclusion_reason": f"incomplete identification: {', '.join(gaps)}",
            }
        )
    minion_id = asset.location.minion_id
    return asset.model_copy(
        update={
            "decision": "include",
            "destination_workspace": destination_workspace,
            "missing_destination_system": bool(
                minion_id and minion_id not in destination_minion_ids
            ),
            "unmapped_file_links": _unmapped_file_links(
                asset.file_ids, destination_file_ids_by_source_id, existing_source_file_ids
            ),
        }
    )


def plan_assets(
    discovery: AssetDiscovery,
    workspace_mappings: Mapping[str, str],
    destination_minion_ids: Collection[str],
    destination_file_ids_by_source_id: Mapping[str, str],
    existing_source_file_ids: Set[str],
) -> AssetDiscovery:
    """Record a planning decision for each discovered asset.

    An asset is excluded with a reason when its source workspace has no destination
    mapping or its identification is incomplete. A missing destination system or
    unmapped file link is recorded as a warning without excluding the asset.

    Args:
        discovery: Persisted source-only discovery results.
        workspace_mappings: Destination workspace name by source workspace name.
        destination_minion_ids: Minion IDs of systems on the destination.
        destination_file_ids_by_source_id: Destination file ID by source file ID.
        existing_source_file_ids: Unmapped file IDs that still exist on the source, so
            their workspace is not selected; other unmapped files are missing.
    """
    return discovery.model_copy(
        update={
            "assets": tuple(
                _plan_asset(
                    asset,
                    workspace_mappings,
                    destination_minion_ids,
                    destination_file_ids_by_source_id,
                    existing_source_file_ids,
                )
                for asset in discovery.assets
            )
        }
    )
