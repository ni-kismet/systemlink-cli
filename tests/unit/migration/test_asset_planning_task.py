"""Tests for the persisted Asset Service planning task."""

import pytest

from slcli.migration.assets.models import AssetDiscovery, AssetLocation, DiscoveredAsset
from slcli.migration.assets.planning_task import plan_assets_task
from slcli.migration.system_client import System
from slcli.migration.workspaces import MappedWorkspace, WorkspaceMapping


class _FakeSystemClient:
    def query_systems(self) -> list[System]:
        return [System(id="minion-1", workspace="destination-workspace")]


def test_plans_assets_against_destination_systems_and_file_map(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The task queries only the destination and records links missing from the file map."""
    profiles: list[str] = []

    def resolve(profile: str) -> object:
        profiles.append(profile)
        return object()

    monkeypatch.setattr(
        "slcli.migration.assets.planning_task.resolve_migration_connection", resolve
    )
    monkeypatch.setattr(
        "slcli.migration.assets.planning_task.SystemClient", lambda connection: _FakeSystemClient()
    )
    discovery = AssetDiscovery(
        assets=(
            DiscoveredAsset(
                id="asset-1",
                workspace="Source",
                location=AssetLocation(minion_id="minion-1"),
                file_ids=("file-1", "file-2"),
            ),
            DiscoveredAsset(
                id="asset-2", workspace="Source", location=AssetLocation(minion_id="minion-2")
            ),
        ),
        out_of_scope_count=1,
    )
    mapping = WorkspaceMapping(
        workspaces=(
            MappedWorkspace(
                source_name="Source",
                source_id="source-workspace",
                destination_name="Destination",
                destination_id="destination-workspace",
            ),
        )
    )

    plan = plan_assets_task.fn(
        "migration-id", "destination", discovery, mapping, {"file-1": "destination-file-1"}
    )

    assert profiles == ["destination"]
    assert plan.out_of_scope_count == 1
    assert [
        (
            asset.id,
            asset.decision,
            asset.destination_workspace,
            asset.missing_destination_system,
            [link.file_id for link in asset.unmapped_file_links],
        )
        for asset in plan.assets
    ] == [
        ("asset-1", "include", "Destination", False, ["file-2"]),
        ("asset-2", "include", "Destination", True, []),
    ]
