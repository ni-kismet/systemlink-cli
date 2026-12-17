"""Tests for persisted Asset Service discovery models."""

from datetime import datetime

import pytest
from pydantic import ValidationError

from slcli.migration.assets.models import (
    AssetDecision,
    AssetDiscovery,
    AssetLocation,
    DiscoveredAsset,
    UnmappedFileLink,
)
from slcli.migration.schema import SCHEMA_VERSION


def test_asset_discovery_serializes_compact_asset_metadata() -> None:
    """Persisted discovery contains only the fields needed by later stages."""
    discovery = AssetDiscovery(
        assets=(
            DiscoveredAsset(
                id="asset-1",
                workspace="Source",
                decision="include",
                discovery_type="MANUAL",
                name="DAQ",
                serial_number="serial-1",
                bus_type="PCI_PXI",
                is_ni_asset=True,
                custom_calibration_interval=12,
                location=AssetLocation(minion_id="minion-1", slot_number=2),
                supports_self_calibration=True,
                file_ids=("file-1",),
                updated_at=datetime.fromisoformat("2026-01-01T00:00:00+00:00"),
                keywords=("production",),
                properties={"Owner": "Engineering"},
                destination_workspace="Target",
                missing_destination_system=True,
                unmapped_file_links=(
                    UnmappedFileLink(file_id="file-2", cause="workspace-not-selected"),
                ),
            ),
        )
    )

    assert discovery.model_dump(mode="json") == {
        "schema_version": SCHEMA_VERSION,
        "assets": [
            {
                "id": "asset-1",
                "workspace": "Source",
                "decision": "include",
                "discovery_type": "MANUAL",
                "name": "DAQ",
                "model_name": None,
                "model_number": None,
                "serial_number": "serial-1",
                "vendor_name": None,
                "vendor_number": None,
                "bus_type": "PCI_PXI",
                "part_number": None,
                "firmware_version": None,
                "hardware_version": None,
                "visa_resource_name": None,
                "is_ni_asset": True,
                "asset_type": None,
                "custom_calibration_interval": 12,
                "location": {
                    "minion_id": "minion-1",
                    "physical_location": None,
                    "parent": None,
                    "resource_uri": None,
                    "slot_number": 2,
                    "asset_presence": None,
                },
                "supports_self_calibration": True,
                "supports_external_calibration": False,
                "file_ids": ["file-1"],
                "updated_at": "2026-01-01T00:00:00Z",
                "keywords": ["production"],
                "properties": {"Owner": "Engineering"},
                "destination_workspace": "Target",
                "missing_destination_system": True,
                "unmapped_file_links": [{"file_id": "file-2", "cause": "workspace-not-selected"}],
                "exclusion_reason": None,
                "existing_destination_id": None,
                "existing_in_other_workspace": False,
            }
        ],
        "previously_migrated": [],
        "out_of_scope_count": 0,
    }


@pytest.mark.parametrize("decision", ["include", "exclude"])
def test_asset_decision_accepts_planning_outcomes(decision: AssetDecision) -> None:
    """Discovery persists each supported terminal planning outcome."""
    asset = DiscoveredAsset(id="asset-1", workspace="Source", decision=decision)

    assert asset.decision == decision


def test_asset_discovery_rejects_unknown_decision() -> None:
    """Discovery cannot persist an unsupported planning outcome."""
    with pytest.raises(ValidationError, match="Input should be"):
        DiscoveredAsset.model_validate(
            {"id": "asset-1", "workspace": "Source", "decision": "block"}
        )
