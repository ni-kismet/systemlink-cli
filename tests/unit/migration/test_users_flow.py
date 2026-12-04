"""Tests for user migration flow orchestration."""

from types import SimpleNamespace
from typing import List
from unittest.mock import MagicMock

import click
import pytest

from slcli.migration.assets.models import AssetDiscovery
from slcli.migration.feeds.models import FeedDiscovery
from slcli.migration.files.models import FileDiscovery, FileTransfer
from slcli.migration.flows.migrate import migrate_flow as migration_flow
from slcli.migration.state import MigrationDiscovery
from slcli.migration.testmonitor.models import TestMonitorDiscovery, TestMonitorMigration
from slcli.migration.workspaces import DiscoveredWorkspaces, WorkspaceMapping
from tests.unit.migration.users_test_helpers import (
    FakeClient,
    make_mapping,
    patch_clients,
    make_policies,
    make_source_user,
    prefect_results as _prefect_results,
)

prefect_results = _prefect_results


def test_flow_reviews_users_after_workspace_synchronization(
    monkeypatch: pytest.MonkeyPatch,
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
    migration = TestMonitorMigration()
    future = MagicMock()
    future.result.return_value = migration
    file_future = MagicMock()
    file_future.result.return_value = FileTransfer()
    assets_future = MagicMock()
    assets_future.result.return_value = AssetDiscovery()
    users_future = MagicMock()

    def synchronize(*_args: object) -> WorkspaceMapping:
        events.append("workspaces")
        return WorkspaceMapping()

    def review_users(*_args: object) -> str:
        events.append("review")
        return "review"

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

    class _AssetsTask:
        def submit(self, *_args: object, **_kwargs: object) -> MagicMock:
            events.append("assets")
            return assets_future

    monkeypatch.setattr("slcli.migration.flows.migrate.synchronize_workspaces_task", synchronize)
    monkeypatch.setattr("slcli.migration.flows.migrate.select_users_task", review_users)
    monkeypatch.setattr("slcli.migration.flows.migrate.migrate_users_task", _UsersTask())
    monkeypatch.setattr("slcli.migration.flows.migrate.transfer_files_task", _FileTransferTask())
    monkeypatch.setattr("slcli.migration.flows.migrate.plan_assets_task", _AssetsTask())
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.migrate_test_monitor_task",
        _TestMonitorTask(),
    )

    outcome = migration_flow.fn("migration", "source", "destination", None, 10, 10, discovery)

    assert events == ["workspaces", "review", "users", "files", "assets", "test monitor"]
    users_future.result.assert_called_once()
    assert outcome.test_monitor == migration


def test_flow_does_not_start_migrations_if_review_aborts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An aborted review leaves all three migrations unstarted."""
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.synchronize_workspaces_task", lambda *_args: make_mapping()
    )
    review = MagicMock(side_effect=click.Abort())
    users, files, assets, test_monitor = MagicMock(), MagicMock(), MagicMock(), MagicMock()
    monkeypatch.setattr("slcli.migration.flows.migrate.select_users_task", review)
    monkeypatch.setattr("slcli.migration.flows.migrate.migrate_users_task", users)
    monkeypatch.setattr("slcli.migration.flows.migrate.transfer_files_task", files)
    monkeypatch.setattr("slcli.migration.flows.migrate.plan_assets_task", assets)
    monkeypatch.setattr("slcli.migration.flows.migrate.migrate_test_monitor_task", test_monitor)
    discovery = MigrationDiscovery(
        workspaces=DiscoveredWorkspaces(),
        files=FileDiscovery(),
        test_monitor=TestMonitorDiscovery(),
        feeds=FeedDiscovery(),
        assets=AssetDiscovery(),
    )

    with pytest.raises(click.Abort):
        migration_flow.fn("migration", "source", "destination", None, 10, 10, discovery)

    users.submit.assert_not_called()
    files.submit.assert_not_called()
    assets.submit.assert_not_called()
    test_monitor.submit.assert_not_called()


def test_flow_reports_first_failure_without_joining_later_migrations(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A failure is reported and propagated without joining later futures."""
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.synchronize_workspaces_task", lambda *_args: make_mapping()
    )
    monkeypatch.setattr("slcli.migration.flows.migrate.select_users_task", lambda *_args: "review")
    users, files, assets, test_monitor = MagicMock(), MagicMock(), MagicMock(), MagicMock()
    users.state.is_completed.return_value = False
    users.state.message = "users failed"
    users.result.side_effect = RuntimeError("users failed")
    files.state.is_completed.return_value = False
    files.state.message = "files failed"
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.migrate_users_task", SimpleNamespace(submit=lambda *_: users)
    )
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.transfer_files_task",
        SimpleNamespace(submit=lambda *_: files),
    )
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.plan_assets_task",
        SimpleNamespace(submit=lambda *_: assets),
    )
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.migrate_test_monitor_task",
        SimpleNamespace(submit=lambda *_: test_monitor),
    )
    discovery = MigrationDiscovery(
        workspaces=DiscoveredWorkspaces(),
        files=FileDiscovery(),
        test_monitor=TestMonitorDiscovery(),
        feeds=FeedDiscovery(),
        assets=AssetDiscovery(),
    )

    with pytest.raises(RuntimeError, match="users failed"):
        migration_flow.fn("migration", "source", "destination", None, 10, 10, discovery)

    users.wait.assert_called_once()
    files.wait.assert_not_called()
    assets.wait.assert_not_called()
    test_monitor.wait.assert_not_called()
    assert "User migration failed: users failed" in caplog.text
    assert "File migration failed: files failed" not in caplog.text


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
    discovery = MigrationDiscovery(
        workspaces=DiscoveredWorkspaces(),
        files=FileDiscovery(),
        test_monitor=TestMonitorDiscovery(),
        feeds=FeedDiscovery(),
        assets=AssetDiscovery(),
    )
    file_future = MagicMock()
    file_future.result.return_value = FileTransfer()
    assets_future = MagicMock()
    assets_future.result.return_value = AssetDiscovery()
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
        "slcli.migration.flows.migrate.plan_assets_task",
        SimpleNamespace(submit=lambda *_: assets_future),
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
            None,
            10,
            10,
            discovery,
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
