"""Tests for pure Asset Service discovery and planning policy."""

from typing import Any, Dict

import pytest

from slcli.migration.assets.client import SourceAsset
from slcli.migration.assets.discovery import (
    discover_assets,
    map_systems_to_workspaces,
    map_assets_to_destination,
    unmapped_file_ids,
)
from slcli.migration.system_client import System


def _asset(asset_id: str, minion_id: str = "minion-1", **overrides: object) -> SourceAsset:
    asset = {
        "id": asset_id,
        "name": "DAQ",
        "serialNumber": "sn-1",
        "modelName": "PXIe-6368",
        "vendorName": "NI",
        "discoveryType": "MANUAL",
        "supportsSelfCalibration": True,
        "fileIds": ["file-1"],
        "keywords": ["production"],
        "properties": {"Owner": "Engineering", "Migration.SourceId": "old"},
        "location": {"minionId": minion_id, "slotNumber": 2},
    }
    asset.update(overrides)
    return SourceAsset.model_validate(asset)


def test_map_systems_to_workspaces_resolves_workspace_ids_to_names() -> None:
    """Systems in a disabled source workspace map to None."""
    workspaces = map_systems_to_workspaces(
        [
            System(id="minion-1", workspace="workspace-1"),
            System(id="minion-2", workspace="missing-workspace"),
        ],
        {"workspace-1": "Source"},
    )

    assert workspaces == {"minion-1": "Source", "minion-2": None}


def test_planning_maps_discovered_asset_to_destination_workspace() -> None:
    """System ownership determines source and destination workspace placement."""
    discovery = discover_assets(
        [_asset("asset-1")],
        workspace_names_by_id={},
        system_workspaces={"minion-1": "Source"},
    )
    plan = map_assets_to_destination(
        discovery,
        workspace_mappings={"Source": "Target"},
        destination_minion_ids={"minion-1"},
        destination_file_ids_by_source_id={"file-1": "destination-file-1"},
        existing_source_file_ids=set(),
    )

    assert len(plan.assets) == 1
    asset = plan.assets[0]
    assert (asset.workspace, asset.destination_workspace, asset.decision) == (
        "Source",
        "Target",
        "include",
    )
    assert asset.location.minion_id == "minion-1"
    assert (asset.supports_self_calibration, asset.supports_external_calibration) == (
        True,
        False,
    )
    assert asset.properties == {"Owner": "Engineering"}


def test_discovery_preserves_numeric_metadata_and_external_calibration_capability() -> None:
    """Asset number fields and each calibration capability are retained."""
    discovery = discover_assets(
        [
            _asset(
                "asset-1",
                modelNumber=42,
                vendorNumber=7,
                busType="PCI_PXI",
                firmwareVersion="1.0",
                hardwareVersion="A",
                visaResourceName="PXI1Slot2",
                isNIAsset=True,
                assetType="DEVICE_UNDER_TEST",
                customCalibrationInterval=24,
                supportsSelfCalibration=False,
                supportsExternalCalibration=True,
            )
        ],
        workspace_names_by_id={},
        system_workspaces={"minion-1": "Source"},
    )

    asset = discovery.assets[0]
    assert (asset.model_number, asset.vendor_number, asset.bus_type) == (42, 7, "PCI_PXI")
    assert (asset.firmware_version, asset.hardware_version, asset.visa_resource_name) == (
        "1.0",
        "A",
        "PXI1Slot2",
    )
    assert (asset.is_ni_asset, asset.asset_type, asset.custom_calibration_interval) == (
        True,
        "DEVICE_UNDER_TEST",
        24,
    )
    assert (asset.supports_self_calibration, asset.supports_external_calibration) == (
        False,
        True,
    )


def test_discovery_falls_back_to_default_for_unknown_system() -> None:
    """Assets without a workspace or known owning system are placed in Default."""
    discovery = discover_assets(
        [_asset("asset-1", minion_id="unknown", fileIds=[])],
        workspace_names_by_id={},
        system_workspaces={},
    )

    asset = discovery.assets[0]
    assert (asset.workspace, asset.destination_workspace, asset.decision) == (
        "Default",
        None,
        None,
    )


