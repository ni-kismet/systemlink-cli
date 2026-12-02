"""Live destination user migration coverage."""

import os
import re
import uuid
from datetime import datetime, timedelta, timezone
import logging
from typing import Dict, List, NamedTuple, Optional, Union

import pytest
import requests

from slcli.migration.api import ApiModel, REQUEST_TIMEOUT_SECONDS
from slcli.migration.connection import MigrationConnection, resolve_migration_connection
from slcli.migration.users.client import PAGE_SIZE, AuthMapping, Policy, User, UserMigrationClient
from slcli.migration.users.discovery import discover_user_candidates
from slcli.migration.users.migration import apply_user_migrations
from slcli.migration.users.models import UserMigrationSelections, UserToMigrate
from slcli.migration.workspace_client import WorkspaceClient
from slcli.migration.workspaces import (
    MappedWorkspace,
    WorkspaceMapping,
    discover_workspaces,
)
from tests.e2e.migration_endpoints import resolve_endpoints
from tests.e2e.owned_resource_helpers import OWNER_PROPERTY, owner_properties

pytestmark = pytest.mark.e2e_migration

_logger = logging.getLogger(__name__)


class TestContext(NamedTuple):
    """Resources and selections used by the user migration test."""

    connection: MigrationConnection
    client: UserMigrationClient
    email: str
    owner: str
    workspace: MappedWorkspace
    selections: UserMigrationSelections


class _MappingWithId(AuthMapping):
    id: str


class _MappingPage(ApiModel):
    auth_mappings: List[_MappingWithId]


def test_migrate_user_and_create_auth_mapping() -> None:
    """Create and reuse a destination user and grant, then remove both."""
    cxt = _setup()

    with cxt.connection.create_session() as session:
        created_user_id: Optional[str] = None
        try:
            assert apply_user_migrations(cxt.connection.profile_name, cxt.selections) == 1
            created_user_id = _query_and_verify_user(cxt)
            _query_and_verify_auth_mapping(cxt, created_user_id)

            # Reapply the same migrations to ensure idempotency
            assert apply_user_migrations(cxt.connection.profile_name, cxt.selections) == 1
            assert _query_and_verify_user(cxt) == created_user_id
            _query_and_verify_auth_mapping(cxt, created_user_id)
        finally:
            _cleanup_user(cxt.client, session, cxt.connection.base_url, cxt.email, cxt.owner)


def test_user_discovery_handles_super_user() -> None:
    """Eligible Super Users get all workspaces; special users are excluded."""
    source_profile = os.getenv("SLCLI_E2E_SOURCE_PROFILE")
    if not source_profile:
        pytest.skip("SLCLI_E2E_SOURCE_PROFILE is not configured")

    connection = resolve_migration_connection(source_profile)
    workspace_discovery = discover_workspaces(WorkspaceClient(connection).query_workspaces(), None)
    workspace_mappings = WorkspaceMapping(
        workspaces=tuple(
            MappedWorkspace(
                source_name=workspace.name,
                source_id=workspace.id,
                destination_name=workspace.name,
                destination_id=workspace.id,
            )
            for workspace in workspace_discovery.source.values()
        )
    )
    client = UserMigrationClient(connection)
    users = client.query_users()
    policies = client.query_policies()
    super_user_ids = _verify_super_users_exist(users, policies)

    candidates = discover_user_candidates(
        users,
        policies,
        workspace_mappings,
    )

    assert all(candidate.user.type == "user" for candidate in candidates)
    assert all(candidate.workspaces for candidate in candidates)
    assert all((candidate.user.email or "").strip() != "-" for candidate in candidates)
    eligible_super_user_ids = {
        user.id for user in users if user.id in super_user_ids and (user.email or "").strip() != "-"
    }
    discovered_super_users = {
        candidate.user.id: candidate
        for candidate in candidates
        if candidate.user.id in super_user_ids
    }
    assert set(discovered_super_users) == eligible_super_user_ids
    assert all(
        candidate.workspaces == workspace_mappings.workspaces
        for candidate in discovered_super_users.values()
    )


def _verify_super_users_exist(users: List[User], policies: List[Policy]) -> set[str]:
    super_user_policy_ids = {
        policy.id
        for policy in policies
        if policy.built_in and policy.name.casefold() == "super user"
    }
    assert super_user_policy_ids, "Expected source SLS to have a built-in Super User policy"

    super_user_ids = {
        user.id
        for user in users
        if user.type.casefold() == "user" and super_user_policy_ids.intersection(user.policies)
    }
    assert super_user_ids, "Expected source SLS to have at least one Super User"

    return super_user_ids


