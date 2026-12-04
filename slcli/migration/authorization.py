"""Preflight migration permissions using each profile's effective auth context."""

from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import requests

from slcli.migration.authorization_policy import (
    available_in_any_workspace,
    fetch_policy,
    grants,
    has_action,
)
from slcli.migration.authorization_report import (
    MigrationPermissionReport,
    PermissionFinding,
    PermissionRequirement,
)
from slcli.migration.connection import MigrationConnection
from slcli.migration.state import MigrationDiscovery
from slcli.migration.users.models import UserMigrationSelections
from slcli.migration.workspace_client import WorkspaceClient
from slcli.migration.workspaces import WorkspaceMappingError, destination_names


def check_discovery_permissions(
    source: MigrationConnection,
    workspace_selection: Optional[Dict[str, str]],
) -> MigrationPermissionReport:
    """Check baseline source-read permissions before starting discovery.

    Workspace IDs are not known until discovery lists workspaces, so scoped
    resource permissions are reported as unverified here and checked exactly
    once the selected workspace mapping is available.
    """
    requirement_workspace = (
        ", ".join(sorted(workspace_selection))
        if workspace_selection is not None
        else "(accessible workspaces)"
    )
    requirements = [
        PermissionRequirement(
            profile=source.profile_name,
            system=source.base_url,
            workspace=requirement_workspace,
            workspace_id="*",
            operation=operation,
            action=action,
            resource=resource,
        )
        for operation, action, resource in (
            ("list source workspaces", "workspace:Read", "*"),
            ("read Test Monitor products", "testmonitor:Query", "Product"),
            ("read Test Monitor results", "testmonitor:Query", "Result"),
            ("read files", "file:Query", "*"),
        )
    ]

    context = fetch_policy(source)

    missing: List[PermissionRequirement] = []
    unverified: List[PermissionFinding] = []
    for requirement in requirements:
        if grants(context, requirement.action, "*", requirement.resource):
            continue
        if available_in_any_workspace(context, requirement.action, requirement.resource):
            unverified.append(
                PermissionFinding(
                    requirement,
                    "Workspace-scoped access cannot be matched to the selected workspaces "
                    "until discovery resolves their IDs.",
                )
            )
        else:
            missing.append(requirement)

    can_list_all = grants(context, "workspace:Read", "*")
    return MigrationPermissionReport(
        missing=tuple(missing),
        unverified=tuple(unverified),
        missing_source_workspace_read_access=not can_list_all,
    )


