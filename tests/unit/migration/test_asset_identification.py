"""Tests for identifying assets the way Asset Service does."""

from typing import Optional

import pytest

from slcli.migration.assets.client import DestinationAsset
from slcli.migration.assets.identification import identify
from slcli.migration.assets.models import AssetIdentification, AssetLocation, DiscoveredAsset


def _asset(**fields: object) -> DiscoveredAsset:
    values = {
        "id": "a1",
        "workspace": "Lab",
        "serial_number": "sn-1",
        "model_name": "PXIe-6368",
        "vendor_name": "NI",
    }
    return DiscoveredAsset.model_validate({**values, **fields})


def test_identification_keeps_complete_fields() -> None:
    """Numbers and names are kept as given."""
    asset = _asset(model_number=30001, vendor_number=4244)

    assert identify(asset) == AssetIdentification(
        serial_number="sn-1",
        model_name="PXIe-6368",
        model_number=30001,
        vendor_name="NI",
        vendor_number=4244,
    )


def test_identification_trims_text_and_treats_blank_text_and_zero_as_unset() -> None:
    """Asset Service trims text, and reports unset numbers as 0."""
    asset = _asset(
        serial_number=" sn-1 ", model_name=" ", model_number=0, vendor_name=" NI ", vendor_number=0
    )

    assert identify(asset) == AssetIdentification(serial_number="sn-1", vendor_name="NI")


@pytest.mark.parametrize("serial_number", [None, " ", "0", " 0 "])
def test_identification_uses_the_minion_id_for_a_missing_serial_number(
    serial_number: Optional[str],
) -> None:
    """Asset Service stores the system's minion ID as a blank or 0 serial number."""
    asset = _asset(serial_number=serial_number, location=AssetLocation(minion_id=" minion-1 "))

    assert identify(asset).serial_number == "minion-1"


def test_identification_leaves_a_missing_serial_number_without_a_system_blank() -> None:
    """An asset with neither a serial number nor a system has no usable serial number."""
    assert identify(_asset(serial_number="0")).serial_number == ""


def test_identification_of_a_destination_asset_uses_its_stored_fields() -> None:
    """A destination asset already stores the minion ID, so a 0 serial number stays as is."""
    asset = DestinationAsset(id="d1", serial_number="0", model_name=" PXIe-6368 ", vendor_number=0)

    assert identify(asset) == AssetIdentification(serial_number="0", model_name="PXIe-6368")
