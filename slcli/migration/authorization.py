"""Preflight migration permissions using each profile's effective auth context."""

import re
from typing import Any, Dict, Iterable, Iterator, List, Optional, Set

import click
import requests

from slcli.migration.api import REQUEST_TIMEOUT_SECONDS
from slcli.migration.authorization_report import (
    MigrationPermissionReport,
    PermissionRequirement,
)
from slcli.migration.connection import MigrationConnection
from slcli.migration.state import MigrationDiscovery
from slcli.migration.users.models import UserMigrationSelections
from slcli.migration.workspaces import (
    DiscoveredWorkspaces,
    destination_names,
)

AUTH_PATH = "/niauth/v1/auth"

_ActionsByResource = Dict[str, Set[str]]
_PermissionsByWorkspace = Dict[str, _ActionsByResource]

_relevant_resource_types: Set[str] = {"*", "Product", "Result", "Step", "user-id"}


def check_permissions_needed_for_discovery(
    source: MigrationConnection,
    workspaces: DiscoveredWorkspaces,
    explicit_workspace_selection: Optional[List[str]],
) -> MigrationPermissionReport:
    """Check source-read permissions after workspace discovery and before resource discovery."""
    requirements: List[PermissionRequirement] = []
    for name in workspaces.selected:
        _add(
            requirements,
            source,
            name,
            workspaces.source[name].id,
            "workspace:Read",
            "*",
        )
        _add(
            requirements,
            source,
            name,
            workspaces.source[name].id,
            "testmonitor:Query",
            "Product",
        )
        _add(
            requirements,
            source,
            name,
            workspaces.source[name].id,
            "testmonitor:Query",
            "Result",
        )
        _add(requirements, source, name, workspaces.source[name].id, "file:Query", "*")
    source_permissions = _fetch_permissions_for_profile(source)
    missing = _evaluate(requirements, source_permissions)

    given_specific_workspaces = explicit_workspace_selection is not None
    have_generic_workspace_read_access = _grants(source_permissions, "workspace:Read", "*")
    return MigrationPermissionReport(
        missing=tuple(missing),
        might_silently_omit_workspaces=not given_specific_workspaces
        and not have_generic_workspace_read_access,
    )


def check_permissions_needed_for_resource_migration(
    source: MigrationConnection,
    destination: MigrationConnection,
    discovery: MigrationDiscovery,
    explicit_workspace_mappings: Optional[Dict[str, str]],
) -> MigrationPermissionReport:
    """Check policy actions required by the discovered migration before writes."""
    source_requirements = _source_requirements(source, discovery)
    source_permissions = _fetch_permissions_for_profile(source)
    missing = _evaluate(source_requirements, source_permissions)

    destination_requirements = _destination_requirements(
        destination,
        discovery,
        explicit_workspace_mappings,
    )
    destination_permissions = _fetch_permissions_for_profile(destination)
    missing.extend(_evaluate(destination_requirements, destination_permissions))

    given_specific_workspaces = explicit_workspace_mappings is not None
    have_generic_workspace_read_access = _grants(source_permissions, "workspace:Read", "*")
    return MigrationPermissionReport(
        missing=tuple(missing),
        might_silently_omit_workspaces=not given_specific_workspaces
        and not have_generic_workspace_read_access,
    )


def check_permissions_needed_for_user_migration(
    destination: MigrationConnection,
    selections: UserMigrationSelections,
) -> MigrationPermissionReport:
    """Check selected user operations before creating users or workspace grants."""
    if not selections.users:
        return MigrationPermissionReport()

    destination_permissions = _fetch_permissions_for_profile(destination)
    workspaces = {
        workspace.destination_id: workspace
        for user in selections.users
        for workspace in user.workspaces
    }
    assert workspaces, "There should be no way to get here without any workspaces"

    requirements: List[PermissionRequirement] = []
    _add(requirements, destination, "", "global", "user:Read")
    _add(requirements, destination, "", "global", "policy:Read")
    _add(
        requirements,
        destination,
        "",
        "global",
        "policy-template:Read",
    )
    _add(requirements, destination, "", "global", "user:Create")

    for workspace in workspaces.values():
        _add(
            requirements,
            destination,
            workspace.destination_name,
            workspace.destination_id,
            "auth-mapping:Read",
            "user-id",
        )
        _add(
            requirements,
            destination,
            workspace.destination_name,
            workspace.destination_id,
            "auth-mapping:Create",
            "user-id",
        )
    missing = _evaluate(requirements, destination_permissions)
    return MigrationPermissionReport(
        missing=tuple(missing),
    )