def test_planning_does_not_require_a_system_for_empty_minion_id() -> None:
    """A physical asset with no owning minion is eligible without a destination system."""
    discovery = discover_assets(
        [_asset("asset-1", minion_id="", fileIds=[])],
        workspace_names_by_id={},
        system_workspaces={},
    )
    plan = map_assets_to_destination(
        discovery,
        workspace_mappings={"Default": "Default"},
        destination_minion_ids=set(),
        destination_file_ids_by_source_id={},
        existing_source_file_ids=set(),
    )

    asset = plan.assets[0]
    assert (asset.workspace, asset.decision, asset.missing_destination_system) == (
        "Default",
        "include",
        False,
    )


def test_discovery_orders_assets_newest_first() -> None:
    """Assets are ordered by descending update time, then ID, with undated assets last."""
    discovery = discover_assets(
        [
            _asset("undated"),
            _asset("old", updatedAt="2026-01-01T00:00:00Z"),
            _asset("new-b", updatedAt="2026-03-01T00:00:00Z"),
            _asset("new-a", updatedAt="2026-03-01T00:00:00Z"),
        ],
        workspace_names_by_id={},
        system_workspaces={"minion-1": "Source"},
    )

    assert [asset.id for asset in discovery.assets] == ["new-a", "new-b", "old", "undated"]


def test_discovery_omits_assets_outside_selected_workspaces() -> None:
    """Selected source workspaces define the discovered asset scope."""
    discovery = discover_assets(
        [_asset("in"), _asset("out", minion_id="minion-2")],
        workspace_names_by_id={},
        system_workspaces={"minion-1": "Selected", "minion-2": "Other"},
        selected_workspaces={"Selected"},
    )

    assert [asset.id for asset in discovery.assets] == ["in"]
    assert discovery.out_of_scope_count == 1


def test_discovery_uses_the_asset_workspace_over_its_system() -> None:
    """An asset's own workspace decides its scope, even when its system is elsewhere."""
    discovery = discover_assets(
        [_asset("in", workspace="selected-id"), _asset("out", workspace="other-id")],
        workspace_names_by_id={"selected-id": "Selected", "other-id": "Other"},
        system_workspaces={"minion-1": "Other"},
        selected_workspaces={"Selected"},
    )

    assert [(asset.id, asset.workspace) for asset in discovery.assets] == [("in", "Selected")]
    assert discovery.out_of_scope_count == 1


def test_discovery_omits_assets_in_disabled_workspaces() -> None:
    """An asset in an unknown or disabled workspace is out of scope, not placed in Default."""
    discovery = discover_assets(
        [_asset("asset-1", workspace="disabled-id")],
        workspace_names_by_id={"default-id": "Default"},
        system_workspaces={},
    )

    assert discovery.assets == ()
    assert discovery.out_of_scope_count == 1


def test_discovery_omits_assets_on_systems_in_disabled_workspaces() -> None:
    """An asset inheriting a disabled workspace from its system is out of scope."""
    discovery = discover_assets(
        [_asset("asset-1")],
        workspace_names_by_id={"default-id": "Default"},
        system_workspaces={"minion-1": None},
    )

    assert discovery.assets == ()
    assert discovery.out_of_scope_count == 1


def test_planning_excludes_assets_without_destination_workspace_mapping() -> None:
    """An unmapped source workspace excludes its assets with a reason."""
    discovery = discover_assets(
        [_asset("asset-1")],
        workspace_names_by_id={},
        system_workspaces={"minion-1": "Source"},
    )
    plan = map_assets_to_destination(
        discovery,
        workspace_mappings={},
        destination_minion_ids={"minion-1"},
        destination_file_ids_by_source_id={"file-1": "destination-file-1"},
        existing_source_file_ids=set(),
    )

    asset = plan.assets[0]
    assert (asset.decision, asset.destination_workspace) == ("exclude", None)
    assert asset.exclusion_reason == "no destination workspace mapping"


