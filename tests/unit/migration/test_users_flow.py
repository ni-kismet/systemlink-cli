"""Tests for user migration flow orchestration."""

from pathlib import Path
from types import SimpleNamespace
from typing import List
from unittest.mock import MagicMock

import click
import pytest

from slcli.migration.assets.models import AssetDiscovery, AssetMigration
from slcli.migration.auth.report import MigrationPermissionReport, PermissionRequirement
from slcli.migration.connection import MigrationConnection
from slcli.migration.feeds.models import FeedDiscovery
from slcli.migration.files.models import FileDiscovery, FileTransfer
from slcli.migration.flows.migrate import migrate_flow as migration_flow
from slcli.migration.flows.migrate import read_plan_discovery
from slcli.migration.state import MigrationDiscovery, MigrationPlan, create_migration_run
from slcli.migration.testmonitor.models import TestMonitorDiscovery, TestMonitorMigration
from slcli.migration.users.models import UserMigrationSelections, UserToMigrate
from slcli.migration.workspace_client import Workspace
from slcli.migration.workspaces import DiscoveredWorkspaces, WorkspaceMapping, discover_workspaces
from tests.migration_servers import SERVERS
from tests.unit.migration.users_test_helpers import (
    FakeClient,
    make_mapping,
    make_policies,
    make_source_user,
    patch_clients,
)
from tests.unit.migration.users_test_helpers import prefect_results as _prefect_results

prefect_results = _prefect_results


