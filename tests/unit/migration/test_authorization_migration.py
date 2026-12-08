"""Tests for migration permission preflight."""

from datetime import datetime, timezone
from typing import Dict, List
from unittest.mock import MagicMock

import click
import pytest

from slcli.migration import orchestration
from slcli.migration.authorization import (
    _destination_requirements,
    _fetch_permissions_for_profile,
    _grants,
    _source_requirements,
    check_permissions_needed_for_resource_migration,
)
from slcli.migration.authorization_report import report_permission_findings
from slcli.migration.connection import MigrationConnection
from slcli.migration.files.models import DiscoveredFile, FileDiscovery
from slcli.migration.state import MigrationDiscovery
from slcli.migration.testmonitor.models import (
    DiscoveredProduct,
    DiscoveredResult,
    TestMonitorDiscovery,
)
from slcli.migration.workspace_client import Workspace, WorkspaceClient
from slcli.migration.workspaces import DiscoveredWorkspaces
from tests.unit.migration.test_authorization_common import _Session


def _discovery() -> MigrationDiscovery:
    return MigrationDiscovery(
        workspaces=DiscoveredWorkspaces(
            source={"Lab": Workspace(id="source-id", name="Lab")},
            selected=tuple(["Lab"]),
        ),
        files=FileDiscovery(),
        test_monitor=TestMonitorDiscovery(),
    )


def test_fetch_permissions_for_profile_combines_statements_by_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace_id = "12345678-1234-1234-1234-123456789abc"
    other_workspace_id = "87654321-4321-4321-4321-cba987654321"
    auth_query_payload = {
        "policies": [
            {
                "statements": [
                    {
                        "actions": ["testmonitor:Q*"],
                        "resource": ["Result"],
                        "workspace": workspace_id,
                    },
                    {
                        "actions": ["user:Read"],
                        "resource": ["*"],
                        "workspace": "global",
                    },
                ]
            },
            {
                "statements": [
                    {
                        "actions": ["file:Upload"],
                        "resource": ["*"],
                        "workspace": workspace_id,
                    },
                    {
                        "actions": ["testmonitor:Q*"],
                        "resource": ["Result"],
                        "workspace": other_workspace_id,
                    },
                    {
                        "actions": ["policy:Read"],
                        "resource": ["*"],
                        "workspace": "global",
                    },
                    {
                        "actions": ["file:Query"],
                        "resource": ["*"],
                        "workspace": "*",
                    },
                ]
            },
        ]
    }
    session = _Session(source_auth_response_payload=auth_query_payload)
    monkeypatch.setattr(MigrationConnection, "create_session", lambda self, query_paths=(): session)

    permissions = _fetch_permissions_for_profile(
        MigrationConnection("source", "https://source", {})
    )

    assert permissions == {
        workspace_id: {
            "Result": {"testmonitor:Q*"},
            "*": {"file:Upload"},
        },
        other_workspace_id: {
            "Result": {"testmonitor:Q*"},
        },
        "global": {
            "*": {"user:Read", "policy:Read"},
        },
        "*": {
            "*": {"file:Query"},
        },
    }


def test_grants_matches_actions_workspaces_and_resources() -> None:
    workspace_id = "12345678-1234-1234-1234-123456789abc"
    other_workspace_id = "87654321-4321-4321-4321-cba987654321"
    permissions = {
        workspace_id: {"Result": {"testmonitor:Q*"}},
        other_workspace_id: {"Result": {"testmonitor:Q*"}},
        "global": {"*": {"user:Read", "policy:Read"}},
        "*": {"*": {"file:Query"}},
    }

    assert _grants(permissions, "testmonitor:Query", workspace_id, "Result")
    assert _grants(permissions, "testmonitor:Query", other_workspace_id, "Result")
    assert _grants(permissions, "file:Query", workspace_id)
    assert _grants(permissions, "file:Query", "global")
    assert _grants(permissions, "file:Query", "*")
    assert _grants(permissions, "user:Read", "global")
    assert _grants(permissions, "policy:Read", "global")
    assert not _grants(permissions, "user:Read", workspace_id)
    assert not _grants(permissions, "testmonitor:Query", "*", "Result")
    assert not _grants(permissions, "testmonitor:Query", workspace_id.upper(), "Result")
    assert not _grants(permissions, "testmonitor:Query", workspace_id, "Product")
    assert not _grants(permissions, "testmonitor:Query", workspace_id, "result")
    assert not _grants(permissions, "testmonitor:Create", workspace_id, "Result")


