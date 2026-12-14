"""Tests for the Prefect tasks that migrate planned assets."""

from pathlib import Path
from typing import Iterable, List

import pytest
from prefect import flow

from slcli.migration.annotations import INCOMPLETE, MIGRATION_ID, SOURCE_HOSTNAME, SOURCE_ID, STATUS
from slcli.migration.assets import migration_task
from slcli.migration.assets.client import DestinationAsset
from slcli.migration.assets.models import (
    AssetBatchFailure,
    AssetDiscovery,
    AssetMigration,
    AssetReconciliation,
    DiscoveredAsset,
)
from slcli.migration.assets.ownership import OwnershipCheckpoint, OwnershipLog
from slcli.migration.connection import MigrationConnection
from slcli.migration.workspaces import MappedWorkspace, WorkspaceMapping
from tests.unit.migration.users_test_helpers import prefect_results as _prefect_results

prefect_results = _prefect_results

MAPPING = WorkspaceMapping(
    workspaces=(
        MappedWorkspace(
            source_name="Lab",
            source_id="lab-id",
            destination_name="Target",
            destination_id="target-id",
        ),
    )
)
DESTINATION_ASSETS = [
    DestinationAsset(
        id="d2", serial_number="sn-2", model_name="M", vendor_name="V", workspace="other-id"
    ),
    DestinationAsset(
        id="d3",
        serial_number="sn-3",
        model_name="M",
        vendor_name="V",
        workspace="target-id",
        properties={
            SOURCE_ID: "a3",
            SOURCE_HOSTNAME: "source.example.com",
            MIGRATION_ID: "migration-1",
            STATUS: INCOMPLETE,
        },
    ),
]


class _FakeAssetClient:
    queries: List[List[str]] = []

    def __init__(self, connection: MigrationConnection) -> None:
        assert connection.profile_name == "destination"

    def query_by_serial_numbers(self, serial_numbers: Iterable[str]) -> List[DestinationAsset]:
        serials = sorted(serial_numbers)
        self.queries.append(serials)
        return [asset for asset in DESTINATION_ASSETS if asset.serial_number in serials]


def _planned(asset_id: str, serial_number: str, **fields: object) -> DiscoveredAsset:
    return DiscoveredAsset.model_validate(
        {
            "id": asset_id,
            "workspace": "Lab",
            "decision": "include",
            "destination_workspace": "Target",
            "serial_number": serial_number,
            "model_name": "M",
            "vendor_name": "V",
            **fields,
        }
    )


@flow
def _migrate_assets(discovery: AssetDiscovery, ownership_directory: Path) -> AssetMigration:
    return migration_task.migrate_assets_task(
        "migration-1", "destination", MAPPING, discovery, 1, ownership_directory
    )


def test_migration_reconciles_each_batch_against_the_destination(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, prefect_results: None
) -> None:
    """Each batch is reconciled with this migration's checkpoints and source hostname."""
    monkeypatch.setattr(
        migration_task,
        "resolve_migration_connection",
        lambda profile: MigrationConnection(profile, f"https://{profile}.example.com", {}),
    )
    monkeypatch.setattr(migration_task, "AssetClient", _FakeAssetClient)
    _FakeAssetClient.queries = []
    OwnershipLog(tmp_path, 0).record(OwnershipCheckpoint(source_id="a3", kind="create"))
    discovery = AssetDiscovery(
        assets=(
            _planned("a1", "sn-1"),
            _planned("a2", "sn-2"),
            _planned("a3", "sn-3"),
            _planned("a4", "sn-4", decision="exclude"),
        )
    )

    migration = _migrate_assets(discovery, tmp_path)

    assert sorted(_FakeAssetClient.queries) == [["sn-1"], ["sn-2"], ["sn-3"]]
    assert sorted(migration.reconciliations, key=lambda r: r.source_id) == [
        AssetReconciliation(source_id="a1", decision="create"),
        AssetReconciliation(
            source_id="a2",
            decision="accepted-existing",
            destination_id="d2",
            expected_workspace="Target",
        ),
        AssetReconciliation(source_id="a3", decision="recreate", destination_id="d3"),
    ]


def test_migration_reuses_completed_batches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, prefect_results: None
) -> None:
    """A resumed run reuses each completed batch without querying the destination."""
    monkeypatch.setattr(
        migration_task,
        "resolve_migration_connection",
        lambda profile: MigrationConnection(profile, f"https://{profile}.example.com", {}),
    )
    monkeypatch.setattr(migration_task, "AssetClient", _FakeAssetClient)
    _FakeAssetClient.queries = []
    discovery = AssetDiscovery(assets=(_planned("a1", "sn-1"), _planned("a2", "sn-2")))
    first = _migrate_assets(discovery, tmp_path)
    OwnershipLog(tmp_path, 0).record(OwnershipCheckpoint(source_id="a1", kind="create"))

    resumed = _migrate_assets(discovery, tmp_path)

    assert resumed == first
    assert sorted(_FakeAssetClient.queries) == [["sn-1"], ["sn-2"]]


class _FailingAssetClient(_FakeAssetClient):
    def query_by_serial_numbers(self, serial_numbers: Iterable[str]) -> List[DestinationAsset]:
        if "sn-2" in serial_numbers:
            raise RuntimeError("query failed")
        return super().query_by_serial_numbers(serial_numbers)


def test_migration_records_batches_that_fail_and_reconciles_the_rest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, prefect_results: None
) -> None:
    """A failed batch lists its assets and error type while other batches are reconciled."""
    monkeypatch.setattr(
        migration_task,
        "resolve_migration_connection",
        lambda profile: MigrationConnection(profile, f"https://{profile}.example.com", {}),
    )
    monkeypatch.setattr(migration_task, "AssetClient", _FailingAssetClient)
    discovery = AssetDiscovery(assets=(_planned("a1", "sn-1"), _planned("a2", "sn-2")))

    migration = _migrate_assets(discovery, tmp_path)

    assert migration.reconciliations == (AssetReconciliation(source_id="a1", decision="create"),)
    assert migration.failures == (
        AssetBatchFailure(batch=1, source_ids=("a2",), error_type="RuntimeError"),
    )
