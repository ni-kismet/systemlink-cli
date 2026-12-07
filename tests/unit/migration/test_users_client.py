"""Tests for the user migration API client."""

from typing import Dict
from unittest.mock import MagicMock

import pytest
import requests

from slcli.migration.connection import MigrationConnection
from slcli.migration.users.client import Policy, UserMigrationClient
from slcli.migration.users.discovery import discover_user_candidates
from tests.unit.migration.users_test_helpers import make_mapping, make_source_user


@pytest.mark.parametrize("include_inactive", [False, True])
def test_query_users_retrieves_all_pages(include_inactive: bool) -> None:
    """Source and destination queries fetch all pages of users."""
    first = MagicMock()
    first.json.return_value = {
        "users": [
            {
                "id": "user-1",
                "type": "user",
                "firstName": "Alex",
                "policies": ["policy-1"],
                "created": "2025-10-08T14:58:41.640Z",
                "updated": "2025-10-09T08:00:00.000Z",
            }
        ],
        "continuationToken": "next",
    }
    second = MagicMock()
    second.json.return_value = {
        "users": [{"id": "user-2", "type": "user", "firstName": "Blair"}],
        "continuationToken": None,
    }
    session = MagicMock()
    session.post.side_effect = [first, second]
    client = UserMigrationClient(
        MigrationConnection("source", "https://source", {}),
        session=session,
        write_session=MagicMock(),
    )

    users = client.query_users(include_inactive=include_inactive)

    assert [user.id for user in users] == ["user-1", "user-2"]
    assert users[0].first_name == "Alex"
    assert users[0].created == "2025-10-08T14:58:41.640Z"
    assert users[0].updated == "2025-10-09T08:00:00.000Z"
    assert users[1].created is None
    expected: Dict[str, object] = {"take": 100}
    if not include_inactive:
        expected["filter"] = 'status = "active"'
    assert session.post.call_args_list[0].kwargs["json"] == expected
    assert session.post.call_args_list[1].kwargs["json"]["continuationToken"] == "next"
    assert ("filter" in session.post.call_args_list[1].kwargs["json"]) is not include_inactive


def test_query_users_excludes_service_accounts() -> None:
    """Service account users are not returned."""
    response = MagicMock()
    response.json.return_value = {
        "users": [
            {"id": "not-service", "policies": ["super-user"]},
            {"id": "service", "type": "service", "policies": ["super-user"]},
        ]
    }
    session = MagicMock()
    session.post.return_value = response
    client = UserMigrationClient(
        MigrationConnection("source", "https://source", {}),
        session=session,
        write_session=MagicMock(),
    )

    candidates = discover_user_candidates(
        client.query_users(),
        [Policy(id="super-user", name="Super User", built_in=True)],
        make_mapping(),
    )

    assert [candidate.user.id for candidate in candidates] == ["not-service"]


def test_query_users_http_errors_are_reported() -> None:
    """HTTP failures propagate rather than being interpreted as no users."""
    response = requests.Response()
    response.status_code = 403
    session = MagicMock()
    session.post.return_value = response
    client = UserMigrationClient(
        MigrationConnection("source", "https://source", {}),
        session=session,
        write_session=MagicMock(),
    )

    with pytest.raises(requests.HTTPError):
        client.query_users()


def test_query_policies_retrieves_all_pages() -> None:
    """All policy pages are fetched."""
    first = MagicMock()
    first.json.return_value = {
        "policies": [{"id": f"policy-{index}", "name": "Policy"} for index in range(100)]
    }
    second = MagicMock()
    second.json.return_value = {"policies": [{"id": "last-policy", "name": "Last"}]}
    session = MagicMock()
    session.get.side_effect = [first, second]
    client = UserMigrationClient(
        MigrationConnection("source", "https://source", {}),
        session=session,
        write_session=MagicMock(),
    )

    policies = client.query_policies()

    assert len(policies) == 101
    assert session.get.call_args_list[1].kwargs["params"]["skip"] == 100


def test_query_auth_mappings_retrieves_all_pages() -> None:
    """All pages of user-ID auth-mappings are fetched."""
    first = MagicMock()
    first.json.return_value = {
        "authMappings": [
            {
                "type": "user-id",
                "selector": {"key": "user-id", "value": f"user-{index}"},
                "workspace": "workspace-1",
            }
            for index in range(100)
        ]
    }
    second = MagicMock()
    second.json.return_value = {
        "authMappings": [
            {
                "type": "user-id",
                "selector": {"key": "user-id", "value": "last-user"},
                "workspace": "workspace-2",
            }
        ]
    }
    session = MagicMock()
    session.get.side_effect = [first, second]
    client = UserMigrationClient(
        MigrationConnection("source", "https://source", {}),
        session=session,
        write_session=MagicMock(),
    )

    mappings = client.query_auth_mappings()

    assert len(mappings) == 101
    assert mappings[0].selector.value == "user-0"
    assert mappings[-1].selector.value == "last-user"
    assert session.get.call_args_list[0].kwargs["params"] == {
        "type": "user-id",
        "take": 100,
        "skip": 0,
    }
    assert session.get.call_args_list[1].kwargs["params"] == {
        "type": "user-id",
        "take": 100,
        "skip": 100,
    }


def test_create_user_passes_expected_arguments_to_endpoint() -> None:
    """The endpoint receives the expected identity and metadata fields."""
    connection = MigrationConnection("destination", "https://destination", {})
    write_session = MagicMock()
    write_session.post.return_value.json.return_value = {"id": "created-id"}
    client = UserMigrationClient(connection, MagicMock(), write_session)

    user_id = client.create_user(make_source_user())

    assert user_id == "created-id"
    assert write_session.post.call_args.kwargs["json"] == {
        "type": "user",
        "firstName": "Alex",
        "lastName": "Johnson",
        "email": "Alex@example.com",
        "phone": "",
        "niuaId": "Alex@example.com",
        "login": "",
        "policies": [],
        "keywords": ["operator"],
        "properties": {"department": "test"},
    }


def test_create_auth_mapping_passes_expected_arguments_to_endpoint() -> None:
    """The correct selector, policy template, and workspace are passed to the endpoint."""
    connection = MigrationConnection("destination", "https://destination", {})
    write_session = MagicMock()
    client = UserMigrationClient(connection, MagicMock(), write_session)

    client.create_auth_mapping("user-id", "workspace-id", "collaborator-template")

    assert write_session.post.call_args.args[0] == ("https://destination/niuser/v1/auth-mappings")
    assert write_session.post.call_args.kwargs["json"] == {
        "type": "user-id",
        "selector": {"key": "user-id", "value": "user-id"},
        "policyTemplateId": "collaborator-template",
        "workspace": "workspace-id",
    }
