"""Tests for the persisted Asset Service discovery task."""

import pytest

from slcli.migration.assets.client import SourceAsset
from slcli.migration.assets.discovery_task import discover_assets_task
from slcli.migration.system_client import System
from slcli.migration.workspace_client import Workspace
from slcli.migration.workspaces import DiscoveredWorkspaces


class _FakeAssetClient:
    def query_assets(self) -> list[SourceAsset]:
        return [
            SourceAsset.model_validate({"id": "asset-1", "location": {"minionId": "minion-1"}}),
            SourceAsset.model_validate({"id": "asset-2", "location": {"minionId": "minion-2"}}),
        ]


class _FakeSystemClient:
    def query_systems(self) -> list[System]:
        return [
            System(id="minion-1", workspace="source-workspace"),
            System(id="minion-2", workspace="other-workspace"),
        ]


def test_discovers_assets_in_selected_workspaces_from_the_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The task queries only the source and leaves every asset unplanned.

    A system in an enabled but unselected workspace keeps that workspace, so its
    assets are out of scope rather than falling back to a selected Default.
    """
    profiles: list[str] = []

    def resolve(profile: str) -> object:
        profiles.append(profile)
        return object()

    monkeypatch.setattr(
        "slcli.migration.assets.discovery_task.resolve_migration_connection", resolve
    )
    monkeypatch.setattr(
        "slcli.migration.assets.discovery_task.AssetClient", lambda connection: _FakeAssetClient()
    )
    monkeypatch.setattr(
        "slcli.migration.assets.discovery_task.SystemClient", lambda connection: _FakeSystemClient()
    )
    workspaces = DiscoveredWorkspaces(
        source={
            "Default": Workspace(id="default-workspace", name="Default"),
            "Other": Workspace(id="other-workspace", name="Other"),
            "Source": Workspace(id="source-workspace", name="Source"),
        },
        selected=("Default", "Source"),
    )

    discovery = discover_assets_task.fn("migration-id", "source", workspaces)

    assert profiles == ["source"]
    assert [asset.id for asset in discovery.assets] == ["asset-1"]
    assert discovery.out_of_scope_count == 1
    asset = discovery.assets[0]
    assert (asset.workspace, asset.destination_workspace, asset.decision) == (
        "Source",
        None,
        None,
    )


def test_skips_the_system_query_for_assets_with_workspaces(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Assets with their own workspace need no system lookup."""

    class _AssetsWithWorkspace:
        def query_assets(self) -> list[SourceAsset]:
            return [SourceAsset.model_validate({"id": "asset-1", "workspace": "source-workspace"})]

    def no_systems(connection: object) -> None:
        raise AssertionError("systems were queried")

    task = "slcli.migration.assets.discovery_task"
    monkeypatch.setattr(f"{task}.resolve_migration_connection", lambda profile: object())
    monkeypatch.setattr(f"{task}.AssetClient", lambda connection: _AssetsWithWorkspace())
    monkeypatch.setattr(f"{task}.SystemClient", no_systems)
    workspaces = DiscoveredWorkspaces(
        source={"Source": Workspace(id="source-workspace", name="Source")}, selected=("Source",)
    )

    discovery = discover_assets_task.fn("migration-id", "source", workspaces)

    assert [(asset.id, asset.workspace) for asset in discovery.assets] == [("asset-1", "Source")]
