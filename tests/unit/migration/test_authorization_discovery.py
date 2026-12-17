"""Tests for discovery permission preflight."""

from typing import Any

import click
import pytest

from slcli.migration.auth.requirements import check_permissions_needed_for_discovery
from slcli.migration.connection import MigrationConnection
from slcli.migration.workspace_client import Workspace
from slcli.migration.workspaces import DiscoveredWorkspaces
from tests.unit.migration.test_authorization_common import _Session


def _setup_discovery_permissions(
    monkeypatch: pytest.MonkeyPatch, workspace_id: str | None, include_global: bool = True
) -> MigrationConnection:
    all_discovery_permissions_policy = {
        "statements": [
            {
                "actions": [
                    "workspace:Read",
                    "testmonitor:Query",
                    "file:Query",
                    "feed:Read",
                ],
                "resource": ["*"],
                "workspace": workspace_id,
            },
        ],
    }
    if include_global:
        all_discovery_permissions_policy["statements"].append(
            {
                "actions": ["testmonitor:Query"],
                "resource": ["Product"],
                "workspace": "global",
            }
        )
    auth_response_payload = {"policies": [all_discovery_permissions_policy] if workspace_id else []}
    session = _Session(
        source_auth_response_payload=auth_response_payload,
    )
    monkeypatch.setattr(MigrationConnection, "create_session", lambda self, query_paths=(): session)
    return MigrationConnection("source", "https://source", {})


def _setup_with_auth_failure(monkeypatch: pytest.MonkeyPatch, failure: str) -> MigrationConnection:
    session = _Session(
        source_auth_response_payload={},
        source_failure=failure,
    )
    monkeypatch.setattr(MigrationConnection, "create_session", lambda self, query_paths=(): session)
    return MigrationConnection("source", "https://source", {})


