"""Tests for migration permission preflight."""

from datetime import datetime, timezone
from typing import Any, Dict, List
from unittest.mock import MagicMock

import click
import pytest
import requests

from slcli.migration import orchestration
from slcli.migration.assets.models import AssetDiscovery
from slcli.migration.auth.client import AuthClient
from slcli.migration.auth.eval import grants
from slcli.migration.auth.requirements import (
    _destination_requirements_for_resource_migration,
    _source_requirements_for_resource_migration,
    check_permissions_needed_for_resource_migration,
)
from slcli.migration.connection import MigrationConnection
from slcli.migration.feeds.models import DiscoveredFeed, FeedDiscovery, FeedReconciliation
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

_everything_allowed = [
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


def _discovery() -> MigrationDiscovery:
    return MigrationDiscovery(
        workspaces=DiscoveredWorkspaces(
            source={"Lab": Workspace(id="source-id", name="Lab")},
            selected=tuple(["Lab"]),
        ),
        files=FileDiscovery(),
        test_monitor=TestMonitorDiscovery(),
        feeds=FeedDiscovery(),
        assets=AssetDiscovery(),
    )


def _setup_session_mock(
    monkeypatch: pytest.MonkeyPatch,
    source_policies: List[Dict[str, Any]] = [],
    destination_policies: List[Dict[str, Any]] = [],
    destination_workspaces: Any = None,
) -> None:
    session = _Session(
        source_auth_response_payload={"policies": source_policies},
        destination_auth_response_payload={"policies": destination_policies},
        workspaces=destination_workspaces,
    )
    monkeypatch.setattr(
        MigrationConnection,
        "create_session",
        lambda self, query_paths=(): session,
    )


def test_fetch_permissions_for_profile_combines_statements_by_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace_id = "12345678-1234-1234-1234-123456789abc"
    other_workspace_id = "87654321-4321-4321-4321-cba987654321"
    policies = [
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
    _setup_session_mock(monkeypatch, source_policies=policies)

    permissions = AuthClient(
        MigrationConnection("source", "https://source", {})
    ).query_permissions()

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

    assert grants(permissions, "testmonitor:Query", workspace_id, "Result")
    assert grants(permissions, "testmonitor:Query", other_workspace_id, "Result")
    assert grants(permissions, "file:Query", workspace_id)
    assert grants(permissions, "file:Query", "global")
    assert grants(permissions, "file:Query", "*")
    assert grants(permissions, "user:Read", "global")
    assert grants(permissions, "policy:Read", "global")
    assert not grants(permissions, "user:Read", workspace_id)
    assert not grants(permissions, "testmonitor:Query", "*", "Result")
    assert not grants(permissions, "testmonitor:Query", workspace_id.upper(), "Result")
    assert not grants(permissions, "testmonitor:Query", workspace_id, "Product")
    assert not grants(permissions, "testmonitor:Query", workspace_id, "result")
    assert not grants(permissions, "testmonitor:Create", workspace_id, "Result")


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


def test_destination_requirements_cover_selected_resource_read_and_write_operations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_session_mock(monkeypatch)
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
                        started_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                    ),
                ),
            ),
        }
    )

    source_requirements = _source_requirements_for_resource_migration(source, discovery)
    destination_requirements = _destination_requirements_for_resource_migration(
        destination, discovery, None
    )
    assert {item.profile for item in source_requirements} == {"source"}
    assert {item.profile for item in destination_requirements} == {"destination"}

    assert {
        (item.profile, item.action, item.resource, item.workspace)
        for item in source_requirements + destination_requirements
    } == {
        ("source", "user:Read", "*", ""),
        ("source", "policy:Read", "*", ""),
        ("source", "testmonitor:Query", "Product", ""),
        ("source", "testmonitor:Query", "Result", "Lab"),
        ("source", "testmonitor:Query", "Step", "Lab"),
        ("source", "file:Download", "*", "Lab"),
        ("destination", "workspace:Create", "*", "*"),
        ("destination", "file:Query", "*", "*"),
        ("destination", "testmonitor:Create", "Product", "*"),
        ("destination", "testmonitor:Query", "Product", "*"),
        ("destination", "testmonitor:Create", "Result", "*"),
        ("destination", "testmonitor:Update", "Result", "*"),
        ("destination", "testmonitor:Create", "Step", "*"),
        ("destination", "file:Upload", "*", "*"),
    }


