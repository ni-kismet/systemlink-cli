"""Tests for the migration flow composition."""

from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import MagicMock

import pytest

from slcli.migration.assets.models import AssetDiscovery
from slcli.migration.files.models import FileDiscovery, FileTransfer
from slcli.migration.flows.migrate import MigrationOutcome, migrate_flow
from slcli.migration.state import MigrationDiscovery
from slcli.migration.testmonitor.models import TestMonitorDiscovery, TestMonitorMigration
from slcli.migration.workspace_client import Workspace
from slcli.migration.workspaces import DiscoveredWorkspaces, MappedWorkspace, WorkspaceMapping


class _Completed:
    def __init__(self, value: Any) -> None:
        self._value = value
        self.state = MagicMock()
        self.state.is_completed.return_value = True

    def wait(self) -> None:
        pass

    def result(self) -> Any:
        return self._value


class _FakeTask:
    def __init__(self, value: Any) -> None:
        self._value = value
        self.calls: List[Tuple[Any, ...]] = []

    def submit(self, *args: Any) -> _Completed:
        self.calls.append(args)
        return _Completed(self._value)


def test_plans_assets_after_synchronizing_workspaces(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Asset planning receives the saved asset discovery, resolved mapping, and file ID map."""
    discovered = DiscoveredWorkspaces(
        source={"Source": Workspace(id="source-id", name="Source")}, selected=("Source",)
    )
    discovered_assets = AssetDiscovery(out_of_scope_count=1)
    discovery = MigrationDiscovery(
        workspaces=discovered,
        files=FileDiscovery(source_to_destination_id_map={"file-1": "destination-file-1"}),
        test_monitor=TestMonitorDiscovery(),
        assets=discovered_assets,
    )
    mapping = WorkspaceMapping(
        workspaces=(
            MappedWorkspace(
                source_name="Source",
                source_id="source-id",
                destination_name="Destination",
                destination_id="destination-id",
            ),
        )
    )
    assets = AssetDiscovery()

    def synchronize_workspaces_task(
        migration_id: str,
        destination_profile: str,
        task_discovered: DiscoveredWorkspaces,
        workspace_mappings: Optional[Dict[str, str]],
    ) -> WorkspaceMapping:
        assert (migration_id, destination_profile, task_discovered, workspace_mappings) == (
            "migration-id",
            "destination",
            discovered,
            {"Source": "Destination"},
        )
        return mapping

    assets_task = _FakeTask(assets)
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.synchronize_workspaces_task", synchronize_workspaces_task
    )
    monkeypatch.setattr("slcli.migration.flows.migrate.select_users_task", lambda *_: None)
    monkeypatch.setattr("slcli.migration.flows.migrate.migrate_users_task", _FakeTask(None))
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.transfer_files_task", _FakeTask(FileTransfer())
    )
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.migrate_test_monitor_task",
        _FakeTask(TestMonitorMigration()),
    )
    monkeypatch.setattr("slcli.migration.flows.migrate.plan_assets_task", assets_task)

    outcome = migrate_flow.fn(
        "migration-id", "source", "destination", {"Source": "Destination"}, 10, 10, discovery
    )

    assert assets_task.calls == [
        (
            "migration-id",
            "destination",
            discovered_assets,
            mapping,
            {"file-1": "destination-file-1"},
        ),
    ]
    assert outcome == MigrationOutcome(
        mapping=mapping,
        discovery=discovery,
        test_monitor=TestMonitorMigration(),
        files=FileTransfer(),
        assets=assets,
    )
