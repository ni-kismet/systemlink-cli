"""Tests for batch-wise reconciliation of planned assets with the destination."""

from typing import Dict, Iterable, List, Optional

import pytest

from slcli.migration.annotations import (
    COMPLETE,
    INCOMPLETE,
    MIGRATION_ID,
    SOURCE_HOSTNAME,
    SOURCE_ID,
    STATUS,
)
from slcli.migration.assets.client import DestinationAsset
from slcli.migration.assets.models import (
    AssetBatchReconciliation,
    DiscoveredAsset,
    MigratedAsset,
)
from slcli.migration.assets.reconciliation import AssetReconciliationError, reconcile_batch

MIGRATION = "migration-1"
SOURCE_HOST = "sls"


def _planned(**fields: object) -> DiscoveredAsset:
    values: Dict[str, object] = {
        "id": "a1",
        "workspace": "Lab",
        "decision": "include",
        "destination_workspace": "Lab",
        "serial_number": "sn-1",
        "model_name": "PXIe-6368",
        "vendor_name": "NI",
    }
    return DiscoveredAsset.model_validate({**values, **fields})


def _destination(properties: Optional[Dict[str, str]] = None, **fields: object) -> DestinationAsset:
    values: Dict[str, object] = {
        "id": "d1",
        "serial_number": "sn-1",
        "model_name": "PXIe-6368",
        "vendor_name": "NI",
        "workspace": "lab-id",
        "properties": properties or {},
    }
    return DestinationAsset.model_validate({**values, **fields})


def _annotations(
    status: str, migration_id: str = MIGRATION, source_id: str = "a1"
) -> Dict[str, str]:
    return {
        SOURCE_ID: source_id,
        SOURCE_HOSTNAME: SOURCE_HOST,
        MIGRATION_ID: migration_id,
        STATUS: status,
    }


class _Destination:
    def __init__(self, *assets: DestinationAsset) -> None:
        self._assets = assets

    def query_by_serial_numbers(self, serial_numbers: Iterable[str]) -> List[DestinationAsset]:
        serials = set(serial_numbers)
        return [asset for asset in self._assets if asset.serial_number in serials]


def _reconcile_batch(*candidates: DestinationAsset) -> AssetBatchReconciliation:
    return reconcile_batch(_Destination(*candidates), MIGRATION, 0, [_planned()])


@pytest.mark.parametrize(
    "properties",
    [
        {},
        _annotations(COMPLETE, migration_id="migration-0"),
        _annotations(COMPLETE, source_id="a2"),
    ],
)
def test_batch_reconciliation_migrates_assets_this_migration_has_not_written(
    properties: Dict[str, str],
) -> None:
    """Destination assets from other migrations, other source assets, or users are ignored."""
    assert _reconcile_batch(_destination(properties)) == AssetBatchReconciliation(
        batch=0, to_migrate=("a1",)
    )


def test_batch_reconciliation_skips_assets_this_migration_completed() -> None:
    """A complete asset from this migration is already migrated."""
    assert _reconcile_batch(_destination(_annotations(COMPLETE))) == AssetBatchReconciliation(
        batch=0, already_migrated=(MigratedAsset(source_id="a1", destination_id="d1"),)
    )


def test_batch_reconciliation_migrates_assets_this_migration_left_incomplete_again() -> None:
    """An incomplete asset from this migration is reported and still to migrate."""
    assert _reconcile_batch(_destination(_annotations(INCOMPLETE))) == AssetBatchReconciliation(
        batch=0,
        to_migrate=("a1",),
        incomplete=(MigratedAsset(source_id="a1", destination_id="d1"),),
    )


@pytest.mark.parametrize(
    "candidates, reason",
    [
        (
            [_destination(_annotations(COMPLETE)), _destination(_annotations(INCOMPLETE), id="d2")],
            "multiple destination assets",
        ),
        ([_destination(_annotations("PENDING"))], "status 'PENDING'"),
    ],
)
def test_batch_reconciliation_rejects_ambiguous_writes_by_this_migration(
    candidates: List[DestinationAsset], reason: str
) -> None:
    """This migration's writes that cannot be classified fail the batch."""
    with pytest.raises(AssetReconciliationError, match=f"asset a1: {reason}"):
        _reconcile_batch(*candidates)