def _setup() -> TestContext:
    endpoints = resolve_endpoints()
    connection = endpoints.destination
    assert not connection.readonly, "Destination profile must permit writes"
    client = UserMigrationClient(connection)
    owner = uuid.uuid4().hex
    email = f"slcli-migration-e2e-{owner}@example.invalid"
    assert not [
        user
        for user in client.query_users(include_inactive=True)
        if user.email and user.email.strip().casefold() == email.casefold()
    ], "Test email already exists on the destination"

    workspace = MappedWorkspace(
        source_name="source",
        source_id="source",
        destination_name=endpoints.destination_workspace,
        destination_id=endpoints.destination_workspace_id,
    )
    selections = UserMigrationSelections(
        users=[
            UserToMigrate(
                user=User(
                    id="source-user",
                    type="user",
                    first_name="Migration E2E",
                    last_name="Test",
                    email=email,
                    properties=owner_properties(owner),
                ),
                workspaces=(workspace,),
            )
        ]
    )
    return TestContext(
        connection=connection,
        client=client,
        email=email,
        owner=owner,
        workspace=workspace,
        selections=selections,
    )


def _query_and_verify_user(cxt: TestContext) -> str:
    matches = [
        user
        for user in cxt.client.query_users(include_inactive=True)
        if user.email and user.email.strip().casefold() == cxt.email.casefold()
    ]
    assert len(matches) == 1
    assert matches[0].properties.get(OWNER_PROPERTY) == cxt.owner
    return matches[0].id


def _query_and_verify_auth_mapping(cxt: TestContext, user_id: str) -> None:
    num_grants = sum(
        1
        for mapping in cxt.client.query_auth_mappings()
        if mapping.type == "user-id"
        and mapping.selector.key == "user-id"
        and mapping.selector.value == user_id
        and mapping.workspace == cxt.workspace.destination_id
    )
    assert num_grants == 1


def _cleanup_user(
    client: UserMigrationClient,
    session: requests.Session,
    base_url: str,
    email: str,
    owner: str,
) -> None:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=4)
    users_to_delete = [
        user
        for user in client.query_users(include_inactive=True)
        if _should_delete_user(user, email, owner, cutoff)
    ]
    user_ids = {user.id for user in users_to_delete}
    mappings_to_delete = [
        mapping
        for mapping in _fetch_all_auth_mappings(session, base_url)
        if mapping.type == "user-id"
        and mapping.selector.key == "user-id"
        and mapping.selector.value in user_ids
    ]
    # Delete all auth mappings that are associated with the users to delete
    for mapping in mappings_to_delete:
        response = session.delete(
            f"{base_url}/niuser/v1/auth-mappings/{mapping.id}", timeout=REQUEST_TIMEOUT_SECONDS
        )
        response.raise_for_status()
    # Delete the users themselves
    for user in users_to_delete:
        response = session.delete(
            f"{base_url}/niuser/v1/users/{user.id}", timeout=REQUEST_TIMEOUT_SECONDS
        )
        response.raise_for_status()


def _should_delete_user(
    user: User,
    include_email: str,
    include_owner: str,
    include_created_before: datetime,
) -> bool:
    if (
        user.email
        and user.email.strip().casefold() == include_email.casefold()
        and user.properties.get(OWNER_PROPERTY) == include_owner
    ):
        return True
    return (
        user.properties.get(OWNER_PROPERTY) != None
        and user.created != None
        and datetime.fromisoformat(user.created) <= include_created_before
    )   


def _fetch_all_auth_mappings(session: requests.Session, base_url: str) -> List[_MappingWithId]:
    mappings: List[_MappingWithId] = []
    skip = 0
    while True:
        params: Dict[str, Union[str, int]] = {"type": "user-id", "take": PAGE_SIZE, "skip": skip}
        response = session.get(
            f"{base_url}/niuser/v1/auth-mappings",
            params=params,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        page = _MappingPage.model_validate(response.json())
        mappings.extend(page.auth_mappings)
        if len(page.auth_mappings) < PAGE_SIZE:
            break
        skip += len(page.auth_mappings)
    return mappings
