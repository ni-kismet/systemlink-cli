"""Tests for the migration diff flow."""

import pytest

from slcli.migration.auth.client import AuthClient
from slcli.migration.connection import MigrationConnection
from slcli.migration.diff import UnreadableSource
from slcli.migration.flows.diff import find_unreadable_source
from slcli.migration.workspace_client import Workspace
from slcli.migration.workspaces import DiscoveredWorkspaces


def test_unreadable_source_names_each_compared_resource_without_query_permission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing feed access is ignored, because a diff does not compare feeds."""
    monkeypatch.setattr(
        AuthClient,
        "query_permissions",
        lambda self: {
            "open-id": {"*": {"workspace:Read", "file:Query", "testmonitor:Query"}},
            "partial-id": {"*": {"workspace:Read", "file:Query"}},
        },
    )
    workspaces = DiscoveredWorkspaces(
        source={
            "Open": Workspace(id="open-id", name="Open"),
            "Partial": Workspace(id="partial-id", name="Partial"),
        },
        selected=("Open", "Partial"),
    )

    unreadable = find_unreadable_source(
        MigrationConnection("source", "https://source", {}), workspaces
    )

    assert unreadable == (
        UnreadableSource(resource="results", workspace="Partial"),
        UnreadableSource(resource="products"),
    )