@pytest.mark.parametrize("stage", ["source", "destination"])
@pytest.mark.parametrize("failure", ["http", "network", "malformed", "invalid-json"])
def test_check_permissions_failure_throws(
    monkeypatch: pytest.MonkeyPatch, stage: str, failure: str
) -> None:
    source = MigrationConnection("source", "https://source", {})
    destination = MigrationConnection("destination", "https://destination", {})
    failing_profile = "destination" if stage == "destination" else "source"
    monkeypatch.setattr(
        MigrationConnection,
        "create_session",
        lambda self, query_paths=(): _Session(
            source_failure=failure if stage == "source" else None,
            destination_failure=failure if stage == "destination" else None,
        ),
    )
    detail = {
        "http": "HTTP 403",
        "network": "ConnectionError",
        "malformed": "Invalid authorization response",
        "invalid-json": "Invalid authorization response",
    }[failure]

    with pytest.raises(click.ClickException) as raised:
        check_permissions_needed_for_resource_migration(source, destination, _discovery(), None)

    assert failing_profile in str(raised.value)
    assert detail in str(raised.value)


def test_destination_requirements_cover_selected_resource_read_and_write_operations() -> None:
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

    source_requirements = _source_requirements(source, discovery)
    destination_requirements = _destination_requirements(destination, discovery, None)
    assert {item.profile for item in source_requirements} == {"source"}
    assert {item.profile for item in destination_requirements} == {"destination"}

    assert {
        (item.profile, item.action, item.resource, item.workspace)
        for item in source_requirements + destination_requirements
    } == {
        ("source", "user:Read", "*", ""),
        ("source", "policy:Read", "*", ""),
        ("source", "workspace:Read", "*", "Lab"),
        ("source", "testmonitor:Query", "Product", "Lab"),
        ("source", "testmonitor:Query", "Result", "Lab"),
        ("source", "testmonitor:Query", "Step", "Lab"),
        ("source", "file:Query", "*", "Lab"),
        ("source", "file:Download", "*", "Lab"),
        ("destination", "workspace:Create", "*", "Lab"),
        ("destination", "file:Query", "*", "*"),
        ("destination", "testmonitor:Create", "Product", "Lab"),
        ("destination", "testmonitor:Query", "Product", "Lab"),
        ("destination", "testmonitor:Create", "Result", "Lab"),
        ("destination", "testmonitor:Update", "Result", "Lab"),
        ("destination", "testmonitor:Create", "Step", "Lab"),
        ("destination", "file:Upload", "*", "Lab"),
    }


@pytest.mark.parametrize("at_least_one_file", [False, True])
def test_source_and_destination_permissions_for_file_migration(at_least_one_file: bool) -> None:
    source = MigrationConnection("source", "https://source", {})
    destination = MigrationConnection("destination", "https://destination", {})
    workspaces = DiscoveredWorkspaces(
        source={
            "Lab": Workspace(id="workspace-1", name="Lab"),
            "Other": Workspace(id="workspace-2", name="Other"),
        },
        selected=tuple(["Lab", "Other"]),
    )
    discovery = MigrationDiscovery(
        workspaces=workspaces,
        files=FileDiscovery(
            files=(
                (
                    DiscoveredFile(id="one", name="one.txt", workspace="Lab"),
                    DiscoveredFile(id="two", name="two.tdms", workspace="Lab"),
                    DiscoveredFile(id="three", workspace="Other"),
                )
                if at_least_one_file
                else ()
            )
        ),
        test_monitor=TestMonitorDiscovery(),
    )

    requirements = _source_requirements(source, discovery) + _destination_requirements(
        destination,
        discovery,
        {"Lab": "Destination", "Other": "Second"},
    )
    file_requirements = [
        (item.action, item.workspace, item.workspace_id, item.resource)
        for item in requirements
        if item.action in {"file:Download", "file:Upload"}
    ]
    assert sorted(file_requirements) == (
        sorted(
            [
                ("file:Download", "Lab", "workspace-1", "*"),
                ("file:Download", "Other", "workspace-2", "*"),
                ("file:Upload", "Destination", "*", "*"),
                ("file:Upload", "Second", "*", "*"),
            ]
        )
        if at_least_one_file
        else []
    )


