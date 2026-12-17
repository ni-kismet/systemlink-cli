"""Tests for the persisted Asset Service planning task."""

from typing import Iterable, Sequence, Set

import pytest

from slcli.migration.annotations import COMPLETE, MIGRATION_ID, SOURCE_HOSTNAME, SOURCE_ID, STATUS
from slcli.migration.assets.client import DestinationAsset
from slcli.migration.assets.models import AssetDiscovery, AssetLocation, DiscoveredAsset
from slcli.migration.assets.planning_task import plan_assets_task
from slcli.migration.connection import MigrationConnection
from slcli.migration.system_client import System


class _FakeSystemClient:
    def __init__(self, connection: MigrationConnection) -> None:
        assert connection.profile_name == "destination"

    def query_systems(self) -> list[System]:
        return [System(id="minion-1", workspace="destination-workspace")]


class _FakeFilesClient:
    queries: list[tuple[str, ...]] = []

    def __init__(self, connection: MigrationConnection) -> None:
        assert connection.profile_name == "source"

    def query_existing_ids(self, ids: Sequence[str]) -> Set[str]:
        self.queries.append(tuple(ids))
        return {"file-2"}


class _FakeAssetClient:
    def __init__(self, connection: MigrationConnection) -> None:
        assert connection.profile_name == "destination"

    def query_by_serial_numbers(self, serial_numbers: Iterable[str]) -> list[DestinationAsset]:
        assert set(serial_numbers) == {"sn-1", "sn-2"}
        return [
            DestinationAsset(
                id="d1",
                serial_number="sn-1",
                model_name="PXIe-6368",
                vendor_name="NI",
                workspace="other-id",
            ),
            DestinationAsset(
                id="d2",
                serial_number="sn-2",
                model_name="PXIe-6368",
                vendor_name="NI",
                properties={
                    SOURCE_ID: "asset-2",
                    SOURCE_HOSTNAME: "source.example.com",
                    MIGRATION_ID: "earlier-migration",
                    STATUS: COMPLETE,
                },
            ),
        ]


@pytest.fixture
def profiles(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace each profile's connection with a fake and record resolved profiles."""
    resolved: list[str] = []

    def resolve(profile: str) -> MigrationConnection:
        resolved.append(profile)
        return MigrationConnection(profile, f"https://{profile}.example.com", {})

    _FakeFilesClient.queries = []
    task = "slcli.migration.assets.planning_task"
    monkeypatch.setattr(f"{task}.resolve_migration_connection", resolve)
    monkeypatch.setattr(f"{task}.SystemClient", _FakeSystemClient)
    monkeypatch.setattr(f"{task}.FilesClient", _FakeFilesClient)
    monkeypatch.setattr(f"{task}.AssetClient", _FakeAssetClient)
    return resolved


def test_plans_assets_against_destination_systems_file_map_and_assets(
    profiles: list[str],
) -> None:
    """The source is queried only for unmapped files; the destination for existing assets."""
    discovery = AssetDiscovery(
        assets=(
            DiscoveredAsset(
                id="asset-1",
                workspace="Source",
                serial_number="sn-1",
                model_name="PXIe-6368",
                vendor_name="NI",
                location=AssetLocation(minion_id="minion-1"),
                file_ids=("file-1", "file-2", "file-3"),
            ),
            DiscoveredAsset(
                id="asset-2",
                workspace="Source",
                serial_number="sn-2",
                model_name="PXIe-6368",
                vendor_name="NI",
                location=AssetLocation(minion_id="minion-2"),
            ),
            DiscoveredAsset(
                id="asset-3",
                workspace="Source",
                serial_number="sn-2",
                model_name="PXIe-4081",
                vendor_name="NI",
                location=AssetLocation(minion_id="minion-2"),
            ),
        ),
        out_of_scope_count=1,
    )

    plan = plan_assets_task.fn(
        "migration-id",
        "source",
        "destination",
        discovery,
        {"Source": "Destination"},
        {"Source": "destination-id"},
        {"file-1": "destination-file-1"},
    )

    assert profiles == ["source", "destination"]
    assert _FakeFilesClient.queries == [("file-2", "file-3")]
    assert plan.out_of_scope_count == 1
    assert [asset.id for asset in plan.previously_migrated] == ["asset-2"]
    assert [
        (
            asset.id,
            asset.decision,
            asset.destination_workspace,
            asset.missing_destination_system,
            [(link.file_id, link.cause) for link in asset.unmapped_file_links],
            asset.existing_destination_id,
            asset.existing_in_other_workspace,
        )
        for asset in plan.assets
    ] == [
        (
            "asset-1",
            "include",
            "Destination",
            False,
            [("file-2", "workspace-not-selected"), ("file-3", "source-file-missing")],
            "d1",
            True,
        ),
        ("asset-3", "include", "Destination", True, [], None, False),
    ]