@pytest.mark.parametrize("at_least_one_file", [False, True])
def test_source_and_destination_permissions_for_file_migration(
    monkeypatch: pytest.MonkeyPatch, at_least_one_file: bool
) -> None:
    _setup_session_mock(monkeypatch)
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
        feeds=FeedDiscovery(),
        assets=AssetDiscovery(),
    )

    requirements = _source_requirements_for_resource_migration(
        source, discovery
    ) + _destination_requirements_for_resource_migration(
        destination,
        discovery,
        None,
    )
    file_requirements = [
        (item.action, item.workspace, item.workspace_id, item.resource)
        for item in requirements
        if item.action in {"file:Download", "file:Upload"}
    ]
    expected = []
    if at_least_one_file:
        expected.extend(
            [
                ("file:Download", "Lab", "workspace-1", "*"),
                ("file:Download", "Other", "workspace-2", "*"),
            ]
        )
        expected.append(("file:Upload", "*", "*", "*"))
    assert sorted(file_requirements) == sorted(expected)


def test_source_resource_permissions_follow_resources_in_selected_workspaces() -> None:
    source = MigrationConnection("source", "https://source", {})
    discovery = MigrationDiscovery(
        workspaces=DiscoveredWorkspaces(
            source={
                "Lab": Workspace(id="lab-id", name="Lab"),
                "Other": Workspace(id="other-id", name="Other"),
                "Empty": Workspace(id="empty-id", name="Empty"),
                "Unselected": Workspace(id="unselected-id", name="Unselected"),
            },
            selected=("Lab", "Other", "Empty"),
        ),
        files=FileDiscovery(
            files=(
                DiscoveredFile(id="file", workspace="Other"),
                DiscoveredFile(id="unselected", workspace="Unselected"),
            )
        ),
        test_monitor=TestMonitorDiscovery(
            products=(
                DiscoveredProduct(id="one", workspace="Lab"),
                DiscoveredProduct(id="two", workspace="Other"),
            ),
            results=(
                DiscoveredResult(
                    id="result",
                    product_id=None,
                    workspace="Lab",
                    status="PASSED",
                    updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                    started_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                ),
            ),
        ),
        feeds=FeedDiscovery(),
        assets=AssetDiscovery(),
    )

    requirements = _source_requirements_for_resource_migration(source, discovery)

    assert {(item.action, item.resource, item.workspace_id) for item in requirements} == {
        ("user:Read", "*", "global"),
        ("policy:Read", "*", "global"),
        ("file:Download", "*", "other-id"),
        ("testmonitor:Query", "Product", "global"),
        ("testmonitor:Query", "Result", "lab-id"),
        ("testmonitor:Query", "Step", "lab-id"),
    }
    assert len(requirements) == 6


@pytest.mark.parametrize(
    ("selected", "global_actions", "expected_missing"),
    [
        (True, [], {"user:Read", "policy:Read"}),
        (True, ["user:Read"], {"policy:Read"}),
        (True, ["policy:Read"], {"user:Read"}),
        (True, ["user:Read", "policy:Read"], set()),
        (False, [], set()),
    ],
)
def test_source_user_selection_permissions_are_global_and_needed_for_selected_workspaces(
    monkeypatch: pytest.MonkeyPatch,
    selected: bool,
    global_actions: List[str],
    expected_missing: set[str],
) -> None:
    source = MigrationConnection("source", "https://source", {})
    destination = MigrationConnection("destination", "https://destination", {})
    _setup_session_mock(
        monkeypatch,
        source_policies=[
            {
                "statements": [
                    {
                        "actions": ["user:Read", "policy:Read"],
                        "resource": "*",
                        "workspace": "source-id",
                    },
                    {"actions": global_actions, "resource": "*", "workspace": "global"},
                ]
            }
        ],
        destination_policies=_everything_allowed,
        destination_workspaces=[{"id": "dest-id", "name": "Lab"}],
    )
    discovery = _discovery()
    if not selected:
        discovery = discovery.model_copy(update={"workspaces": DiscoveredWorkspaces()})

    report = check_permissions_needed_for_resource_migration(source, destination, discovery, None)

    assert {
        (item.profile, item.action, item.resource, item.workspace_id) for item in report.missing
    } == {("source", action, "*", "global") for action in expected_missing}


