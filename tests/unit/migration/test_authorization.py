"""Tests for migration permission preflight."""

from datetime import datetime, timezone
from typing import Any, Dict, List
from unittest.mock import MagicMock

import click
import pytest
import requests

from slcli.migration.authorization import (
    _requirements,
    check_discovery_permissions,
    check_migration_permissions,
    check_user_migration_permissions,
)
from slcli.migration.authorization_policy import grants as _grants
from slcli.migration.connection import MigrationConnection
from slcli.migration.files.models import DiscoveredFile, FileDiscovery
from slcli.migration.state import MigrationDiscovery
from slcli.migration.testmonitor.models import (
    DiscoveredProduct,
    DiscoveredResult,
    TestMonitorDiscovery,
)
from slcli.migration.users.client import AuthMapping, AuthMappingSelector, User, UserMigrationClient
from slcli.migration.users.models import UserMigrationSelections, UserToMigrate
from slcli.migration.workspace_client import Workspace
from slcli.migration.workspaces import MappedWorkspace, WorkspaceMappingError, discover_workspaces


class _Response:
    def __init__(self, payload: Dict[str, Any]) -> None:
        self._payload = payload

    def json(self) -> Dict[str, Any]:
        return self._payload

    def raise_for_status(self) -> None:
        pass


class _Session:
    def __init__(
        self,
        contexts: Dict[str, Dict[str, Any]],
        workspaces: Dict[str, List[Dict[str, str]]],
    ) -> None:
        self._contexts = contexts
        self._workspaces = workspaces

    def get(self, url: str, **kwargs: Any) -> _Response:
        if url.endswith("/niauth/v1/auth"):
            system = url.removesuffix("/niauth/v1/auth")
            return _Response(self._contexts[system])
        system = url.removesuffix("/niuser/v1/workspaces")
        return _Response({"workspaces": self._workspaces[system]})


def _discovery() -> MigrationDiscovery:
    workspaces = discover_workspaces([Workspace(id="source-id", name="Lab")], ["Lab"])
    return MigrationDiscovery(
        workspaces=workspaces,
        files=FileDiscovery(),
        test_monitor=TestMonitorDiscovery(),
    )


def test_grants_match_wildcard_actions_and_workspace_scope() -> None:
    context = {
        "policies": [
            {
                "statements": [
                    {
                        "actions": ["testmonitor:Q*"],
                        "resource": ["Result"],
                        "workspace": ["workspace-1"],
                    }
                ]
            }
        ]
    }

    assert _grants(context, "testmonitor:Query", "workspace-1", "Result")
    assert not _grants(context, "testmonitor:Query", "workspace-2", "Result")
    assert not _grants(context, "testmonitor:Query", "workspace-1", "Product")
    assert not _grants(context, "testmonitor:Query", "workspace-1", "result")
    assert not _grants(context, "testmonitor:Create", "workspace-1", "Result")


def test_discovery_preflight_reports_missing_baseline_read_permissions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = MigrationConnection("source", "https://source", {})
    session = _Session(
        contexts={"https://source": {"policies": []}},
        workspaces={},
    )
    monkeypatch.setattr(
        MigrationConnection,
        "create_session",
        lambda self, query_paths=(): session,
    )

    report = check_discovery_permissions(source, {"Lab": "Destination"})

    assert {(item.action, item.resource) for item in report.missing} == {
        ("workspace:Read", "*"),
        ("testmonitor:Query", "Product"),
        ("testmonitor:Query", "Result"),
        ("file:Query", "*"),
    }
    assert report.missing_source_workspace_read_access


def test_discovery_preflight_marks_workspace_scoped_reads_unverified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = MigrationConnection("source", "https://source", {})
    session = _Session(
        contexts={
            "https://source": {
                "policies": [
                    {
                        "statements": [
                            {
                                "actions": [
                                    "workspace:Read",
                                    "testmonitor:Query",
                                    "file:Query",
                                ],
                                "resource": ["*"],
                                "workspace": ["workspace-1"],
                            }
                        ]
                    }
                ]
            }
        },
        workspaces={},
    )
    monkeypatch.setattr(
        MigrationConnection,
        "create_session",
        lambda self, query_paths=(): session,
    )

    report = check_discovery_permissions(source, {"Lab": "Destination"})

    assert not report.missing
    assert len(report.unverified) == 4
    assert report.missing_source_workspace_read_access