@pytest.mark.parametrize(
    "overrides, reason",
    [
        (
            {"serialNumber": "0", "location": {"physicalLocation": "Lab"}},
            "incomplete identification: no serial number or system",
        ),
        (
            {"modelName": " ", "modelNumber": 0, "vendorName": None},
            "incomplete identification: no model, no vendor",
        ),
        ({"modelName": None}, "incomplete identification: no model"),
        ({"vendorName": None}, "incomplete identification: no vendor"),
    ],
)
def test_planning_excludes_assets_that_asset_service_cannot_identify(
    overrides: Dict[str, Any], reason: str
) -> None:
    """An asset needs a serial number or system, a model, and a vendor to be created."""
    discovery = discover_assets(
        [_asset("asset-1", **overrides)],
        workspace_names_by_id={},
        system_workspaces={},
    )
    plan = map_assets_to_destination(
        discovery,
        workspace_mappings={"Default": "Default"},
        destination_minion_ids=set(),
        destination_file_ids_by_source_id={"file-1": "destination-file-1"},
        existing_source_file_ids=set(),
    )

    asset = plan.assets[0]
    assert (asset.decision, asset.exclusion_reason) == ("exclude", reason)


def test_planning_includes_assets_whose_system_stands_in_for_the_serial_number() -> None:
    """A blank or 0 serial number is identified by the asset's system."""
    discovery = discover_assets(
        [_asset("asset-1", serialNumber="0")],
        workspace_names_by_id={},
        system_workspaces={"minion-1": "Source"},
    )
    plan = map_assets_to_destination(
        discovery,
        workspace_mappings={"Source": "Target"},
        destination_minion_ids={"minion-1"},
        destination_file_ids_by_source_id={"file-1": "destination-file-1"},
        existing_source_file_ids=set(),
    )

    assert plan.assets[0].decision == "include"


def test_planning_warns_about_missing_destination_system() -> None:
    """System-located assets are still planned when their minion is not yet on the destination."""
    discovery = discover_assets(
        [_asset("asset-1")],
        workspace_names_by_id={},
        system_workspaces={"minion-1": "Source"},
    )
    plan = map_assets_to_destination(
        discovery,
        workspace_mappings={"Source": "Target"},
        destination_minion_ids=set(),
        destination_file_ids_by_source_id={"file-1": "destination-file-1"},
        existing_source_file_ids=set(),
    )

    asset = plan.assets[0]
    assert asset.decision == "include"
    assert asset.missing_destination_system is True
    assert asset.unmapped_file_links == ()


def test_planning_records_unmapped_file_links_with_cause() -> None:
    """Unmapped links are recorded, not blocking, with whether the source file still exists."""
    discovery = discover_assets(
        [_asset("asset-1", fileIds=["file-2", "file-1", "file-3"])],
        workspace_names_by_id={},
        system_workspaces={"minion-1": "Source"},
    )
    plan = map_assets_to_destination(
        discovery,
        workspace_mappings={"Source": "Target"},
        destination_minion_ids={"minion-1"},
        destination_file_ids_by_source_id={"file-3": "destination-file-3"},
        existing_source_file_ids={"file-1"},
    )

    asset = plan.assets[0]
    assert asset.decision == "include"
    assert asset.missing_destination_system is False
    assert [(link.file_id, link.cause) for link in asset.unmapped_file_links] == [
        ("file-1", "workspace-not-selected"),
        ("file-2", "source-file-missing"),
    ]


def test_unmapped_file_ids_are_distinct_across_assets() -> None:
    """Each unmapped source file is listed once, however many assets link it."""
    discovery = discover_assets(
        [_asset("asset-1", fileIds=["file-2", "file-1"]), _asset("asset-2", fileIds=["file-2"])],
        workspace_names_by_id={},
        system_workspaces={"minion-1": "Source"},
    )

    assert unmapped_file_ids(discovery, {"file-1": "destination-file-1"}) == ("file-2",)