def _requirements(
    source: MigrationConnection,
    destination: MigrationConnection,
    discovery: MigrationDiscovery,
    workspace_mappings: Optional[Dict[str, str]],
    destination_workspace_ids: Dict[str, str],
    known_missing_destination_names: Set[str],
) -> List[PermissionRequirement]:
    selected = discovery.workspaces.selected
    target_names = destination_names(discovery.workspaces, workspace_mappings)
    requirements: List[PermissionRequirement] = []

    def add(
        connection: MigrationConnection,
        workspace: str,
        workspace_id: Optional[str],
        operation: str,
        action: str,
        resource: str = "*",
    ) -> None:
        requirements.append(
            PermissionRequirement(
                profile=connection.profile_name,
                system=connection.base_url,
                workspace=workspace,
                workspace_id=workspace_id,
                operation=operation,
                action=action,
                resource=resource,
            )
        )

    if selected:
        add(source, "(global)", "global", "read source users", "user:Read")
        add(source, "(global)", "global", "read source policies", "policy:Read")

    for name in selected:
        source_workspace = discovery.workspaces.source[name]
        add(source, name, source_workspace.id, "read workspace resources", "workspace:Read")
        add(
            source,
            name,
            source_workspace.id,
            "read Test Monitor products",
            "testmonitor:Query",
            "Product",
        )
        add(
            source,
            name,
            source_workspace.id,
            "read Test Monitor results",
            "testmonitor:Query",
            "Result",
        )
        add(source, name, source_workspace.id, "read files", "file:Query")
        if any(result.workspace == name for result in discovery.test_monitor.results):
            add(
                source,
                name,
                source_workspace.id,
                "read Test Monitor steps",
                "testmonitor:Query",
                "Step",
            )

    downloads_by_workspace: Dict[str, Set[str]] = {}
    uploads_by_workspace: Dict[str, Set[str]] = {}
    for file in discovery.files.files:
        downloads_by_workspace.setdefault(file.workspace, set()).add(file.name or "*")
        uploads_by_workspace.setdefault(file.workspace, set()).add(file.name or file.id)
    for name, resources in downloads_by_workspace.items():
        for resource in sorted(resources):
            add(
                source,
                name,
                discovery.workspaces.source[name].id,
                "download files",
                "file:Download",
                resource,
            )

    if discovery.files.files:
        add(destination, "(all)", "*", "check destination file IDs", "file:Query")

    products_by_workspace = {product.workspace for product in discovery.test_monitor.products}
    results_by_workspace = {result.workspace for result in discovery.test_monitor.results}
    for source_name, destination_name in target_names.items():
        destination_id = (
            "*"
            if destination_name in known_missing_destination_names
            else destination_workspace_ids.get(destination_name)
        )
        if destination_name in known_missing_destination_names:
            add(
                destination,
                destination_name,
                "*",
                "create destination workspace",
                "workspace:Create",
            )
        elif destination_id is not None:
            add(
                destination,
                destination_name,
                destination_id,
                "read destination workspace",
                "workspace:Read",
            )
        if source_name in products_by_workspace or source_name in results_by_workspace:
            add(
                destination,
                destination_name,
                destination_id,
                "create Test Monitor products",
                "testmonitor:Create",
                "Product",
            )
        if source_name in results_by_workspace:
            add(
                destination,
                destination_name,
                destination_id,
                "query Test Monitor products",
                "testmonitor:Query",
                "Product",
            )
            add(
                destination,
                destination_name,
                destination_id,
                "create Test Monitor results",
                "testmonitor:Create",
                "Result",
            )
            add(
                destination,
                destination_name,
                destination_id,
                "complete Test Monitor results",
                "testmonitor:Update",
                "Result",
            )
            add(
                destination,
                destination_name,
                destination_id,
                "create Test Monitor steps",
                "testmonitor:Create",
                "Step",
            )
        for resource in sorted(uploads_by_workspace.get(source_name, set())):
            add(
                destination,
                destination_name,
                destination_id,
                "upload files",
                "file:Upload",
                resource,
            )

    return requirements


def check_migration_permissions(
    source: MigrationConnection,
    destination: MigrationConnection,
    discovery: MigrationDiscovery,
    workspace_mappings: Optional[Dict[str, str]],
) -> MigrationPermissionReport:
    """Check policy actions required by the discovered migration before writes."""
    contexts = {
        connection.profile_name: fetch_policy(connection) for connection in (source, destination)
    }
    target_names = destination_names(discovery.workspaces, workspace_mappings)
    destination_context = contexts[destination.profile_name]
    scopes, unverified = _destination_scopes(
        destination, target_names.values(), destination_context
    )
    destination_workspace_ids = {
        name: workspace for name, workspace in scopes.items() if workspace not in (None, "*")
    }
    known_missing_destination_names = {
        name for name, workspace in scopes.items() if workspace == "*"
    }
    requirements = _requirements(
        source,
        destination,
        discovery,
        workspace_mappings,
        destination_workspace_ids,
        known_missing_destination_names,
    )
    missing, unresolved = _evaluate(requirements, contexts)
    unverified.extend(unresolved)
    source_context = contexts[source.profile_name]
    can_list_all = grants(source_context, "workspace:Read", "*")
    return MigrationPermissionReport(
        missing=tuple(missing),
        unverified=tuple(unverified),
        missing_source_workspace_read_access=not can_list_all,
    )