@pytest.mark.parametrize("stage", ["discovery", "source", "destination"])
@pytest.mark.parametrize("failure", ["http", "network", "malformed", "invalid-json"])
def test_authorization_lookup_failure_stops_preflight(
    monkeypatch: pytest.MonkeyPatch, stage: str, failure: str
) -> None:
    source = MigrationConnection("source", "https://source", {})
    destination = MigrationConnection("destination", "https://destination", {})
    failing_profile = "destination" if stage == "destination" else "source"

    class BadJson(_Response):
        def json(self) -> Dict[str, Any]:
            raise ValueError("invalid JSON")

    class Session:
        def get(self, url: str, **kwargs: Any) -> _Response:
            if url == f"https://{failing_profile}/niauth/v1/auth":
                if failure == "http":
                    response = requests.Response()
                    response.status_code = 403
                    raise requests.HTTPError(response=response)
                if failure == "network":
                    raise requests.ConnectionError()
                if failure == "malformed":
                    return _Response({})
                return BadJson({})
            return _Response({"policies": []})

    monkeypatch.setattr(
        MigrationConnection, "create_session", lambda self, query_paths=(): Session()
    )
    detail = {
        "http": "HTTP 403",
        "network": "ConnectionError",
        "malformed": "Invalid authorization response",
        "invalid-json": "Invalid authorization response",
    }[failure]

    with pytest.raises(click.ClickException) as raised:
        if stage == "discovery":
            check_discovery_permissions(source, None)
        else:
            check_migration_permissions(source, destination, _discovery(), None)

    assert failing_profile in str(raised.value)
    assert detail in str(raised.value)


def test_requirements_cover_selected_resource_read_and_write_operations() -> None:
    source = MigrationConnection("source", "https://source", {})
    destination = MigrationConnection("destination", "https://destination", {})
    discovery = _discovery().model_copy(
        update={
            "files": FileDiscovery(
                files=(DiscoveredFile(id="file", workspace="Lab"),),
            ),
            "test_monitor": TestMonitorDiscovery(
                products=(DiscoveredProduct(id="product", workspace="Lab"),),
                results=(
                    DiscoveredResult(
                        id="result",
                        product_id="product",
                        workspace="Lab",
                        status="PASSED",
                        updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                    ),
                ),
            ),
        }
    )

    requirements = _requirements(
        source, destination, discovery, None, {"Lab": "destination-id"}, set()
    )

    assert {
        (item.profile, item.action, item.resource, item.workspace) for item in requirements
    } == {
        ("source", "user:Read", "*", "(global)"),
        ("source", "policy:Read", "*", "(global)"),
        ("source", "workspace:Read", "*", "Lab"),
        ("source", "testmonitor:Query", "Product", "Lab"),
        ("source", "testmonitor:Query", "Result", "Lab"),
        ("source", "testmonitor:Query", "Step", "Lab"),
        ("source", "file:Query", "*", "Lab"),
        ("source", "file:Download", "*", "Lab"),
        ("destination", "workspace:Read", "*", "Lab"),
        ("destination", "file:Query", "*", "(all)"),
        ("destination", "testmonitor:Create", "Product", "Lab"),
        ("destination", "testmonitor:Query", "Product", "Lab"),
        ("destination", "testmonitor:Create", "Result", "Lab"),
        ("destination", "testmonitor:Update", "Result", "Lab"),
        ("destination", "testmonitor:Create", "Step", "Lab"),
        ("destination", "file:Upload", "file", "Lab"),
    }


