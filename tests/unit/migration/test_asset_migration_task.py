"""Tests for the Prefect tasks that migrate planned assets."""

from typing import Iterable, List, Optional

import pytest
from prefect import flow

from slcli.migration.annotations import (
    COMPLETE,
    INCOMPLETE,
    MIGRATION_ID,
    SOURCE_ID,
    STATUS,
)
from slcli.migration.assets import migration_task
from slcli.migration.assets.client import DestinationAsset
from slcli.migration.assets.models import (
    AssetBatchFailure,
    AssetBatchReconciliation,
    AssetDiscovery,
    AssetMigration,
    DiscoveredAsset,
    MigratedAsset,
)
from slcli.migration.connection import MigrationConnection
from tests.unit.migration.users_test_helpers import prefect_results as _prefect_results

prefect_results = _prefect_results
pytestmark = pytest.mark.usefixtures("prefect_results")


def _migrated(source_id: str, serial_number: str, status: str) -> DestinationAsset:
    return DestinationAsset(
        id=f"d-{source_id}",
        serial_number=serial_number,
        properties={SOURCE_ID: source_id, MIGRATION_ID: "migration-1", STATUS: status},
    )


DESTINATION_ASSETS = [_migrated("a2", "sn-2", COMPLETE), _migrated("a3", "sn-3", INCOMPLETE)]


class _FakeDestination:
    """Destination assets found by serial number, recording each query."""

    def __init__(self) -> None:
        self.queries: List[List[str]] = []
        self.failing_serial_number: Optional[str] = None

    def query_by_serial_numbers(self, serial_numbers: Iterable[str]) -> List[DestinationAsset]:
        serials = sorted(serial_numbers)
        self.queries.append(serials)
        if self.failing_serial_number in serials:
            raise RuntimeError("query failed")
        return [asset for asset in DESTINATION_ASSETS if asset.serial_number in serials]


@pytest.fixture
def destination(monkeypatch: pytest.MonkeyPatch) -> _FakeDestination:
    fake = _FakeDestination()

    def client(connection: MigrationConnection) -> _FakeDestination:
        assert connection.profile_name == "destination"
        return fake

    monkeypatch.setattr(
        migration_task,
        "resolve_migration_connection",
        lambda profile: MigrationConnection(profile, f"https://{profile}.example.com", {}),
    )
    monkeypatch.setattr(migration_task, "AssetClient", client)
    return fake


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
def _migrate_assets(discovery: AssetDiscovery) -> AssetMigration:
    return migration_task.migrate_assets_task("migration-1", "destination", discovery, 1)


def test_migration_reconciles_each_batch_with_this_migrations_writes(
    destination: _FakeDestination,
) -> None:
    """Each batch of included assets finds what this migration wrote for it."""
    discovery = AssetDiscovery(
        assets=(
            _planned("a1", "sn-1"),
            _planned("a2", "sn-2"),
            _planned("a3", "sn-3"),
            _planned("a4", "sn-4", decision="exclude"),
        )
    )

    migration = _migrate_assets(discovery)

    assert sorted(destination.queries) == [["sn-1"], ["sn-2"], ["sn-3"]]
    assert migration.batches == (
        AssetBatchReconciliation(batch=0, to_migrate=("a1",)),
        AssetBatchReconciliation(
            batch=1, already_migrated=(MigratedAsset(source_id="a2", destination_id="d-a2"),)
        ),
        AssetBatchReconciliation(
            batch=2,
            to_migrate=("a3",),
            incomplete=(MigratedAsset(source_id="a3", destination_id="d-a3"),),
        ),
    )


def test_migration_reuses_completed_batches(destination: _FakeDestination) -> None:
    """A resumed run reuses each completed batch without querying the destination."""
    discovery = AssetDiscovery(assets=(_planned("a1", "sn-1"), _planned("a2", "sn-2")))
    first = _migrate_assets(discovery)

    resumed = _migrate_assets(discovery)

    assert resumed == first
    assert sorted(destination.queries) == [["sn-1"], ["sn-2"]]


def test_migration_records_batches_that_fail_and_reconciles_the_rest(
    destination: _FakeDestination,
) -> None:
    """A failed batch lists its assets and error type while other batches are reconciled."""
    destination.failing_serial_number = "sn-2"
    discovery = AssetDiscovery(assets=(_planned("a1", "sn-1"), _planned("a2", "sn-2")))

    migration = _migrate_assets(discovery)

    assert migration.batches == (AssetBatchReconciliation(batch=0, to_migrate=("a1",)),)
    assert migration.failures == (
        AssetBatchFailure(batch=1, source_ids=("a2",), error_type="RuntimeError"),
    )