def test_flow_reviews_users_after_workspace_synchronization(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Workspace synchronization and review finish before any tasks are submitted."""
    events: List[str] = []
    discovery = MigrationDiscovery(
        workspaces=DiscoveredWorkspaces(),
        files=FileDiscovery(),
        test_monitor=TestMonitorDiscovery(),
        feeds=FeedDiscovery(),
        assets=AssetDiscovery(),
    )
    monkeypatch.setattr("slcli.migration.flows.migrate.read_plan_discovery", lambda *_: discovery)
    migration = TestMonitorMigration()
    future = MagicMock()
    future.result.return_value = migration
    file_future = MagicMock()
    file_future.result.return_value = FileTransfer()
    users_future = MagicMock()

    def synchronize(*_args: object) -> WorkspaceMapping:
        events.append("workspaces")
        return WorkspaceMapping()

    def review_users(*_args: object) -> UserMigrationSelections:
        events.append("review")
        assert capsys.readouterr().out == (
            "Creating missing destination workspaces...\n" "Reviewing users...\n"
        )
        return UserMigrationSelections(users=[])

    class _UsersTask:
        def submit(self, *_args: object) -> MagicMock:
            events.append("users")
            return users_future

    class _TestMonitorTask:
        def submit(self, *_args: object, **_kwargs: object) -> MagicMock:
            events.append("test monitor")
            return future

    class _FileTransferTask:
        def submit(self, *_args: object, **_kwargs: object) -> MagicMock:
            events.append("files")
            return file_future

    class _AssetTask:
        def submit(self, *_args: object) -> MagicMock:
            events.append("assets")
            return asset_future

    asset_future = MagicMock()
    asset_future.result.return_value = AssetMigration()
    monkeypatch.setattr("slcli.migration.flows.migrate.synchronize_workspaces_task", synchronize)
    monkeypatch.setattr("slcli.migration.flows.migrate.select_users_task", review_users)
    monkeypatch.setattr("slcli.migration.flows.migrate.migrate_users_task", _UsersTask())
    monkeypatch.setattr("slcli.migration.flows.migrate.transfer_files_task", _FileTransferTask())
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.migrate_test_monitor_task",
        _TestMonitorTask(),
    )
    monkeypatch.setattr("slcli.migration.flows.migrate.migrate_assets_task", _AssetTask())

    outcome = migration_flow.fn("migration", "source", "destination", None, 10, 10, "run", 10)

    assert events == ["workspaces", "review", "users", "files", "test monitor", "assets"]
    users_future.result.assert_called_once()
    assert outcome.test_monitor == migration
    captured = capsys.readouterr()
    assert captured.out.startswith("Migrating resources...\nFile transfer:\n")
    assert captured.err == ""


def test_flow_does_not_start_migrations_if_review_aborts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An aborted review leaves all three migrations unstarted."""
    synchronize = MagicMock(return_value=make_mapping())
    monkeypatch.setattr("slcli.migration.flows.migrate.synchronize_workspaces_task", synchronize)
    review = MagicMock(side_effect=click.Abort())
    users, files, test_monitor, assets = MagicMock(), MagicMock(), MagicMock(), MagicMock()
    monkeypatch.setattr("slcli.migration.flows.migrate.select_users_task", review)
    monkeypatch.setattr("slcli.migration.flows.migrate.migrate_users_task", users)
    monkeypatch.setattr("slcli.migration.flows.migrate.transfer_files_task", files)
    monkeypatch.setattr("slcli.migration.flows.migrate.migrate_test_monitor_task", test_monitor)
    monkeypatch.setattr("slcli.migration.flows.migrate.migrate_assets_task", assets)
    discovery = MigrationDiscovery(
        workspaces=DiscoveredWorkspaces(),
        files=FileDiscovery(),
        test_monitor=TestMonitorDiscovery(),
        feeds=FeedDiscovery(),
        assets=AssetDiscovery(),
    )
    monkeypatch.setattr("slcli.migration.flows.migrate.read_plan_discovery", lambda *_: discovery)

    with pytest.raises(click.Abort):
        migration_flow.fn("migration", "source", "destination", None, 10, 10, "run", 10)

    users.submit.assert_not_called()
    synchronize.assert_called_once()
    files.submit.assert_not_called()
    test_monitor.submit.assert_not_called()
    assets.submit.assert_not_called()


def test_missing_selected_user_permission_stops_after_workspace_synchronization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A selected user's missing grant stops resource migrations after synchronization."""
    plan_workspace = make_mapping().workspaces[0]
    review = UserMigrationSelections(
        users=[UserToMigrate(user=make_source_user(), workspaces=(plan_workspace,))]
    )
    missing = PermissionRequirement(
        "destination",
        "https://destination",
        "Lab1",
        "destination-lab1",
        "auth-mapping:Create",
        "user-id",
    )
    monkeypatch.setattr("slcli.migration.flows.migrate.select_users_task", lambda *_args: review)
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.resolve_migration_connection",
        lambda profile: MigrationConnection(profile, f"https://{profile}", {}),
    )
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.check_permissions_needed_for_user_migration",
        lambda *_args: MigrationPermissionReport(missing=(missing,)),
    )
    synchronize = MagicMock(return_value=make_mapping())
    monkeypatch.setattr("slcli.migration.flows.migrate.synchronize_workspaces_task", synchronize)
    users, files, test_monitor = MagicMock(), MagicMock(), MagicMock()
    monkeypatch.setattr("slcli.migration.flows.migrate.migrate_users_task", users)
    monkeypatch.setattr("slcli.migration.flows.migrate.transfer_files_task", files)
    monkeypatch.setattr("slcli.migration.flows.migrate.migrate_test_monitor_task", test_monitor)
    discovery = MigrationDiscovery(
        workspaces=DiscoveredWorkspaces(),
        files=FileDiscovery(),
        test_monitor=TestMonitorDiscovery(),
        feeds=FeedDiscovery(),
        assets=AssetDiscovery(),
    )
    monkeypatch.setattr("slcli.migration.flows.migrate.read_plan_discovery", lambda *_: discovery)

    with pytest.raises(click.ClickException, match="required permissions are missing"):
        migration_flow.fn("migration", "source", "destination", None, 10, 10, "run", 10)

    synchronize.assert_called_once()
    users.submit.assert_not_called()
    files.submit.assert_not_called()
    test_monitor.submit.assert_not_called()


