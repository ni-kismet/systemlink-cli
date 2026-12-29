"""Tests for the Prefect tasks that migrate planned assets."""

from typing import Iterable, List, Sequence

import pytest
from prefect import flow

from slcli.migration.annotations import (
    COMPLETE,
    INCOMPLETE,
    MIGRATION_ID,
    SOURCE_HOSTNAME,
    SOURCE_ID,
    STATUS,
)
from slcli.migration.assets import migration_task
from slcli.migration.assets.client import DestinationAsset
from slcli.migration.assets.models import (
    AssetApplication,
    AssetBatchFailure,
    AssetBatchReconciliation,
    AssetDiscovery,
    AssetMigration,
    DiscoveredAsset,
    MigratedAsset,
)
from slcli.migration.assets.writer import (
    AssetCreate,
    AssetUpdate,
    CreateResult,
    DeleteResult,
    ItemFailure,
    UpdateResult,
)
from slcli.migration.connection import MigrationConnection
from slcli.migration.workspaces import MappedWorkspace, WorkspaceMapping
from tests.unit.migration.users_test_helpers import prefect_results as _prefect_results

prefect_results = _prefect_results
pytestmark = pytest.mark.usefixtures("prefect_results")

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
FILE_ID_MAP = {"f1": "d-f1", "unused": "d-unused"}


def _migrated(
    source_id: str, destination_id: str, serial_number: str, status: str
) -> DestinationAsset:
    return DestinationAsset(
        id=destination_id,
        serial_number=serial_number,
        model_name="M",
        vendor_name="V",
        workspace="target-id",
        properties={
            SOURCE_ID: source_id,
            SOURCE_HOSTNAME: "source.example.com",
            MIGRATION_ID: "migration-1",
            STATUS: status,
        },
    )


DESTINATION_ASSETS = [
    DestinationAsset(
        id="d2", serial_number="sn-2", model_name="M", vendor_name="V", workspace="other-id"
    ),
    _migrated("a3", "d3", "sn-3", INCOMPLETE),
    _migrated("a5", "d5", "sn-5", COMPLETE),
]


class _FakeAssetClient:
    queries: List[List[str]] = []

    def __init__(self, connection: MigrationConnection) -> None:
        assert connection.profile_name == "destination"

    def query_by_serial_numbers(self, serial_numbers: Iterable[str]) -> List[DestinationAsset]:
        serials = sorted(serial_numbers)
        self.queries.append(serials)
        return [asset for asset in DESTINATION_ASSETS if asset.serial_number in serials]


class _FakeAssetWriter:
    """Record the destination writes of every batch."""

    def __init__(self) -> None:
        self.created: List[AssetCreate] = []
        self.updates: List[AssetUpdate] = []
        self.deleted: List[str] = []
        self.failing_serial_number = ""
        self.fail_source_once = ""
        self.create_calls = 0

    def create_assets(self, assets: Sequence[AssetCreate]) -> CreateResult:
        self.create_calls += 1
        if any(asset.serial_number == self.failing_serial_number for asset in assets):
            raise ConnectionError("create failed")
        self.created.extend(assets)
        if self.fail_source_once in [asset.properties[SOURCE_ID] for asset in assets]:
            failed_source = self.fail_source_once
            self.fail_source_once = ""
            return CreateResult(
                created={
                    asset.properties[SOURCE_ID]: f"new-{asset.properties[SOURCE_ID]}"
                    for asset in assets
                    if asset.properties[SOURCE_ID] != failed_source
                },
                failed={failed_source: ItemFailure("Skyline.Invalid", "try again")},
            )
        return CreateResult(
            created={a.properties[SOURCE_ID]: f"new-{a.properties[SOURCE_ID]}" for a in assets}
        )

    def update_assets(self, updates: Sequence[AssetUpdate]) -> UpdateResult:
        self.updates.extend(updates)
        return UpdateResult(updated={update.id for update in updates})

    def delete_assets(self, ids: Sequence[str]) -> DeleteResult:
        self.deleted.extend(ids)
        return DeleteResult(deleted=set(ids))


@pytest.fixture
def writer(monkeypatch: pytest.MonkeyPatch) -> _FakeAssetWriter:
    """Replace the destination clients with in-memory fakes and return the writer."""
    fake = _FakeAssetWriter()
    monkeypatch.setattr(
        migration_task,
        "resolve_migration_connection",
        lambda profile: MigrationConnection(profile, f"https://{profile}.example.com", {}),
    )
    monkeypatch.setattr(migration_task, "AssetClient", _FakeAssetClient)
    monkeypatch.setattr(migration_task, "AssetWriter", lambda connection: fake)
    _FakeAssetClient.queries = []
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
    return migration_task.migrate_assets_task(
        "migration-1", "source", "destination", MAPPING, discovery, FILE_ID_MAP, 1
    )


