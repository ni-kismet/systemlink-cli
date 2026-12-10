"""Profile-bound queries for effective authorization permissions."""

from typing import List, Set

import click
import requests
from pydantic import field_validator

from slcli.migration.api import REQUEST_TIMEOUT_SECONDS, ApiModel
from slcli.migration.auth.models import PermissionsByWorkspace
from slcli.migration.connection import MigrationConnection


class _AuthStatement(ApiModel):
    actions: List[str]
    resource: List[str]
    workspace: str

    @field_validator("actions", "resource", mode="before")
    @classmethod
    def _normalize_strings(cls, value: object) -> object:
        return [value] if isinstance(value, str) else value


class _PolicyTemplate(ApiModel):
    statements: List[_AuthStatement]


class _PolicyResponse(ApiModel):
    policies: List[_PolicyTemplate]


class AuthClient:
    """Query effective permissions for a profile."""

    _relevant_resource_types: Set[str] = {"*", "Product", "Result", "Step", "user-id"}

    def __init__(
        self,
        connection: MigrationConnection,
    ) -> None:
        """Initialize a Auth query client."""
        self._url = f"{connection.base_url.rstrip('/')}/niauth/v1/auth"
        self._session = connection.create_session()
        self._profile_name = connection.profile_name

    def query_permissions(self) -> PermissionsByWorkspace:
        """Return effective permissions grouped by workspace and resource."""
        try:
            response = self._session.get(self._url, timeout=REQUEST_TIMEOUT_SECONDS)
            response.raise_for_status()
            payload = _PolicyResponse.model_validate(response.json())
        except ValueError as exc:
            raise click.ClickException(
                f"Invalid authorization response for profile '{self._profile_name}'."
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
                f"'{self._profile_name}' ({status})."
            ) from exc
        permissions: PermissionsByWorkspace = {}
        for policy in payload.policies:
            for statement in policy.statements:
                resource_actions = permissions.setdefault(statement.workspace, {})
                for resource in statement.resource:
                    if resource in self._relevant_resource_types:
                        resource_actions.setdefault(resource, set()).update(statement.actions)
        return permissions