@pytest.mark.parametrize(
    ("has_files", "has_results", "has_products", "expected_missing"),
    [
        (False, False, False, set()),
        (False, False, True, {("testmonitor:Query", "Product", "global")}),
        (True, False, False, {("file:Download", "*", "source-id")}),
        (
            False,
            True,
            False,
            {
                ("testmonitor:Query", "Result", "source-id"),
                ("testmonitor:Query", "Step", "source-id"),
            },
        ),
        (
            True,
            True,
            False,
            {
                ("file:Download", "*", "source-id"),
                ("testmonitor:Query", "Result", "source-id"),
                ("testmonitor:Query", "Step", "source-id"),
            },
        ),
    ],
)
def test_source_preflight_reports_only_permissions_needed_for_discovered_resources(
    monkeypatch: pytest.MonkeyPatch,
    has_files: bool,
    has_results: bool,
    has_products: bool,
    expected_missing: set[tuple[str, str, str]],
) -> None:
    source = MigrationConnection("source", "https://source", {})
    destination = MigrationConnection("destination", "https://destination", {})
    _setup_session_mock(
        monkeypatch,
        source_policies=[
            {
                "statements": [
                    {
                        "actions": ["workspace:Read", "file:Query", "user:Read", "policy:Read"],
                        "resource": "*",
                        "workspace": "*",
                    },
                ]
            }
        ],
        destination_policies=_everything_allowed,
        destination_workspaces=[{"id": "dest-id", "name": "Lab"}],
    )
    discovery = _discovery().model_copy(
        update={
            "files": FileDiscovery(
                files=(DiscoveredFile(id="file", workspace="Lab"),) if has_files else ()
            ),
            "test_monitor": TestMonitorDiscovery(
                products=(
                    (DiscoveredProduct(id="product", workspace="Lab"),) if has_products else ()
                ),
                results=(
                    (
                        DiscoveredResult(
                            id="result",
                            product_id=None,
                            workspace="Lab",
                            status="PASSED",
                            updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                            started_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                        ),
                    )
                    if has_results
                    else ()
                ),
            ),
        }
    )

    report = check_permissions_needed_for_resource_migration(source, destination, discovery, None)

    assert {
        (item.action, item.resource, item.workspace_id) for item in report.missing
    } == expected_missing
    assert all(item.profile == "source" for item in report.missing)