def test_migration_reconciles_and_applies_each_batch(writer: _FakeAssetWriter) -> None:
    """Each batch is reconciled with this migration's writes, then applied."""
    discovery = AssetDiscovery(
        assets=(
            _planned("a1", "sn-1", file_ids=["f1", "missing"]),
            _planned("a2", "sn-2", existing_destination_id="d2", existing_in_other_workspace=True),
            _planned("a3", "sn-3"),
            _planned("a4", "sn-4", decision="exclude"),
            _planned("a5", "sn-5"),
        )
    )

    migration = _migrate_assets(discovery)

    assert sorted(_FakeAssetClient.queries) == [["sn-1"], ["sn-2"], ["sn-3"], ["sn-5"]]
    assert migration.batches == (
        AssetBatchReconciliation(batch=0, to_migrate=("a1",)),
        AssetBatchReconciliation(batch=1, to_migrate=("a2",)),
        AssetBatchReconciliation(
            batch=2,
            to_migrate=("a3",),
            incomplete=(MigratedAsset(source_id="a3", destination_id="d3"),),
        ),
        AssetBatchReconciliation(
            batch=3, already_migrated=(MigratedAsset(source_id="a5", destination_id="d5"),)
        ),
    )
    assert migration.applications == (
        AssetApplication(source_id="a1", action="created", destination_id="new-a1"),
        AssetApplication(source_id="a2", action="accepted-existing", destination_id="d2"),
        AssetApplication(source_id="a3", action="recreated", destination_id="new-a3"),
    )
    assert writer.deleted == ["d3"]
    assert sorted(
        (
            asset.properties[SOURCE_ID],
            asset.workspace,
            asset.file_ids,
            asset.properties[SOURCE_HOSTNAME],
        )
        for asset in writer.created
    ) == [
        ("a1", "target-id", ["d-f1"], "source.example.com"),
        ("a3", "target-id", None, "source.example.com"),
    ]
    assert [update.id for update in writer.updates] == ["d2"]


def test_migration_reuses_completed_batches(writer: _FakeAssetWriter) -> None:
    """A resumed run reuses each completed batch without querying or writing again."""
    discovery = AssetDiscovery(assets=(_planned("a1", "sn-1"), _planned("a5", "sn-5")))
    first = _migrate_assets(discovery)

    resumed = _migrate_assets(discovery)

    assert resumed == first
    assert sorted(_FakeAssetClient.queries) == [["sn-1"], ["sn-5"]]
    assert [a.properties[SOURCE_ID] for a in writer.created] == ["a1"]


class _FailingAssetClient(_FakeAssetClient):
    def query_by_serial_numbers(self, serial_numbers: Iterable[str]) -> List[DestinationAsset]:
        if "sn-2" in serial_numbers:
            raise RuntimeError("query failed")
        return super().query_by_serial_numbers(serial_numbers)


def test_migration_records_batches_that_fail_to_reconcile_and_applies_the_rest(
    monkeypatch: pytest.MonkeyPatch, writer: _FakeAssetWriter
) -> None:
    """A failed batch lists its assets and error type while other batches are applied."""
    monkeypatch.setattr(migration_task, "AssetClient", _FailingAssetClient)
    discovery = AssetDiscovery(assets=(_planned("a1", "sn-1"), _planned("a2", "sn-2")))

    migration = _migrate_assets(discovery)

    assert migration.batches == (AssetBatchReconciliation(batch=0, to_migrate=("a1",)),)
    assert migration.applications == (
        AssetApplication(source_id="a1", action="created", destination_id="new-a1"),
    )
    assert migration.failures == (
        AssetBatchFailure(batch=1, source_ids=("a2",), error_type="RuntimeError"),
    )


def test_migration_records_batches_whose_destination_writes_fail_without_blocking_others(
    writer: _FakeAssetWriter,
) -> None:
    """A write request that raises fails only its batch."""
    writer.failing_serial_number = "sn-1"
    discovery = AssetDiscovery(assets=(_planned("a1", "sn-1"), _planned("a4", "sn-4")))

    migration = _migrate_assets(discovery)

    assert migration.applications == (
        AssetApplication(source_id="a4", action="created", destination_id="new-a4"),
    )
    assert migration.failures == (
        AssetBatchFailure(batch=0, source_ids=("a1",), error_type="ConnectionError"),
    )


def test_partial_asset_failure_is_not_cached_and_is_reconciled_on_resume(
    writer: _FakeAssetWriter,
) -> None:
    """A partial item failure keeps its batch retryable; other batches remain independent."""
    writer.fail_source_once = "a1"
    discovery = AssetDiscovery(assets=(_planned("a1", "sn-1"),))

    failed = _migrate_assets(discovery)
    resumed = _migrate_assets(discovery)

    assert failed.applications == (
        AssetApplication(source_id="a1", action="failed", reason="Skyline.Invalid: try again"),
    )
    assert failed.failures == (
        AssetBatchFailure(batch=0, source_ids=("a1",), error_type="RetryableAssetBatchError"),
    )
    assert resumed.applications == (
        AssetApplication(source_id="a1", action="created", destination_id="new-a1"),
    )
    assert resumed.failures == ()
    assert writer.create_calls == 2


def test_migration_rejects_a_readonly_destination_before_scheduling_batches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A read-only profile cannot reach asset deletion, annotation, or creation."""
    monkeypatch.setattr(
        migration_task,
        "resolve_migration_connection",
        lambda profile: MigrationConnection(
            profile,
            f"https://{profile}.example.com",
            {},
            readonly=profile == "destination",
        ),
    )

    with pytest.raises(ValueError, match="destination.*readonly"):
        _migrate_assets(AssetDiscovery(assets=(_planned("a1", "sn-1"),)))


@pytest.mark.parametrize(
    "reason",
    [
        "Skyline.AlreadyExists: taken",
        "CreateAssetsAlreadyExistingAsset: Unable to create asset, because the asset already "
        "exists on the server with id d1.",
    ],
)
def test_conflicts_naming_an_existing_asset_are_retryable(reason: str) -> None:
    """An in-use identification keeps its batch out of the cache."""
    application = AssetApplication(source_id="a1", action="conflict", reason=reason)

    assert migration_task._is_retryable(application)


def test_other_conflicts_are_not_retryable() -> None:
    """A conflict with the destination's own state is final for this plan."""
    application = AssetApplication(source_id="a1", action="conflict", reason="changed")

    assert not migration_task._is_retryable(application)