@pytest.mark.parametrize(
    ("destination_workspaces", "expected_missing"),
    [([{"id": "destination-id", "name": "Lab"}], ()), ([], ("workspace:Create",))],
)
def test_workspace_create_is_required_only_for_missing_destinations(
    monkeypatch: pytest.MonkeyPatch,
    destination_workspaces: List[Dict[str, str]],
    expected_missing: tuple[str, ...],
) -> None:
    source = MigrationConnection("source", "https://source", {})
    destination = MigrationConnection("destination", "https://destination", {})
    context = {
        "policies": [
            {
                "statements": [
                    {
                        "actions": [
                            "workspace:Read",
                            "testmonitor:Query",
                            "file:Query",
                            "user:Read",
                            "policy:Read",
                        ],
                        "resource": ["*"],
                        "workspace": "*",
                    }
                ]
            }
        ]
    }
    session = _Session(
        contexts={"https://source": context, "https://destination": context},
        workspaces={"https://destination": destination_workspaces},
    )
    monkeypatch.setattr(
        MigrationConnection,
        "create_session",
        lambda self, query_paths=(): session,
    )

    report = check_migration_permissions(source, destination, _discovery(), None)

    assert tuple(item.action for item in report.missing) == expected_missing
    assert not report.missing_source_workspace_read_access


def test_inaccessible_destination_workspace_is_not_assumed_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = MigrationConnection("source", "https://source", {})
    destination = MigrationConnection("destination", "https://destination", {})
    source_context = {
        "policies": [
            {
                "statements": [
                    {
                        "actions": ["*"],
                        "resource": ["*"],
                        "workspace": "*",
                    }
                ]
            }
        ]
    }
    destination_context = {
        "policies": [
            {
                "statements": [
                    {
                        "actions": ["workspace:Read"],
                        "resource": ["*"],
                        "workspace": ["another-workspace"],
                    }
                ]
            }
        ]
    }
    session = _Session(
        contexts={
            "https://source": source_context,
            "https://destination": destination_context,
        },
        workspaces={"https://destination": []},
    )
    monkeypatch.setattr(
        MigrationConnection,
        "create_session",
        lambda self, query_paths=(): session,
    )

    discovery = _discovery().model_copy(
        update={
            "test_monitor": TestMonitorDiscovery(
                products=(DiscoveredProduct(id="product", workspace="Lab"),)
            )
        }
    )
    report = check_migration_permissions(source, destination, discovery, None)

    assert not report.missing
    assert any("limited" in finding.reason for finding in report.unverified)
    assert any("scope could not be resolved" in finding.reason for finding in report.unverified)


def test_real_action_and_resource_grants_allow_a_scoped_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = MigrationConnection("source", "https://source", {})
    destination = MigrationConnection("destination", "https://destination", {})
    discovery = _discovery().model_copy(
        update={
            "files": FileDiscovery(
                files=(DiscoveredFile(id="file", name="report.txt", workspace="Lab"),)
            ),
            "test_monitor": TestMonitorDiscovery(
                products=(DiscoveredProduct(id="product", workspace="Lab"),),
                results=(
                    DiscoveredResult(
                        id="result",
                        product_id="product",
                        workspace="Lab",
                        status="PASSED",
                        updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                    ),
                ),
            ),
        }
    )
    source_context = {
        "policies": [
            {
                "statements": [
                    {
                        "actions": ["user:Read", "policy:Read"],
                        "workspace": "global",
                        "resource": ["*"],
                    },
                    {
                        "actions": ["workspace:Read", "file:Query"],
                        "workspace": "source-id",
                        "resource": ["*"],
                    },
                    {"actions": ["file:Download"], "workspace": "source-id", "resource": ["*.txt"]},
                    {
                        "actions": ["testmonitor:Query"],
                        "workspace": "source-id",
                        "resource": ["Product", "Result", "Step"],
                    },
                ]
            }
        ]
    }
    destination_context = {
        "policies": [
            {
                "statements": [
                    {"actions": ["file:Query"], "workspace": "*", "resource": ["*"]},
                    {
                        "actions": ["workspace:Read"],
                        "workspace": "destination-id",
                        "resource": ["*"],
                    },
                    {
                        "actions": ["file:Upload"],
                        "workspace": "destination-id",
                        "resource": ["*.txt"],
                    },
                    {
                        "actions": [
                            "testmonitor:Create",
                            "testmonitor:Query",
                            "testmonitor:Update",
                        ],
                        "workspace": "destination-id",
                        "resource": ["Product", "Result", "Step"],
                    },
                ]
            }
        ]
    }
    session = _Session(
        contexts={"https://source": source_context, "https://destination": destination_context},
        workspaces={"https://destination": [{"id": "destination-id", "name": "Lab"}]},
    )
    monkeypatch.setattr(MigrationConnection, "create_session", lambda self, query_paths=(): session)

    report = check_migration_permissions(source, destination, discovery, None)

    assert not report.missing
    assert not report.unverified


