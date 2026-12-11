"""Tests for user migration permission checks."""

import pytest

from slcli.migration.auth.requirements import check_permissions_needed_for_user_migration
from slcli.migration.connection import MigrationConnection
from slcli.migration.users.client import User
from slcli.migration.users.models import UserMigrationSelections, UserToMigrate
from slcli.migration.workspaces import MappedWorkspace
from tests.unit.migration.test_authorization_common import _Session


def _setup_without_user_create_permissions(monkeypatch: pytest.MonkeyPatch) -> MigrationConnection:
    policy = {
        "statements": [
            {"actions": ["workspace:Read"], "workspace": "*", "resource": ["*"]},
            {
                "actions": ["user:Read", "policy:Read", "policy-template:Read"],
                "workspace": "global",
                "resource": ["*"],
            },
            {
                "actions": ["auth-mapping:Read", "auth-mapping:Create"],
                "workspace": "*",
                "resource": ["user-id"],
            },
        ]
    }
    return _setup_permissions(monkeypatch, policy)


def _setup_with_necessary_permissions(monkeypatch: pytest.MonkeyPatch) -> MigrationConnection:
    policy = {
        "statements": [
            {"actions": ["workspace:Read"], "workspace": "*", "resource": ["*"]},
            {
                "actions": [
                    "user:Read",
                    "user:Create",
                    "policy:Read",
                    "policy-template:Read",
                ],
                "workspace": "global",
                "resource": ["*"],
            },
            {
                "actions": ["auth-mapping:Read"],
                "workspace": "destination-id",
                "resource": ["user-id"],
            },
            {
                "actions": ["auth-mapping:Create"],
                "workspace": "*",
                "resource": ["user-id"],
            },
        ]
    }
    return _setup_permissions(monkeypatch, policy)


def _setup_without_auth_mapping_create_permissions(
    monkeypatch: pytest.MonkeyPatch,
) -> MigrationConnection:
    policy = {
        "statements": [
            {"actions": ["workspace:Read"], "workspace": "*", "resource": ["*"]},
            {
                "actions": [
                    "user:Read",
                    "user:Create",
                    "policy:Read",
                    "policy-template:Read",
                ],
                "workspace": "global",
                "resource": ["*"],
            },
            {
                "actions": ["auth-mapping:Read"],
                "workspace": "*",
                "resource": ["user-id"],
            },
        ]
    }
    return _setup_permissions(monkeypatch, policy)


def _setup_permissions(monkeypatch: pytest.MonkeyPatch, policy: dict) -> MigrationConnection:
    session = _Session(
        destination_auth_response_payload={"policies": [policy]},
        workspaces=[{"id": "destination-id", "name": "Lab"}],
    )
    monkeypatch.setattr(MigrationConnection, "create_session", lambda self, query_paths=(): session)
    return MigrationConnection("destination", "https://destination", {})


def _setup_user_selection() -> UserMigrationSelections:
    return UserMigrationSelections(
        users=[
            UserToMigrate(
                user=User(id="user", email="user@example.com"),
                workspaces=(
                    MappedWorkspace(
                        source_name="Lab",
                        source_id="source-id",
                        destination_name="Lab",
                        destination_id="destination-id",
                    ),
                ),
            )
        ]
    )


def test_check_permissions_needed_for_user_migration_reports_no_issue_when_have_necessary_permissions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    destination = _setup_with_necessary_permissions(monkeypatch)
    report = check_permissions_needed_for_user_migration(destination, _setup_user_selection())

    assert not report.missing


def test_check_permissions_needed_for_user_migration_reports_missing_auth_mapping_create_permission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    destination = _setup_without_auth_mapping_create_permissions(monkeypatch)
    report = check_permissions_needed_for_user_migration(destination, _setup_user_selection())

    assert {item.action for item in report.missing} == {"auth-mapping:Create"}


def test_check_permissions_needed_for_user_migration_reports_missing_user_create_permission_for_new_users(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    destination = _setup_without_user_create_permissions(monkeypatch)
    report = check_permissions_needed_for_user_migration(destination, _setup_user_selection())

    assert {item.action for item in report.missing} == {"user:Create"}


def test_check_permissions_needed_for_user_migration_does_not_query_if_no_users_selected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    destination = MigrationConnection("destination", "https://destination", {})
    monkeypatch.setattr(
        MigrationConnection,
        "create_session",
        lambda self, query_paths=(): pytest.fail("unexpected"),
    )
    report = check_permissions_needed_for_user_migration(
        destination, UserMigrationSelections(users=[])
    )

    assert not report.missing