@pytest.mark.parametrize("kind", ["product", "result"])
def test_destination_requirements_follow_discovered_test_monitor_resources(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    _setup_session_mock(monkeypatch)
    destination = MigrationConnection("destination", "https://destination", {})
    discovery = _discovery().model_copy(
        update={
            "test_monitor": TestMonitorDiscovery(
                products=(
                    (DiscoveredProduct(id="product", workspace="Lab"),) if kind == "product" else ()
                ),
                results=(
                    (
                        DiscoveredResult(
                            id="result",
                            product_id=None,
                            workspace="Lab",
                            status="PASSED",
                            updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                            started_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                        ),
                    )
                    if kind == "result"
                    else ()
                ),
            )
        }
    )

    requirements = _destination_requirements_for_resource_migration(destination, discovery, None)

    expected = {("workspace:Create", "*")}
    if kind == "product":
        expected.add(("testmonitor:Create", "Product"))
    else:
        expected.update(
            {
                ("testmonitor:Query", "Product"),
                ("testmonitor:Create", "Result"),
                ("testmonitor:Update", "Result"),
                ("testmonitor:Create", "Step"),
            }
        )
    assert {(item.action, item.resource) for item in requirements} == expected
    assert all(item.workspace == item.workspace_id == "*" for item in requirements)


@pytest.mark.parametrize(
    ("destination_workspaces", "mappings", "expected_missing"),
    [
        ([{"id": "destination-id", "name": "Lab"}], None, []),
        ([{"id": "destination-id", "name": "Target"}], {"Lab": "Target"}, []),
        ([{"id": "destination-id", "name": "Lab"}], {"Lab": "Target"}, ["workspace:Create"]),
        ([], None, ["workspace:Create"]),
    ],
)
def test_workspace_create_is_required_only_for_missing_destinations(
    monkeypatch: pytest.MonkeyPatch,
    destination_workspaces: List[Dict[str, str]],
    mappings: Dict[str, str] | None,
    expected_missing: List[str],
) -> None:
    source = MigrationConnection("source", "https://source", {})
    destination = MigrationConnection("destination", "https://destination", {})
    policies = [
        {
            "statements": [
                {
                    "actions": [
                        "workspace:Read",
                        "testmonitor:Query",
                        "file:Query",
                        "file:Download",
                        "user:Read",
                        "policy:Read",
                    ],
                    "resource": ["*"],
                    "workspace": "*",
                }
            ]
        }
    ]
    _setup_session_mock(
        monkeypatch,
        source_policies=policies,
        destination_policies=policies,
        destination_workspaces=destination_workspaces,
    )

    report = check_permissions_needed_for_resource_migration(
        source, destination, _discovery(), mappings
    )

    assert [item.action for item in report.missing] == expected_missing
    assert all(item.workspace_id == "*" for item in report.missing)
    assert not report.might_silently_omit_workspaces


@pytest.mark.parametrize(
    ("granted_permissions", "expected_missing"),
    [
        (
            [],
            {("workspace:Create", "*", "*"), ("testmonitor:Create", "Product", "*")},
        ),
        (
            [
                {
                    "actions": "testmonitor:Create",
                    "resource": ["Product"],
                    "workspace": "Lab",
                }
            ],
            {("workspace:Create", "*", "*"), ("testmonitor:Create", "Product", "*")},
        ),
        (
            [
                {"actions": "workspace:Create", "resource": ["*"], "workspace": "*"},
                {"actions": "testmonitor:Create", "resource": ["Product"], "workspace": "*"},
            ],
            set(),
        ),
    ],
)
def test_missing_destination_requires_wildcard_workspace_permissions(
    monkeypatch: pytest.MonkeyPatch,
    granted_permissions: List[Dict[str, Any]],
    expected_missing: set[tuple[str, str, str]],
) -> None:
    source = MigrationConnection("source", "https://source", {})
    destination = MigrationConnection("destination", "https://destination", {})
    _setup_session_mock(
        monkeypatch,
        source_policies=_everything_allowed,
        destination_policies=[
            {
                "statements": granted_permissions
                + [{"actions": "workspace:Read", "resource": ["*"], "workspace": "*"}]
            }
        ],
    )
    discovery = _discovery().model_copy(
        update={
            "test_monitor": TestMonitorDiscovery(
                products=(DiscoveredProduct(id="product", workspace="Lab"),)
            )
        }
    )

    report = check_permissions_needed_for_resource_migration(source, destination, discovery, None)

    assert {
        (item.action, item.resource, item.workspace_id) for item in report.missing
    } == expected_missing


def test_missing_destination_requires_creation_without_wildcard_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = MigrationConnection("source", "https://source", {})
    destination = MigrationConnection("destination", "https://destination", {})
    _setup_session_mock(
        monkeypatch,
        source_policies=_everything_allowed,
    )

    report = check_permissions_needed_for_resource_migration(
        source, destination, _discovery(), None
    )

    assert [(item.action, item.workspace_id) for item in report.missing] == [
        ("workspace:Create", "*")
    ]


@pytest.mark.parametrize("selected", [True, False])
def test_existing_or_empty_destinations_do_not_require_wildcard_read(
    monkeypatch: pytest.MonkeyPatch, selected: bool
) -> None:
    source = MigrationConnection("source", "https://source", {})
    destination = MigrationConnection("destination", "https://destination", {})
    discovery = _discovery()
    if not selected:
        discovery = discovery.model_copy(update={"workspaces": DiscoveredWorkspaces()})
    _setup_session_mock(
        monkeypatch,
        source_policies=_everything_allowed,
        destination_policies=[
            {"statements": [{"actions": "workspace:Read", "resource": "*", "workspace": "dest-id"}]}
        ],
        destination_workspaces=[{"id": "dest-id", "name": "Lab"}],
    )

    report = check_permissions_needed_for_resource_migration(source, destination, discovery, None)

    assert not report.missing


def test_invalid_destination_lookup_fails_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    source = MigrationConnection("source", "https://source", {})
    destination = MigrationConnection("destination", "https://destination", {})
    _setup_session_mock(monkeypatch, source_policies=_everything_allowed)
    monkeypatch.setattr(
        WorkspaceClient, "find_workspaces", MagicMock(side_effect=ValueError("invalid response"))
    )

    with pytest.raises(ValueError, match="invalid response"):
        check_permissions_needed_for_resource_migration(source, destination, _discovery(), None)


def test_destination_permissions_follow_mapped_workspace_ids_and_missing_scopes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = MigrationConnection("source", "https://source", {})
    destination = MigrationConnection("destination", "https://destination", {})
    names = ("Lab", "Other", "New", "Empty")
    discovery = _discovery().model_copy(
        update={
            "workspaces": DiscoveredWorkspaces(
                source={name: Workspace(id=f"{name}-id", name=name) for name in names},
                selected=names,
            ),
            "files": FileDiscovery(
                files=tuple(DiscoveredFile(id=name, workspace=name) for name in names[:3])
            ),
            "test_monitor": TestMonitorDiscovery(
                products=(
                    DiscoveredProduct(id="other", workspace="Other"),
                    DiscoveredProduct(id="empty", workspace="Empty"),
                )
            ),
        }
    )
    mappings = {"Lab": "Shared", "Other": "Shared", "New": "Missing", "Empty": "Idle"}
    _setup_session_mock(
        monkeypatch,
        source_policies=_everything_allowed,
        destination_policies=[
            {
                "statements": [
                    {"actions": "workspace:Read", "resource": "*", "workspace": "*"},
                    {
                        "actions": ["file:Query", "file:Upload", "testmonitor:Create"],
                        "resource": "*",
                        "workspace": "shared-id",
                    },
                ]
            }
        ],
    )
    find_workspaces = MagicMock(
        return_value=[
            Workspace(id="shared-id", name="Shared"),
            Workspace(id="idle-id", name="Idle"),
        ]
    )
    monkeypatch.setattr(WorkspaceClient, "find_workspaces", find_workspaces)

    report = check_permissions_needed_for_resource_migration(
        source, destination, discovery, mappings
    )

    assert set(find_workspaces.call_args.args[0]) == {"Shared", "Missing", "Idle"}
    assert [
        (item.action, item.resource, item.workspace, item.workspace_id) for item in report.missing
    ] == [
        ("workspace:Create", "*", "*", "*"),
        ("file:Query", "*", "*", "*"),
        ("file:Upload", "*", "*", "*"),
        ("testmonitor:Create", "Product", "Idle", "idle-id"),
    ]


@pytest.mark.parametrize(
    "failure", ["missing-permission", "authorization-lookup", "workspace-lookup"]
)
def test_destination_preflight_failure_stops_before_workspace_sync(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    source = MigrationConnection("source", "https://source", {})
    destination = MigrationConnection("destination", "https://destination", {})
    source_context = {"policies": _everything_allowed}
    session = _Session(
        source_auth_response_payload=source_context,
        destination_auth_response_payload={
            "policies": [
                {"statements": [{"actions": "workspace:Read", "resource": "*", "workspace": "*"}]}
            ]
        },
        destination_failure="network" if failure == "authorization-lookup" else None,
    )
    monkeypatch.setattr(MigrationConnection, "create_session", lambda self, query_paths=(): session)
    if failure == "workspace-lookup":
        monkeypatch.setattr(
            WorkspaceClient, "find_workspaces", MagicMock(side_effect=requests.ConnectionError())
        )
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

    expected_error, error_type = {
        "missing-permission": ("required permissions are missing", click.ClickException),
        "authorization-lookup": ("Could not retrieve effective permissions", click.ClickException),
        "workspace-lookup": (None, requests.ConnectionError),
    }[failure]
    with pytest.raises(error_type, match=expected_error):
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
                        started_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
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
                        "resource": ["Result", "Step"],
                    },
                    {
                        "actions": ["testmonitor:Query"],
                        "workspace": "global",
                        "resource": ["Product"],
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
            set(),
        ),
    ],
)
def test_destination_workspace_permissions_match_scopes_and_resources(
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
                        started_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                    ),
                ),
            ),
        }
    )
    source_context = {"policies": _everything_allowed}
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


