"""Shared helpers for user migration tests."""

from pathlib import Path
from types import SimpleNamespace
from typing import Iterator, List, Optional, Tuple

import pytest
import questionary
from prefect.settings import temporary_settings
from prefect.testing.utilities import prefect_test_harness

from slcli.migration.connection import MigrationConnection
from slcli.migration.users.client import AuthMapping, AuthMappingSelector, Policy, User
from slcli.migration.users.migration import apply_user_migrations
from slcli.migration.users.models import UserMigrationSelections, UserToMigrate
from slcli.migration.users.select_task import select_users_task
from slcli.migration.workspaces import MappedWorkspace, WorkspaceMapping


def make_mapping() -> WorkspaceMapping:
    """Return a two-workspace mapping for user migration tests."""
    return WorkspaceMapping(
        workspaces=(
            MappedWorkspace(
                source_name="Lab1",
                source_id="source-lab1",
                destination_name="Lab1",
                destination_id="destination-lab1",
            ),
            MappedWorkspace(
                source_name="Lab2",
                source_id="source-lab2",
                destination_name="New Lab2",
                destination_id="destination-lab2",
            ),
        )
    )


class FakeClient:
    """In-memory client for user migration tests."""

    def __init__(
        self,
        users: List[User],
        policies: Optional[List[Policy]] = None,
        mappings: Optional[List[AuthMapping]] = None,
        template_id: Optional[str] = "collaborator-template",
    ) -> None:
        """Initialize users, policies, mappings, and the collaborator template."""
        self.users = users
        self.policies = policies or []
        self.mappings = mappings or []
        self.template_id = template_id
        self.readonly = False
        self.user_query_options: List[bool] = []
        self.created_users: List[User] = []
        self.created_mappings: List[Tuple[str, str, str]] = []

    def query_users(self, include_inactive: bool = False) -> List[User]:
        """Return users and record the query options."""
        self.user_query_options.append(include_inactive)
        return self.users

    def query_policies(self) -> List[Policy]:
        """Return the configured policies."""
        return self.policies

    def query_auth_mappings(self) -> List[AuthMapping]:
        """Return the configured auth mappings."""
        return self.mappings

    def collaborator_template_id(self) -> Optional[str]:
        """Return the configured collaborator template ID."""
        return self.template_id

    def create_user(self, source_user: User) -> str:
        """Record a user creation and add it to the destination."""
        self.created_users.append(source_user)
        self.users.append(User(id="created-user", type="user", email=source_user.email))
        return "created-user"

    def create_auth_mapping(self, user_id: str, workspace_id: str, template_id: str) -> None:
        """Record a workspace grant and add it to the destination."""
        self.created_mappings.append((user_id, workspace_id, template_id))
        self.mappings.append(
            AuthMapping(
                type="user-id",
                selector=AuthMappingSelector(key="user-id", value=user_id),
                workspace=workspace_id,
            )
        )


def make_source_user() -> User:
    """Return a source user with metadata and workspace policies."""
    return User(
        id="source-user",
        type="user",
        first_name="Alex",
        last_name="Johnson",
        email="Alex@example.com",
        keywords=["operator"],
        properties={"department": "test"},
        policies=["policy-1", "policy-2"],
    )


def make_policies() -> List[Policy]:
    """Return the source Super User and workspace policies."""
    return [
        Policy(id="super-user", name="Super User", built_in=True),
        Policy(
            id="policy-1",
            name="Lab1",
            template_id="source-template",
            workspace="source-lab1",
        ),
        Policy(
            id="policy-2",
            name="Lab2",
            template_id="source-template",
            workspace="source-lab2",
        ),
    ]


def patch_clients(
    monkeypatch: pytest.MonkeyPatch,
    source: FakeClient,
    destination: FakeClient,
    selected_ids: List[str],
) -> None:
    """Patch migration clients and select the specified users."""
    source_connection = MigrationConnection("source", "https://source", {})
    destination_connection = MigrationConnection("destination", "https://destination", {})
    clients = {"source": source, "destination": destination}
    for module in ("select_task", "migration"):
        monkeypatch.setattr(
            f"slcli.migration.users.{module}.resolve_migration_connection",
            lambda profile: (source_connection if profile == "source" else destination_connection),
        )
        monkeypatch.setattr(
            f"slcli.migration.users.{module}.UserMigrationClient",
            lambda connection: clients[connection.profile_name],
        )

    def checkbox(
        _message: str, *, choices: List[questionary.Choice], instruction: str
    ) -> SimpleNamespace:
        return SimpleNamespace(
            ask=lambda: [
                choice.value
                for choice in choices
                if not isinstance(choice, questionary.Separator)
                and isinstance(choice.value, UserToMigrate)
                and choice.value.user.id in selected_ids
            ]
        )

    monkeypatch.setattr("slcli.migration.users.select.questionary.checkbox", checkbox)


def perform_review(
    monkeypatch: pytest.MonkeyPatch,
    source: FakeClient,
    destination: FakeClient,
    selected_ids: List[str],
    mapping: Optional[WorkspaceMapping] = None,
) -> UserMigrationSelections:
    """Review the specified source users using fake clients."""
    patch_clients(monkeypatch, source, destination, selected_ids)
    return select_users_task.fn("source", mapping if mapping is not None else make_mapping())


def run_migration(
    monkeypatch: pytest.MonkeyPatch,
    source: FakeClient,
    destination: FakeClient,
    selected_ids: List[str],
    mapping: Optional[WorkspaceMapping] = None,
) -> int:
    """Review and migrate the specified users using fake clients."""
    review = perform_review(monkeypatch, source, destination, selected_ids, mapping)
    return apply_user_migrations("destination", review)


@pytest.fixture
def prefect_results(tmp_path: Path) -> Iterator[None]:
    """Run Prefect with a per-test result store so cached reviews never leak between tests.

    The store exists up front, as in a real run. On Windows, a result path resolved while
    a concurrent task creates the store can keep an extended-length prefix that Prefect
    rejects as outside the store.
    """
    results = tmp_path / "results"
    results.mkdir()
    with (
        prefect_test_harness(),
        temporary_settings(updates={"results.local_storage_path": str(results)}),
    ):
        yield