def _source_requirements(
    source: MigrationConnection,
    discovery: MigrationDiscovery,
) -> List[PermissionRequirement]:
    selected = discovery.workspaces.selected
    result_workspaces = {result.workspace for result in discovery.test_monitor.results}
    file_workspaces = {file.workspace for file in discovery.files.files}
    requirements: List[PermissionRequirement] = []

    _add(requirements, source, "", "global", "user:Read")
    _add(requirements, source, "", "global", "policy:Read")

    for workspace_name in selected:

        def add(action: str, resource: str = "*") -> None:
            workspace_id = discovery.workspaces.source[workspace_name].id
            _add(
                requirements,
                source,
                workspace_name,
                workspace_id,
                action,
                resource,
            )

        add("workspace:Read")
        add("testmonitor:Query", "Product")
        add("testmonitor:Query", "Result")
        if workspace_name in result_workspaces:
            add("testmonitor:Query", "Step")
        add("file:Query")

    for workspace_name in file_workspaces:
        _add(
            requirements,
            source,
            workspace_name,
            discovery.workspaces.source[workspace_name].id,
            "file:Download",
        )

    return requirements


def _destination_requirements(
    destination: MigrationConnection,
    discovery: MigrationDiscovery,
    workspace_mappings: Optional[Dict[str, str]],
) -> List[PermissionRequirement]:
    target_names = destination_names(discovery.workspaces, workspace_mappings)
    requirements: List[PermissionRequirement] = []

    uploads_by_workspace = {file.workspace for file in discovery.files.files}

    if discovery.files.files:
        _add(requirements, destination, "*", "*", "file:Query")

    products_workspaces = {product.workspace for product in discovery.test_monitor.products}
    result_workspaces = {result.workspace for result in discovery.test_monitor.results}
    upload_destinations: Set[str] = set()
    for source_name, destination_name in target_names.items():

        def add(action: str, resource: str = "*") -> None:
            _add(
                requirements,
                destination,
                destination_name,
                "*",
                action,
                resource,
            )

        add("workspace:Create")
        if source_name in products_workspaces or source_name in result_workspaces:
            add(
                "testmonitor:Create",
                "Product",
            )
        if source_name in result_workspaces:
            add(
                "testmonitor:Query",
                "Product",
            )
            add(
                "testmonitor:Create",
                "Result",
            )
            add(
                "testmonitor:Update",
                "Result",
            )
            add(
                "testmonitor:Create",
                "Step",
            )
        if source_name in uploads_by_workspace and destination_name not in upload_destinations:
            add(
                "file:Upload",
            )
            upload_destinations.add(destination_name)

    return requirements


def _fetch_permissions_for_profile(connection: MigrationConnection) -> _PermissionsByWorkspace:
    """Fetch effective authorization statements grouped by workspace."""
    try:
        response = connection.create_session().get(
            f"{connection.base_url.rstrip('/')}{AUTH_PATH}",
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("policies"), list):
            raise ValueError()
    except ValueError as exc:  # handles both JSON decoding errors and unexpected format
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
    permissions: _PermissionsByWorkspace = {}
    for statement in _statements(payload):
        _add_statement(permissions.setdefault(statement["workspace"], {}), statement)
    return permissions


def _add_statement(resource_actions: _ActionsByResource, statement: Dict[str, Any]) -> None:
    for resource in _strings(statement["resource"]):
        if resource in _relevant_resource_types:
            resource_actions.setdefault(resource, set()).update(
                _strings(statement.get("actions", []))
            )


def _statements(permissions: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
    for policy in permissions["policies"]:
        if not isinstance(policy, dict):
            continue
        statements = policy.get("statements", [])
        if isinstance(statements, list):
            yield from (statement for statement in statements if isinstance(statement, dict))


def _evaluate(
    requirements: Iterable[PermissionRequirement],
    permissions: _PermissionsByWorkspace,
) -> List[PermissionRequirement]:
    return [
        requirement
        for requirement in requirements
        if not _grants(
            permissions, requirement.action, requirement.workspace_id, requirement.resource
        )
    ]


def _grants(
    permissions: _PermissionsByWorkspace, action: str, workspace: str, resource: str = "*"
) -> bool:
    """Return whether a policy grants an action on a resource in a workspace."""
    workspaces = (workspace,) if workspace == "*" else (workspace, "*")
    resources = (resource,) if resource == "*" else (resource, "*")
    return any(
        _matches(pattern, action, ignore_case=True)
        for workspace_key in workspaces
        for resource_key in resources
        for pattern in permissions.get(workspace_key, {}).get(resource_key, set())
    )


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        yield from (item for item in value if isinstance(item, str))


def _matches(pattern: str, value: str, *, ignore_case: bool = False) -> bool:
    expression = re.escape(pattern).replace(r"\*", ".*")
    flags = re.DOTALL | (re.IGNORECASE if ignore_case else 0)
    return re.fullmatch(expression, value, flags=flags) is not None


def _add(
    requirements: List[PermissionRequirement],
    source: MigrationConnection,
    workspace: str,
    workspace_id: str,
    action: str,
    resource: str = "*",
) -> None:
    requirements.append(
        PermissionRequirement(
            profile=source.profile_name,
            system=source.base_url,
            workspace=workspace,
            workspace_id=workspace_id,
            action=action,
            resource=resource,
        )
    )