def test_disabled_destination_is_rejected_before_review(monkeypatch: pytest.MonkeyPatch) -> None:
    source = MigrationConnection("source", "https://source", {})
    destination = MigrationConnection("destination", "https://destination", {})
    context = {
        "policies": [{"statements": [{"actions": ["*"], "workspace": "*", "resource": ["*"]}]}]
    }
    session = _Session(
        contexts={"https://source": context, "https://destination": context},
        workspaces={"https://destination": []},
    )
    monkeypatch.setattr(MigrationConnection, "create_session", lambda self, query_paths=(): session)
    monkeypatch.setattr(
        "slcli.migration.authorization.WorkspaceClient.find_workspaces",
        lambda self, names: iter([Workspace(id="disabled", name="Lab", enabled=False)]),
    )

    with pytest.raises(WorkspaceMappingError, match="disabled destination workspace: Lab"):
        check_migration_permissions(source, destination, _discovery(), None)


@pytest.mark.parametrize(
    ("destination_workspaces", "action_workspace", "action_resources", "expected_missing"),
    [
        (
            [],
            "another-workspace",
            ["*"],
            {
                ("testmonitor:Create", "Product"),
                ("testmonitor:Query", "Product"),
                ("testmonitor:Create", "Result"),
                ("testmonitor:Update", "Result"),
                ("testmonitor:Create", "Step"),
                ("file:Upload", "file"),
            },
        ),
        ([], "*", ["*"], set()),
        (
            [],
            "*",
            ["specific-resource"],
            {
                ("testmonitor:Create", "Product"),
                ("testmonitor:Query", "Product"),
                ("testmonitor:Create", "Result"),
                ("testmonitor:Update", "Result"),
                ("testmonitor:Create", "Step"),
                ("file:Upload", "file"),
            },
        ),
        ([], "*", ["Product", "Result", "Step", "file"], set()),
        ([{"id": "destination-id", "name": "Lab"}], "destination-id", ["*"], set()),
    ],
)
def test_new_destination_workspace_requires_all_workspace_action_grants(
    monkeypatch: pytest.MonkeyPatch,
    destination_workspaces: List[Dict[str, str]],
    action_workspace: str,
    action_resources: List[str],
    expected_missing: set[tuple[str, str]],
) -> None:
    source = MigrationConnection("source", "https://source", {})
    destination = MigrationConnection("destination", "https://destination", {})
    discovery = _discovery().model_copy(
        update={
            "files": FileDiscovery(files=(DiscoveredFile(id="file", workspace="Lab"),)),
            "test_monitor": TestMonitorDiscovery(
                products=(DiscoveredProduct(id="product", workspace="Lab"),),
                results=(
                    DiscoveredResult(
                        id="result",
                        product_id="product",
                        workspace="Lab",
                        status="PASSED",
                        updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                    ),
                ),
            ),
        }
    )
    source_context = {
        "policies": [{"statements": [{"actions": ["*"], "resource": ["*"], "workspace": "*"}]}]
    }
    destination_context = {
        "policies": [
            {
                "statements": [
                    {
                        "actions": ["workspace:Read", "workspace:Create", "file:Query"],
                        "resource": ["*"],
                        "workspace": "*",
                    },
                    {
                        "actions": [
                            "testmonitor:Create",
                            "testmonitor:Update",
                            "testmonitor:Query",
                            "file:Upload",
                        ],
                        "resource": action_resources,
                        "workspace": action_workspace,
                    },
                ]
            }
        ]
    }
    session = _Session(
        contexts={"https://source": source_context, "https://destination": destination_context},
        workspaces={"https://destination": destination_workspaces},
    )
    monkeypatch.setattr(MigrationConnection, "create_session", lambda self, query_paths=(): session)

    report = check_migration_permissions(source, destination, discovery, None)

    assert {(item.action, item.resource) for item in report.missing} == expected_missing
    assert not report.unverified


