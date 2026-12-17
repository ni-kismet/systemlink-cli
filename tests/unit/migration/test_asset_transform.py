"""Tests for transforming planned assets into destination Asset Service requests."""

from typing import Any, Dict

import pytest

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
from slcli.migration.assets.transform import (
    TransformContext,
    annotate_request,
    create_request,
    mapped_file_ids,
)

CONTEXT = TransformContext(
    migration_id="migration-1",
    source_hostname="sls.example.com",
    started_at="2026-01-01T00:00:00+00:00",
    destination_workspace_ids={"Target": "target-id"},
    file_id_map={"f1": "d-f1", "f2": "d-f2"},
)
ANNOTATIONS = {
    SOURCE_ID: "a1",
    SOURCE_HOSTNAME: "sls.example.com",
    MIGRATION_ID: "migration-1",
    STARTED_AT: "2026-01-01T00:00:00+00:00",
    STATUS: INCOMPLETE,
}


def _planned(**fields: object) -> DiscoveredAsset:
    values: Dict[str, Any] = {
        "id": "a1",
        "workspace": "Lab",
        "decision": "include",
        "destination_workspace": "Target",
        "serial_number": "sn-1",
        "model_name": "PXIe-6368",
        "vendor_name": "NI",
    }
    return DiscoveredAsset.model_validate({**values, **fields})


def _dump(asset: DiscoveredAsset) -> Dict[str, Any]:
    return create_request(asset, CONTEXT).model_dump(mode="json", by_alias=True, exclude_none=True)


def test_create_request_copies_source_fields_to_the_mapped_workspace() -> None:
    """A new asset keeps its source metadata, keywords, and properties in the mapped workspace."""
    asset = _planned(
        discovery_type="AUTOMATIC",
        name="DAQ",
        model_number=7,
        vendor_number=9,
        bus_type="PCI_PXI",
        part_number="PN",
        firmware_version="1.0",
        hardware_version="2.0",
        visa_resource_name="PXI1Slot2",
        is_ni_asset=True,
        asset_type="DEVICE_UNDER_TEST",
        custom_calibration_interval=24,
        location={
            "minion_id": "minion-1",
            "physical_location": "Lab 1",
            "parent": "chassis-1",
            "resource_uri": "uri",
            "slot_number": 0,
            "asset_presence": "PRESENT",
        },
        file_ids=["f1", "f2"],
        keywords=["production", "calibrated"],
        properties={"Owner": "Engineering", "Migration.Stale": "x"},
    )

    assert _dump(asset) == {
        "workspace": "target-id",
        "discoveryType": "AUTOMATIC",
        "name": "DAQ",
        "modelName": "PXIe-6368",
        "modelNumber": 7,
        "serialNumber": "sn-1",
        "vendorName": "NI",
        "vendorNumber": 9,
        "busType": "PCI_PXI",
        "partNumber": "PN",
        "firmwareVersion": "1.0",
        "hardwareVersion": "2.0",
        "visaResourceName": "PXI1Slot2",
        "isNIAsset": True,
        "assetType": "DEVICE_UNDER_TEST",
        "customCalibrationInterval": 24,
        "location": {
            "minionId": "minion-1",
            "physicalLocation": "Lab 1",
            "resourceUri": "uri",
            "slotNumber": 0,
            "state": {"assetPresence": "PRESENT"},
        },
        "fileIds": ["d-f1", "d-f2"],
        "keywords": ["production", "calibrated"],
        "properties": {"Owner": "Engineering", **ANNOTATIONS},
    }


def test_create_request_sends_no_calibration_data_or_source_identity() -> None:
    """Calibration values, support flags, IDs, and update times are not copied."""
    asset = _planned(
        supports_self_calibration=True,
        supports_external_calibration=True,
        updated_at="2026-01-01T00:00:00+00:00",
    )

    assert _dump(asset) == {
        "workspace": "target-id",
        "modelName": "PXIe-6368",
        "serialNumber": "sn-1",
        "vendorName": "NI",
        "properties": ANNOTATIONS,
    }


def test_create_request_omits_unmapped_files_and_duplicates() -> None:
    """Only mapped source files link, once each, in source order."""
    asset = _planned(file_ids=["f2", "unmapped", "f1", "f2"])

    assert _dump(asset)["fileIds"] == ["d-f2", "d-f1"]
    assert mapped_file_ids(_planned(file_ids=["unmapped"]), CONTEXT) == []
    assert "fileIds" not in _dump(_planned(file_ids=["unmapped"]))


@pytest.mark.parametrize(
    "interval, sent",
    [(1, True), (120, True), (0, False), (121, False), (-3, False), (None, False)],
)
def test_create_request_sends_only_valid_custom_calibration_intervals(
    interval: object, sent: bool
) -> None:
    """A custom interval outside the destination's 1-120 month range is not sent."""
    dumped = _dump(_planned(custom_calibration_interval=interval))

    assert ("customCalibrationInterval" in dumped) is sent


def test_create_request_leaves_a_missing_asset_type_unset() -> None:
    """The destination defaults an unset asset type."""
    assert "assetType" not in _dump(_planned(asset_type=None))


def test_create_request_omits_the_source_parent_asset_id() -> None:
    """The parent is a source asset ID, which means nothing on the destination."""
    dumped = _dump(_planned(location={"minion_id": "minion-1", "parent": "source-chassis"}))

    assert dumped["location"] == {"minionId": "minion-1"}
    assert _dump(_planned(location={"parent": "source-chassis"})).get("location") is None


def test_create_request_requires_a_destination_workspace_id() -> None:
    """An asset whose mapped workspace is unknown cannot be created."""
    with pytest.raises(ValueError, match="a1"):
        create_request(_planned(destination_workspace="Unknown"), CONTEXT)


def test_annotate_request_sends_destination_properties_with_annotations() -> None:
    """An accepted existing asset keeps its properties and gets only the annotations."""
    existing = DestinationAsset(id="d1", properties={"Owner": "Customer"})

    request = annotate_request(
        _planned(keywords=["source"], properties={"Owner": "Source"}, name="Source name"),
        existing,
        CONTEXT,
    )

    assert request.model_dump(mode="json", by_alias=True, exclude_none=True) == {
        "id": "d1",
        "properties": {"Owner": "Customer", **ANNOTATIONS},
    }