def test_resume_after_missing_user_permissions_reuses_workspaces_and_review(
    monkeypatch: pytest.MonkeyPatch, prefect_results: None
) -> None:
    """A permission failure leaves workspaces in place and preserves the user review."""
    source = FakeClient([make_source_user()], make_policies())
    destination = FakeClient([])
    patch_clients(monkeypatch, source, destination, ["source-user"])
    created: List[str] = []
    existing: List[Workspace] = []

    class WorkspaceClient:
        def __init__(self, _connection: MigrationConnection) -> None:
            pass

        def find_workspaces(self, names: object) -> List[Workspace]:
            return existing

        def create_workspace(self, name: str) -> Workspace:
            created.append(name)
            workspace = Workspace(id=f"destination-{name}", name=name)
            existing.append(workspace)
            return workspace

    monkeypatch.setattr("slcli.migration.workspace_task.WorkspaceClient", WorkspaceClient)
    monkeypatch.setattr(
        "slcli.migration.workspace_task.resolve_migration_connection",
        lambda profile: MigrationConnection(profile, f"https://{profile}", {}),
    )
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.resolve_migration_connection",
        lambda profile: MigrationConnection(profile, f"https://{profile}", {}),
    )
    missing = PermissionRequirement(
        "destination",
        "https://destination",
        "Lab1",
        "destination-Lab1",
        "auth-mapping:Create",
        "user-id",
    )
    check = MagicMock(
        side_effect=[
            MigrationPermissionReport(missing=(missing,)),
            MigrationPermissionReport(),
        ]
    )
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.check_permissions_needed_for_user_migration", check
    )
    file_future = MagicMock()
    file_future.result.return_value = FileTransfer()
    test_future = MagicMock()
    test_future.result.return_value = TestMonitorMigration()
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.transfer_files_task",
        SimpleNamespace(submit=lambda *_: file_future),
    )
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.migrate_test_monitor_task",
        SimpleNamespace(submit=lambda *_: test_future),
    )
    discovery = MigrationDiscovery(
        workspaces=discover_workspaces(
            [Workspace(id="source-lab1", name="Lab1"), Workspace(id="source-lab2", name="Lab2")],
            None,
        ),
        files=FileDiscovery(),
        test_monitor=TestMonitorDiscovery(),
        feeds=FeedDiscovery(),
        assets=AssetDiscovery(),
    )
    monkeypatch.setattr("slcli.migration.flows.migrate.read_plan_discovery", lambda *_: discovery)

    def apply() -> None:
        migration_flow("migration", "source", "destination", None, 10, 10, "run", 10)

    with pytest.raises(click.ClickException, match="required permissions are missing"):
        apply()
    assert created == ["Lab1", "Lab2"]
    assert destination.created_users == []
    assert destination.created_mappings == []

    def unexpected(*_args: object, **_kwargs: object) -> None:
        pytest.fail("A completed user review must not be repeated")

    monkeypatch.setattr("slcli.migration.users.select_task.select_users", unexpected)
    apply()

    assert created == ["Lab1", "Lab2"]
    assert check.call_count == 2
    assert source.user_query_options == [False]
    assert len(destination.created_users) == 1
    assert len(destination.created_mappings) == 2


