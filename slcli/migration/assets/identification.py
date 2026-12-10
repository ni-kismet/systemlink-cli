"""Identify assets the way Asset Service does."""

from typing import Optional, Union

from slcli.migration.assets.client import DestinationAsset
from slcli.migration.assets.models import AssetIdentification, DiscoveredAsset


def _text(value: Optional[str]) -> Optional[str]:
    return (value or "").strip() or None


def identify(asset: Union[DiscoveredAsset, DestinationAsset]) -> AssetIdentification:
    """Return an asset's identification as Asset Service stores it.

    Asset Service uses the serial number, model, and vendor as a unique key per
    organization. Creating an asset requires a valid identification, and an asset
    whose identification already exists is not created again. Substituting defaults
    would not help, since assets that share them would collide.

    Text is trimmed, and blank text and 0 numbers are unset. A blank or "0" serial number
    is replaced by the system's minion ID, as Asset Service does on create. Destination
    assets already store that ID.
    """
    serial_number = (asset.serial_number or "").strip()
    if isinstance(asset, DiscoveredAsset) and serial_number in ("", "0"):
        serial_number = (asset.location.minion_id or "").strip()
    return AssetIdentification(
        serial_number=serial_number,
        model_name=_text(asset.model_name),
        model_number=asset.model_number or None,
        vendor_name=_text(asset.vendor_name),
        vendor_number=asset.vendor_number or None,
    )
