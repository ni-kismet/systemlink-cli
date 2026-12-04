"""Tests for the persisted Asset Service planning task."""

from typing import Sequence, Set

import pytest

from slcli.migration.assets.models import AssetDiscovery, AssetLocation, DiscoveredAsset
from slcli.migration.assets.planning_task import plan_assets_task
from slcli.migration.system_client import System


class _FakeSystemClient:
    def __init__(self, profile: str) -> None:
        assert profile == "destination"

    def query_systems(self) -> list[System]:
        return [System(id="minion-1", workspace="destination-workspace")]


class _FakeFilesClient:
    queries: list[tuple[str, ...]] = []

    def __init__(self, profile: str) -> None:
        assert profile == "source"

    def query_existing_ids(self, ids: Sequence[str]) -> Set[str]:
        self.queries.append(tuple(ids))
        return {"file-2"}


@pytest.fixture
def profiles(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace each profile's connection with its name and record resolved profiles."""
    resolved: list[str] = []

    def resolve(profile: str) -> str:
        resolved.append(profile)
        return profile

    _FakeFilesClient.queries = []
    task = "slcli.migration.assets.planning_task"
    monkeypatch.setattr(f"{task}.resolve_migration_connection", resolve)
    monkeypatch.setattr(f"{task}.SystemClient", _FakeSystemClient)
    monkeypatch.setattr(f"{task}.FilesClient", _FakeFilesClient)
    return resolved


def test_plans_assets_against_destination_systems_and_file_map(profiles: list[str]) -> None:
    """The source is queried only for unmapped files, to record why each is unmapped."""
    discovery = AssetDiscovery(
        assets=(
            DiscoveredAsset(
                id="asset-1",
                workspace="Source",
                location=AssetLocation(minion_id="minion-1"),
                file_ids=("file-1", "file-2", "file-3"),
            ),
            DiscoveredAsset(
                id="asset-2", workspace="Source", location=AssetLocation(minion_id="minion-2")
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
        {"file-1": "destination-file-1"},
    )

    assert profiles == ["source", "destination"]
    assert _FakeFilesClient.queries == [("file-2", "file-3")]
    assert plan.out_of_scope_count == 1
    assert [
        (
            asset.id,
            asset.decision,
            asset.destination_workspace,
            asset.missing_destination_system,
            [(link.file_id, link.cause) for link in asset.unmapped_file_links],
        )
        for asset in plan.assets
    ] == [
        (
            "asset-1",
            "include",
            "Destination",
            False,
            [("file-2", "workspace-not-selected"), ("file-3", "source-file-missing")],
        ),
        ("asset-2", "include", "Destination", True, []),
    ]


def test_skips_the_source_query_for_mapped_files(profiles: list[str]) -> None:
    """Planning without unmapped file links uses only the destination."""
    discovery = AssetDiscovery(
        assets=(DiscoveredAsset(id="asset-1", workspace="Source", file_ids=("file-1",)),)
    )

    plan_assets_task.fn(
        "migration-id",
        "source",
        "destination",
        discovery,
        {"Source": "Destination"},
        {"file-1": "destination-file-1"},
    )

    assert profiles == ["destination"]
    assert _FakeFilesClient.queries == []