def _destination_scopes(
    destination: MigrationConnection,
    names: Iterable[str],
    context: Dict[str, Any],
) -> Tuple[Dict[str, Optional[str]], List[PermissionFinding]]:
    target_destination_names = set(names)
    unverified: List[PermissionFinding] = []
    destination_workspace_ids: Dict[str, str] = {}
    destination_lookup_succeeded = True
    try:
        workspaces = list(WorkspaceClient(destination).find_workspaces(target_destination_names))
        disabled = sorted(workspace.name for workspace in workspaces if not workspace.enabled)
        if disabled:
            raise WorkspaceMappingError(disabled_destination=disabled)
        destination_workspace_ids = {workspace.name: workspace.id for workspace in workspaces}
    except requests.RequestException as exc:
        destination_lookup_succeeded = False
        response = getattr(exc, "response", None)
        status = f"HTTP {response.status_code}" if response is not None else type(exc).__name__
        unverified.append(
            PermissionFinding(
                PermissionRequirement(
                    destination.profile_name,
                    destination.base_url,
                    "(all)",
                    "*",
                    "list destination workspaces",
                    "workspace:Read",
                ),
                f"Could not determine which destination workspaces already exist ({status}).",
            )
        )

    destination_can_list_all = grants(context, "workspace:Read", "*")
    if destination_lookup_succeeded and not destination_can_list_all:
        unknown_names = target_destination_names.difference(destination_workspace_ids)
        if unknown_names:
            unverified.append(
                PermissionFinding(
                    PermissionRequirement(
                        destination.profile_name,
                        destination.base_url,
                        ", ".join(sorted(unknown_names)),
                        None,
                        "verify destination workspace access",
                        "workspace:Read",
                    ),
                    "Workspace listing access is limited; these mappings may refer to "
                    "inaccessible workspaces rather than missing ones.",
                )
            )
    scopes: Dict[str, Optional[str]] = dict(destination_workspace_ids)
    for name in target_destination_names.difference(destination_workspace_ids):
        scopes[name] = "*" if destination_lookup_succeeded and destination_can_list_all else None
    return scopes, unverified


def _evaluate(
    requirements: Iterable[PermissionRequirement],
    contexts: Dict[str, Dict[str, Any]],
) -> Tuple[List[PermissionRequirement], List[PermissionFinding]]:
    missing: List[PermissionRequirement] = []
    unverified: List[PermissionFinding] = []
    for requirement in requirements:
        context = contexts[requirement.profile]
        if requirement.workspace_id is None:
            if grants(context, requirement.action, "*", requirement.resource):
                continue
            unverified.append(
                PermissionFinding(
                    requirement,
                    "The destination workspace scope could not be resolved.",
                )
            )
            continue
        if not grants(context, requirement.action, requirement.workspace_id, requirement.resource):
            missing.append(requirement)

    return missing, unverified


def check_user_migration_permissions(
    destination: MigrationConnection,
    selections: UserMigrationSelections,
) -> MigrationPermissionReport:
    """Check selected user operations before creating users or workspace grants."""
    if not selections.users:
        return MigrationPermissionReport()

    context = fetch_policy(destination)
    workspaces = {
        workspace.destination_id: workspace
        for user in selections.users
        for workspace in user.workspaces
    }
    requirements = [
        PermissionRequirement(
            destination.profile_name, destination.base_url, "(global)", "global", operation, action
        )
        for operation, action in (
            ("read destination users", "user:Read"),
            ("read destination policies", "policy:Read"),
            ("read destination policy templates", "policy-template:Read"),
            ("create destination users", "user:Create"),
        )
    ]
    for workspace in workspaces.values():
        for operation, action in (
            ("read user workspace grants", "auth-mapping:Read"),
            ("create user workspace grants", "auth-mapping:Create"),
        ):
            requirements.append(
                PermissionRequirement(
                    destination.profile_name,
                    destination.base_url,
                    workspace.destination_name,
                    workspace.destination_id,
                    operation,
                    action,
                    "user-id",
                )
            )
    if not workspaces and not has_action(context, "auth-mapping:Read"):
        requirements.append(
            PermissionRequirement(
                destination.profile_name,
                destination.base_url,
                "(all)",
                "*",
                "read user workspace grants",
                "auth-mapping:Read",
            )
        )
    if not workspaces and not available_in_any_workspace(context, "auth-mapping:Create", "user-id"):
        requirements.append(
            PermissionRequirement(
                destination.profile_name,
                destination.base_url,
                "(all)",
                "*",
                "create user workspace grants",
                "auth-mapping:Create",
                "user-id",
            )
        )
    missing, unverified = _evaluate(requirements, {destination.profile_name: context})
    return MigrationPermissionReport(
        missing=tuple(missing),
        unverified=tuple(unverified),
    )