def test_flow_reports_first_failure_without_joining_later_migrations(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A failure is reported and propagated without joining later futures."""
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.synchronize_workspaces_task", lambda *_args: make_mapping()
    )
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.select_users_task",
        lambda *_args: UserMigrationSelections(users=[]),
    )
    users, files, test_monitor = MagicMock(), MagicMock(), MagicMock()
    users.state.is_final.return_value = True
    users.state.is_completed.return_value = False
    users.state.message = "users failed"
    users.result.side_effect = RuntimeError("users failed")
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.migrate_users_task", SimpleNamespace(submit=lambda *_: users)
    )
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.transfer_files_task",
        SimpleNamespace(submit=lambda *_: files),
    )
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.migrate_test_monitor_task",
        SimpleNamespace(submit=lambda *_: test_monitor),
    )
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.migrate_assets_task",
        SimpleNamespace(submit=lambda *_: MagicMock()),
    )
    discovery = MigrationDiscovery(
        workspaces=DiscoveredWorkspaces(),
        files=FileDiscovery(),
        test_monitor=TestMonitorDiscovery(),
        feeds=FeedDiscovery(),
        assets=AssetDiscovery(),
    )
    monkeypatch.setattr("slcli.migration.flows.migrate.read_plan_discovery", lambda *_: discovery)

    with pytest.raises(RuntimeError, match="users failed"):
        migration_flow.fn("migration", "source", "destination", None, 10, 10, "run", 10)

    files.result.assert_not_called()
    test_monitor.result.assert_not_called()
    assert caplog.messages == ["User migration failed: users failed"]


@pytest.mark.parametrize("failed_resource", ["files", "test monitor"])
def test_flow_resume_after_resource_failure_keeps_user_review(
    monkeypatch: pytest.MonkeyPatch, failed_resource: str, prefect_results: None
) -> None:
    """A later resource failure reuses the persisted user review on resume."""
    selected = make_source_user().model_copy(update={"email": None})
    excluded = make_source_user().model_copy(
        update={"id": "excluded", "email": "other@example.com"}
    )
    source = FakeClient([selected, excluded], make_policies())
    destination = FakeClient([])
    patch_clients(monkeypatch, source, destination, ["source-user"])
    monkeypatch.setattr(
        "slcli.migration.users.select.click.prompt",
        lambda *_args, **_kwargs: "supplied@example.com",
    )
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.synchronize_workspaces_task", lambda *_args: make_mapping()
    )
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.resolve_migration_connection",
        lambda profile: MigrationConnection(profile, f"https://{profile}", {}),
    )
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.check_permissions_needed_for_user_migration",
        lambda *_args: MigrationPermissionReport(),
    )
    discovery = MigrationDiscovery(
        workspaces=discover_workspaces(
            [Workspace(id="source-lab1", name="Lab1"), Workspace(id="source-lab2", name="Lab2")],
            None,
        ),
        files=FileDiscovery(),
        test_monitor=TestMonitorDiscovery(),
        feeds=FeedDiscovery(),
        assets=AssetDiscovery(),
    )
    monkeypatch.setattr("slcli.migration.flows.migrate.read_plan_discovery", lambda *_: discovery)
    file_future = MagicMock()
    file_future.result.return_value = FileTransfer()
    test_future = MagicMock()
    test_future.result.return_value = TestMonitorMigration()
    failing_future = file_future if failed_resource == "files" else test_future
    failing_future.result.side_effect = [
        RuntimeError("resource failure"),
        failing_future.result.return_value,
    ]
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.transfer_files_task",
        SimpleNamespace(submit=lambda *_: file_future),
    )
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.migrate_test_monitor_task",
        SimpleNamespace(submit=lambda *_: test_future),
    )

    def apply() -> None:
        migration_flow(
            "migration",
            "source",
            "destination",
            {"Lab2": "New Lab2"},
            10,
            10,
            "run",
            10,
        )

    with pytest.raises(RuntimeError, match="resource failure"):
        apply()

    def unexpected(*_args: object, **_kwargs: object) -> None:
        pytest.fail("A completed user review must not be repeated")

    monkeypatch.setattr("slcli.migration.users.select_task.select_users", unexpected)
    monkeypatch.setattr("slcli.migration.users.select.click.prompt", unexpected)
    apply()

    assert source.user_query_options == [False]
    assert destination.user_query_options == [True, True]
    assert destination.created_users == [
        selected.model_copy(update={"email": "supplied@example.com"})
    ]
    assert destination.created_mappings == [
        ("created-user", "destination-lab1", "collaborator-template"),
        ("created-user", "destination-lab2", "collaborator-template"),
    ]


def test_plan_discovery_is_read_from_a_run_under_a_custom_root(tmp_path: Path) -> None:
    """The flow reads the plan from the run directory it is given, not the default root."""
    run = create_migration_run("source", "destination", None, tmp_path / "custom", **SERVERS)
    discovery = MigrationDiscovery(
        workspaces=DiscoveredWorkspaces(),
        files=FileDiscovery(),
        test_monitor=TestMonitorDiscovery(),
        feeds=FeedDiscovery(),
        assets=AssetDiscovery(),
    )
    run.write_plan(MigrationPlan(migration_id=run.migration_id, discovery=discovery))

    assert read_plan_discovery(run.migration_id, str(run.directory)) == discovery