@pytest.mark.parametrize(
    ("grant_workspace", "missing_actions"),
    [
        ("*", set()),
        ("other-workspace", {"auth-mapping:Create"}),
        ("destination-id", set()),
    ],
)
def test_selected_user_checks_destination_grants(
    monkeypatch: pytest.MonkeyPatch,
    grant_workspace: str,
    missing_actions: set[str],
) -> None:
    destination = MigrationConnection("destination", "https://destination", {})
    review = UserMigrationSelections(
        users=[
            UserToMigrate(
                user=User(id="user", email="user@example.invalid"),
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
    context = {
        "policies": [
            {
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
                        "workspace": grant_workspace,
                        "resource": ["user-id"],
                    },
                ]
            }
        ]
    }
    session = _Session(
        contexts={"https://destination": context},
        workspaces={"https://destination": []},
    )
    monkeypatch.setattr(MigrationConnection, "create_session", lambda self, query_paths=(): session)
    report = check_user_migration_permissions(destination, review)

    assert {item.action for item in report.missing} == missing_actions
    assert not report.unverified


def test_selected_existing_user_requires_creation_permissions_without_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    destination = MigrationConnection("destination", "https://destination", {})
    review = UserMigrationSelections(
        users=[
            UserToMigrate(
                user=User(id="source-user", email="user@example.invalid"),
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
    context = {
        "policies": [
            {
                "statements": [
                    {"actions": ["workspace:Read"], "workspace": "*", "resource": ["*"]},
                    {
                        "actions": ["user:Read", "policy:Read", "policy-template:Read"],
                        "workspace": "global",
                        "resource": ["*"],
                    },
                    {
                        "actions": ["auth-mapping:Read"],
                        "workspace": "destination-id",
                        "resource": ["user-id"],
                    },
                ]
            }
        ]
    }
    session = _Session(
        contexts={"https://destination": context},
        workspaces={"https://destination": [{"id": "destination-id", "name": "Lab"}]},
    )
    monkeypatch.setattr(MigrationConnection, "create_session", lambda self, query_paths=(): session)
    users = MagicMock(return_value=[User(id="existing", email="user@example.invalid")])
    mappings = MagicMock(
        return_value=[
            AuthMapping(
                type="user-id",
                selector=AuthMappingSelector(key="user-id", value="existing"),
                workspace="destination-id",
            )
        ]
    )
    policies = MagicMock(return_value=[])
    monkeypatch.setattr(UserMigrationClient, "query_users", users)
    monkeypatch.setattr(UserMigrationClient, "query_auth_mappings", mappings)
    monkeypatch.setattr(UserMigrationClient, "query_policies", policies)

    report = check_user_migration_permissions(destination, review)

    assert {item.action for item in report.missing} == {"user:Create", "auth-mapping:Create"}
    assert not report.unverified
    users.assert_not_called()
    mappings.assert_not_called()
    policies.assert_not_called()


def test_new_user_requires_create_permission(monkeypatch: pytest.MonkeyPatch) -> None:
    destination = MigrationConnection("destination", "https://destination", {})
    review = UserMigrationSelections(
        users=[
            UserToMigrate(
                user=User(id="source-user", email="new@example.invalid"),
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
    context = {
        "policies": [
            {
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
        ]
    }
    session = _Session(
        contexts={"https://destination": context},
        workspaces={"https://destination": []},
    )
    monkeypatch.setattr(MigrationConnection, "create_session", lambda self, query_paths=(): session)
    report = check_user_migration_permissions(destination, review)

    assert {item.action for item in report.missing} == {"user:Create"}


def test_no_user_selection_does_not_query_destination(monkeypatch: pytest.MonkeyPatch) -> None:
    destination = MigrationConnection("destination", "https://destination", {})
    monkeypatch.setattr(
        MigrationConnection,
        "create_session",
        lambda self, query_paths=(): pytest.fail("unexpected"),
    )

    report = check_user_migration_permissions(destination, UserMigrationSelections(users=[]))

    assert not report.missing
    assert not report.unverified