def test_feed_permissions_follow_planned_feed_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Feeds to create need feed:Create; feeds to reuse need only read and update."""
    _setup_session_mock(monkeypatch)
    source = MigrationConnection("source", "https://source", {})
    destination = MigrationConnection("destination", "https://destination", {})

    def feed(feed_id: str, workspace: str, action: str) -> DiscoveredFeed:
        return DiscoveredFeed(
            id=feed_id,
            name=feed_id,
            platform="windows",
            source_workspace=workspace,
            decision="include",
            reconciliation=FeedReconciliation(action=action),  # type: ignore[arg-type]
        )

    discovery = MigrationDiscovery(
        workspaces=DiscoveredWorkspaces(
            source={
                "Create": Workspace(id="create-id", name="Create"),
                "Reuse": Workspace(id="reuse-id", name="Reuse"),
                "Skip": Workspace(id="skip-id", name="Skip"),
            },
            selected=("Create", "Reuse", "Skip"),
        ),
        files=FileDiscovery(),
        test_monitor=TestMonitorDiscovery(),
        feeds=FeedDiscovery(
            feeds=(
                feed("a", "Create", "create"),
                feed("b", "Reuse", "reuse"),
                feed("c", "Skip", "accept_existing"),
            )
        ),
        assets=AssetDiscovery(),
    )

    requirements = _source_requirements_for_resource_migration(
        source, discovery
    ) + _destination_requirements_for_resource_migration(destination, discovery, None)

    assert sorted(
        (item.profile, item.action, item.workspace)
        for item in requirements
        if item.action.startswith("feed:")
    ) == [
        ("destination", "feed:Create", "*"),
        ("destination", "feed:Read", "*"),
        ("destination", "feed:Update", "*"),
        ("source", "feed:Read", "Create"),
        ("source", "feed:Read", "Reuse"),
    ]
