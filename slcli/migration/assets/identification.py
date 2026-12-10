"""Identify assets the way Asset Service does."""

from typing import Optional

from slcli.migration.assets.models import AssetIdentification, DiscoveredAsset


def _text(value: Optional[str]) -> Optional[str]:
    return (value or "").strip() or None


def identify(asset: DiscoveredAsset) -> AssetIdentification:
    """Return an asset's identification as Asset Service stores it.

    Asset Service trims text fields, and reports unset model and vendor numbers as 0,
    so blank text and 0 are treated as unset. It creates an asset whose serial number is
    blank or "0" with its system's minion ID as the serial number instead.
    """
    serial_number = (asset.serial_number or "").strip()
    if serial_number in ("", "0"):
        serial_number = (asset.location.minion_id or "").strip()
    return AssetIdentification(
        serial_number=serial_number,
        model_name=_text(asset.model_name),
        model_number=asset.model_number or None,
        vendor_name=_text(asset.vendor_name),
        vendor_number=asset.vendor_number or None,
    )
