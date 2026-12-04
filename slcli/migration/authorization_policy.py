"""Fetch and evaluate effective SystemLink authorization policies."""

import re
from typing import Any, Dict, Iterable, Iterator

import click
import requests

from slcli.migration.api import REQUEST_TIMEOUT_SECONDS
from slcli.migration.connection import MigrationConnection

AUTH_PATH = "/niauth/v1/auth"


def fetch_policy(connection: MigrationConnection) -> Dict[str, Any]:
    """Fetch the effective authorization context for a profile."""
    try:
        response = connection.create_session().get(
            f"{connection.base_url.rstrip('/')}{AUTH_PATH}",
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("policies"), list):
            raise ValueError("The authorization response does not contain policies")
    except ValueError as exc:
        raise click.ClickException(
            f"Invalid authorization response for profile '{connection.profile_name}'."
        ) from exc
    except requests.RequestException as exc:
        error_response = exc.response
        status = (
            f"HTTP {error_response.status_code}"
            if error_response is not None
            else type(exc).__name__
        )
        raise click.ClickException(
            f"Could not retrieve effective permissions for profile "
            f"'{connection.profile_name}' ({status})."
        ) from exc
    return payload


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        yield from (item for item in value if isinstance(item, str))


def _statements(context: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
    for policy in context["policies"]:
        if not isinstance(policy, dict):
            continue
        statements = policy.get("statements", [])
        if isinstance(statements, list):
            yield from (statement for statement in statements if isinstance(statement, dict))


def _matches(pattern: str, value: str, *, ignore_case: bool = False) -> bool:
    expression = re.escape(pattern).replace(r"\*", ".*")
    flags = re.DOTALL | (re.IGNORECASE if ignore_case else 0)
    return re.fullmatch(expression, value, flags=flags) is not None


def grants(context: Dict[str, Any], action: str, workspace: str, resource: str = "*") -> bool:
    """Return whether a policy grants an action on a resource in a workspace."""
    for statement in _statements(context):
        actions = _strings(statement.get("actions"))
        workspaces = _strings(statement.get("workspace", "*"))
        resources = tuple(_strings(statement.get("resource", "*")))
        if (
            any(_matches(pattern, action, ignore_case=True) for pattern in actions)
            and any(_matches(pattern, workspace, ignore_case=True) for pattern in workspaces)
            and (not resources or any(_matches(pattern, resource) for pattern in resources))
        ):
            return True
    return False


def available_in_any_workspace(context: Dict[str, Any], action: str, resource: str = "*") -> bool:
    """Return whether an action and resource are granted in at least one workspace."""
    for statement in _statements(context):
        resources = tuple(_strings(statement.get("resource", "*")))
        if any(
            _matches(pattern, action, ignore_case=True)
            for pattern in _strings(statement.get("actions"))
        ) and (not resources or any(_matches(pattern, resource) for pattern in resources)):
            return True
    return False


def has_action(context: Dict[str, Any], action: str) -> bool:
    """Return whether any statement grants the action, regardless of scope."""
    return any(
        _matches(pattern, action, ignore_case=True)
        for statement in _statements(context)
        for pattern in _strings(statement.get("actions"))
    )
