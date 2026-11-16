"""Tests for the persisted Asset Service discovery task."""

import pytest

from slcli.migration.assets.client import SourceAsset
from slcli.migration.assets.discovery_task import discover_assets_task
from slcli.migration.system_client import System
from slcli.migration.workspace_client import Workspace
from slcli.migration.workspaces import DiscoveredWorkspaces, MappedWorkspace, WorkspaceMapping


class _FakeAssetClient:
    def query_assets(self) -> list[SourceAsset]:
        return [
            SourceAsset.model_validate(
                {
                    "id": "asset-1",
                    "fileIds": ["file-1", "file-2"],
                    "location": {"minionId": "minion-1"},
                }
            ),
            SourceAsset.model_validate({"id": "asset-2", "location": {"minionId": "minion-2"}}),
        ]


class _FakeSystemClient:
    def __init__(self, systems: list[System]) -> None:
        self._systems = systems

    def query_systems(self) -> list[System]:
        return self._systems


def test_discovers_assets_with_resolved_workspace_and_destination_systems(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The task resolves each profile and records file links missing from the file map.

    A system in an enabled but unselected workspace keeps that workspace, so its
    assets are out of scope rather than falling back to a selected Default.
    """
    source_connection = object()
    destination_connection = object()
    connections = {"source": source_connection, "destination": destination_connection}
    monkeypatch.setattr(
        "slcli.migration.assets.discovery_task.resolve_migration_connection",
        lambda profile: connections[profile],
    )
    monkeypatch.setattr(
        "slcli.migration.assets.discovery_task.AssetClient", lambda connection: _FakeAssetClient()
    )
    monkeypatch.setattr(
        "slcli.migration.assets.discovery_task.SystemClient",
        lambda connection: _FakeSystemClient(
            [
                System(id="minion-1", workspace="source-workspace"),
                System(id="minion-2", workspace="other-workspace"),
            ]
            if connection is source_connection
            else [System(id="minion-1", workspace="destination-workspace")]
        ),
    )
    workspaces = DiscoveredWorkspaces(
        source={
            "Default": Workspace(id="default-workspace", name="Default"),
            "Other": Workspace(id="other-workspace", name="Other"),
            "Source": Workspace(id="source-workspace", name="Source"),
        },
        selected=("Default", "Source"),
    )
    mapping = WorkspaceMapping(
        workspaces=(
            MappedWorkspace(
                source_name="Default",
                source_id="default-workspace",
                destination_name="Default",
                destination_id="destination-default-workspace",
            ),
            MappedWorkspace(
                source_name="Source",
                source_id="source-workspace",
                destination_name="Destination",
                destination_id="destination-workspace",
            ),
        )
    )

    discovery = discover_assets_task.fn(
        "migration-id",
        "source",
        "destination",
        workspaces,
        mapping,
        {"file-1": "destination-file-1"},
    )

    assert [asset.id for asset in discovery.assets] == ["asset-1"]
    assert discovery.out_of_scope_count == 1
    asset = discovery.assets[0]
    assert (asset.workspace, asset.destination_workspace) == ("Source", "Destination")
    assert asset.decision == "include"
    assert asset.missing_destination_system is False
    assert [link.file_id for link in asset.unmapped_file_links] == ["file-2"]