def test_check_permissions_needed_for_discovery_reports_missing_query_permissions_for_workspace_file_result_and_product(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _setup_discovery_permissions(monkeypatch, None)
    workspaces = DiscoveredWorkspaces(
        source={"Lab": Workspace(id="workspace-1", name="Lab")},
        selected=tuple(["Lab"]),
    )

    report = check_permissions_needed_for_discovery(source, workspaces, ["Lab"])

    assert {(item.action, item.resource, item.workspace_id) for item in report.missing} == {
        ("workspace:Read", "*", "workspace-1"),
        ("testmonitor:Query", "Product", "global"),
        ("testmonitor:Query", "Result", "workspace-1"),
        ("file:Query", "*", "workspace-1"),
        ("feed:Read", "*", "workspace-1"),
    }
    assert not report.might_silently_omit_workspaces


def test_check_permissions_needed_for_discovery_reports_missing_permissions_for_missing_explicit_mapped_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _setup_discovery_permissions(monkeypatch, "workspace-1")
    workspaces = DiscoveredWorkspaces(
        source={
            "Lab": Workspace(id="workspace-1", name="Lab"),
            "Other": Workspace(id="workspace-2", name="Other"),
        },
        selected=tuple(["Lab", "Other"]),
    )

    report = check_permissions_needed_for_discovery(source, workspaces, ["Lab", "Other"])

    assert {(item.action, item.resource, item.workspace) for item in report.missing} == {
        ("workspace:Read", "*", "Other"),
        ("testmonitor:Query", "Result", "Other"),
        ("file:Query", "*", "Other"),
        ("feed:Read", "*", "Other"),
    }
    assert not report.might_silently_omit_workspaces


def test_workspace_product_grant_does_not_satisfy_global_discovery_requirement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _setup_discovery_permissions(monkeypatch, "workspace-1", include_global=False)
    workspaces = DiscoveredWorkspaces(
        source={"Lab": Workspace(id="workspace-1", name="Lab")},
        selected=("Lab",),
    )

    report = check_permissions_needed_for_discovery(source, workspaces, ["Lab"])

    assert [(item.action, item.resource, item.workspace_id) for item in report.missing] == [
        ("testmonitor:Query", "Product", "global")
    ]


@pytest.mark.parametrize(("workspace_explicitly_mapped"), [False, True])
def test_check_permissions_needed_for_discovery_sets_workspace_warning_flag_properly(
    monkeypatch: pytest.MonkeyPatch,
    workspace_explicitly_mapped: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = _setup_discovery_permissions(monkeypatch, "workspace-1")
    workspaces = DiscoveredWorkspaces(
        source={"Lab": Workspace(id="workspace-1", name="Lab")},
        selected=tuple(["Lab"]),
    )
    explicit_mapping = ["Lab"] if workspace_explicitly_mapped else None
    report = check_permissions_needed_for_discovery(source, workspaces, explicit_mapping)

    assert not report.missing
    assert report.might_silently_omit_workspaces is (not workspace_explicitly_mapped)


def test_check_permissions_needed_for_discovery_sets_workspace_warning_flag_when_no_workspaces_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _setup_discovery_permissions(monkeypatch, None)

    report = check_permissions_needed_for_discovery(source, DiscoveredWorkspaces(), None)

    assert [(item.action, item.resource, item.workspace_id) for item in report.missing] == [
        ("testmonitor:Query", "Product", "global")
    ]
    assert report.might_silently_omit_workspaces


@pytest.mark.parametrize("failure", ["http", "network", "malformed", "invalid-json"])
def test_check_permissions_failure_throws(monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    source = _setup_with_auth_failure(monkeypatch, failure)
    workspaces = DiscoveredWorkspaces(
        source={"Lab": Workspace(id="workspace-1", name="Lab")},
        selected=tuple(["Lab"]),
    )

    with pytest.raises(click.ClickException) as raised:
        check_permissions_needed_for_discovery(source, workspaces, None)

    assert "source" in str(raised.value)
    detail = {
        "http": "HTTP 403",
        "network": "ConnectionError",
        "malformed": "Invalid authorization response",
        "invalid-json": "Invalid authorization response",
    }[failure]
    assert detail in str(raised.value)


@pytest.mark.parametrize(
    "statement",
    [
        {"actions": "*", "resource": "*", "workspace": "*"},
        {"actions": ["*"], "resource": ["*"], "workspace": "*"},
    ],
)
def test_authorization_response_accepts_single_and_multiple_actions_and_resources(
    monkeypatch: pytest.MonkeyPatch, statement: dict[str, Any]
) -> None:
    session = _Session(source_auth_response_payload={"policies": [{"statements": [statement]}]})
    monkeypatch.setattr(MigrationConnection, "create_session", lambda self, query_paths=(): session)
    source = MigrationConnection("source", "https://source", {})
    workspaces = DiscoveredWorkspaces(
        source={"Lab": Workspace(id="workspace-1", name="Lab")},
        selected=("Lab",),
    )

    report = check_permissions_needed_for_discovery(source, workspaces, None)

    assert not report.missing
    assert not report.might_silently_omit_workspaces


@pytest.mark.parametrize(
    "policy",
    [
        {"statements": [{"actions": ["*"], "resource": ["*"]}]},
        {"statements": [{"action": "*", "resource": "*", "workspace": "*"}]},
        {"statements": [{"actions": ["*", 1], "resource": "*", "workspace": "*"}]},
        {"statements": "invalid"},
    ],
)
def test_malformed_nested_authorization_response_is_reported(
    monkeypatch: pytest.MonkeyPatch, policy: dict[str, Any]
) -> None:
    session = _Session(source_auth_response_payload={"policies": [policy]})
    monkeypatch.setattr(MigrationConnection, "create_session", lambda self, query_paths=(): session)
    source = MigrationConnection("source", "https://source", {})

    with pytest.raises(
        click.ClickException, match="Invalid authorization response for profile 'source'"
    ):
        check_permissions_needed_for_discovery(source, DiscoveredWorkspaces(), None)
