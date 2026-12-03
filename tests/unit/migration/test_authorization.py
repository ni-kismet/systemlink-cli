"""Tests for migration permission preflight."""

from datetime import datetime, timezone
from typing import Any, Dict, List

import pytest

from slcli.migration.authorization import (
    _grants,
    _requirements,
    check_discovery_permissions,
    check_migration_permissions,
)
from slcli.migration.connection import MigrationConnection
from slcli.migration.files.models import DiscoveredFile, FileDiscovery
from slcli.migration.state import MigrationDiscovery
from slcli.migration.testmonitor.models import (
    DiscoveredProduct,
    DiscoveredResult,
    TestMonitorDiscovery,
)
from slcli.migration.workspace_client import Workspace
from slcli.migration.workspaces import discover_workspaces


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
                        "actions": ["testresult:*"],
                        "resource": ["*"],
                        "workspace": ["workspace-1"],
                    }
                ]
            }
        ]
    }

    assert _grants(context, "testresult:Read", "workspace-1")
    assert not _grants(context, "testresult:Create", "workspace-2")
    assert not _grants(context, "testproduct:Read", "workspace-1")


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

    assert {item.action for item in report.missing} == {
        "workspace:Read",
        "testproduct:Read",
        "testresult:Read",
        "file:Read",
    }
    assert not report.source_can_list_all_workspaces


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
                                    "testproduct:Read",
                                    "testresult:Read",
                                    "file:Read",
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
    assert not report.source_can_list_all_workspaces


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

    assert {(item.profile, item.action, item.workspace) for item in requirements} == {
        ("source", "workspace:Read", "Lab"),
        ("source", "testproduct:Read", "Lab"),
        ("source", "testresult:Read", "Lab"),
        ("source", "teststep:Read", "Lab"),
        ("source", "file:Read", "Lab"),
        ("destination", "workspace:Read", "Lab"),
        ("destination", "file:Read", "(all)"),
        ("destination", "testproduct:Create", "Lab"),
        ("destination", "testresult:Create", "Lab"),
        ("destination", "testresult:Update", "Lab"),
        ("destination", "teststep:Create", "Lab"),
        ("destination", "file:Create", "Lab"),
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
                            "testproduct:Read",
                            "testresult:Read",
                            "file:Read",
                            "teststep:Read",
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
    assert report.source_can_list_all_workspaces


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

    report = check_migration_permissions(source, destination, _discovery(), None)

    assert not report.missing
    assert any("limited" in finding.reason for finding in report.unverified)