@pytest.mark.parametrize("destination_workspaces", [[{"id": "destination-id", "name": "Lab"}], []])
def test_workspace_create_is_required_without_resolving_destinations(
    monkeypatch: pytest.MonkeyPatch,
    destination_workspaces: List[Dict[str, str]],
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
        source_auth_response_payload=context,
        destination_auth_response_payload=context,
        workspaces=destination_workspaces,
    )
    monkeypatch.setattr(
        MigrationConnection,
        "create_session",
        lambda self, query_paths=(): session,
    )

    report = check_permissions_needed_for_resource_migration(
        source, destination, _discovery(), None
    )

    assert [(item.action, item.workspace_id) for item in report.missing] == [
        ("workspace:Create", "*")
    ]
    assert not report.might_silently_omit_workspaces


@pytest.mark.parametrize(
    ("has_workspace_create", "action_workspace", "expected_missing"),
    [
        (
            False,
            "another-workspace",
            {("workspace:Create", "*"), ("testmonitor:Create", "Product")},
        ),
        (True, "another-workspace", {("testmonitor:Create", "Product")}),
        (True, "*", set()),
    ],
)
def test_unlisted_destination_requires_creation_and_wildcard_grants(
    monkeypatch: pytest.MonkeyPatch,
    has_workspace_create: bool,
    action_workspace: str,
    expected_missing: set[tuple[str, str]],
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
                        "workspace": "another-workspace",
                    },
                    {
                        "actions": ["testmonitor:Create"],
                        "resource": ["*"],
                        "workspace": action_workspace,
                    },
                    *(
                        [
                            {
                                "actions": ["workspace:Create"],
                                "resource": ["*"],
                                "workspace": "*",
                            }
                        ]
                        if has_workspace_create
                        else []
                    ),
                ]
            }
        ]
    }
    session = _Session(
        source_auth_response_payload=source_context,
        destination_auth_response_payload=destination_context,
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
    report = check_permissions_needed_for_resource_migration(source, destination, discovery, None)

    assert {(item.action, item.resource) for item in report.missing} == expected_missing
    assert all(item.workspace_id == "*" for item in report.missing)
    if report.missing:
        with pytest.raises(click.ClickException, match="required permissions are missing"):
            report_permission_findings(report, "plan")


def test_destination_preflight_does_not_lookup_workspaces(monkeypatch: pytest.MonkeyPatch) -> None:
    source = MigrationConnection("source", "https://source", {})
    destination = MigrationConnection("destination", "https://destination", {})
    context = {
        "policies": [{"statements": [{"actions": ["*"], "workspace": "*", "resource": ["*"]}]}]
    }
    session = _Session(
        source_auth_response_payload=context,
        destination_auth_response_payload=context,
    )
    monkeypatch.setattr(MigrationConnection, "create_session", lambda self, query_paths=(): session)

    monkeypatch.setattr(
        WorkspaceClient,
        "find_workspaces",
        lambda self, names: pytest.fail("preflight must not look up destination workspaces"),
    )
    report = check_permissions_needed_for_resource_migration(
        source, destination, _discovery(), None
    )
    assert not report.missing


@pytest.mark.parametrize("failure", ["missing-permission", "authorization-lookup"])
def test_destination_preflight_failure_stops_before_workspace_sync(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    source = MigrationConnection("source", "https://source", {})
    destination = MigrationConnection("destination", "https://destination", {})
    source_context = {
        "policies": [{"statements": [{"actions": ["*"], "workspace": "*", "resource": ["*"]}]}]
    }
    session = _Session(
        source_auth_response_payload=source_context,
        destination_failure="network" if failure == "authorization-lookup" else None,
    )
    monkeypatch.setattr(MigrationConnection, "create_session", lambda self, query_paths=(): session)
    monkeypatch.setattr(
        orchestration,
        "resolve_migration_connection",
        lambda profile: source if profile == "source" else destination,
    )
    migrate_flow = MagicMock()
    monkeypatch.setattr(orchestration, "migrate_flow", migrate_flow)
    run = MagicMock()
    run.inputs.source_profile = "source"
    run.inputs.destination_profile = "destination"
    run.inputs.workspace_mappings = None
    plan = MagicMock()
    plan.discovery = _discovery()

    expected_error = (
        "required permissions are missing"
        if failure == "missing-permission"
        else "Could not retrieve effective permissions"
    )
    with pytest.raises(click.ClickException, match=expected_error):
        orchestration._execute_plan(run, "unused", plan)
    migrate_flow.assert_not_called()


@pytest.mark.parametrize(("mappings", "warn"), [(None, True), ({"Lab": "Lab"}, False)])
@pytest.mark.parametrize("file_resource", ["*.txt", "*"])
def test_real_action_and_resource_grants_allow_a_scoped_plan(
    monkeypatch: pytest.MonkeyPatch,
    mappings: Dict[str, str] | None,
    warn: bool,
    file_resource: str,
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
                    {
                        "actions": ["file:Download"],
                        "workspace": "source-id",
                        "resource": [file_resource],
                    },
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
                    {
                        "actions": ["file:Query", "workspace:Create"],
                        "workspace": "*",
                        "resource": ["*"],
                    },
                    {
                        "actions": ["workspace:Read"],
                        "workspace": "destination-id",
                        "resource": ["*"],
                    },
                    {
                        "actions": ["file:Upload"],
                        "workspace": "*",
                        "resource": [file_resource],
                    },
                    {
                        "actions": [
                            "testmonitor:Create",
                            "testmonitor:Query",
                            "testmonitor:Update",
                        ],
                        "workspace": "*",
                        "resource": ["Product", "Result", "Step"],
                    },
                ]
            }
        ]
    }
    session = _Session(
        source_auth_response_payload=source_context,
        destination_auth_response_payload=destination_context,
        workspaces=[{"id": "destination-id", "name": "Lab"}],
    )
    monkeypatch.setattr(MigrationConnection, "create_session", lambda self, query_paths=(): session)

    report = check_permissions_needed_for_resource_migration(
        source, destination, discovery, mappings
    )

    expected_missing = (
        set()
        if file_resource == "*"
        else {("source", "file:Download", "*"), ("destination", "file:Upload", "*")}
    )
    assert {
        (item.profile, item.action, item.resource) for item in report.missing
    } == expected_missing
    assert report.might_silently_omit_workspaces is warn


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
                ("file:Upload", "*"),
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
                ("file:Upload", "*"),
            },
        ),
        ([], "*", ["Product", "Result", "Step", "file"], {("file:Upload", "*")}),
        (
            [{"id": "destination-id", "name": "Lab"}],
            "destination-id",
            ["*"],
            {
                ("testmonitor:Create", "Product"),
                ("testmonitor:Query", "Product"),
                ("testmonitor:Create", "Result"),
                ("testmonitor:Update", "Result"),
                ("testmonitor:Create", "Step"),
                ("file:Upload", "*"),
            },
        ),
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
        source_auth_response_payload=source_context,
        destination_auth_response_payload=destination_context,
        workspaces=destination_workspaces,
    )
    monkeypatch.setattr(MigrationConnection, "create_session", lambda self, query_paths=(): session)

    report = check_permissions_needed_for_resource_migration(source, destination, discovery, None)

    assert {(item.action, item.resource) for item in report.missing} == expected_missing
