"""Preflight migration permissions using each profile's effective auth context."""

from typing import Callable, Dict, List, Optional, Tuple

from slcli.migration.auth.client import AuthClient
from slcli.migration.auth.eval import evaluate_missing_permissions, grants
from slcli.migration.auth.models import PermissionRequirement
from slcli.migration.auth.report import MigrationPermissionReport
from slcli.migration.connection import MigrationConnection
from slcli.migration.state import MigrationDiscovery
from slcli.migration.users.models import UserMigrationSelections
from slcli.migration.workspaces import DiscoveredWorkspaces

_DISCOVERY_PER_WORKSPACE_REQUIREMENTS = [
    ("workspace:Read", "*"),
    ("file:Query", "*"),
    ("testmonitor:Query", "Product"),
    ("testmonitor:Query", "Result"),
]

_MIGRATION_PER_WORKSPACE_SOURCE_REQUIREMENTS = [
    *_DISCOVERY_PER_WORKSPACE_REQUIREMENTS,
    ("testmonitor:Query", "Step"),
    ("file:Download", "*"),
]

_MIGRATION_DISCOVERY_DEPENDENT_DESTINATION_REQUIREMENTS: List[
    Tuple[List[Tuple[str, str]], Callable[[MigrationDiscovery], bool]]
] = [
    ([("workspace:Create", "*")], lambda discovery: bool(discovery.workspaces.selected)),
    (
        [
            ("file:Query", "*"),
            ("file:Upload", "*"),
        ],
        lambda discovery: any(
            file.workspace in discovery.workspaces.selected for file in discovery.files.files
        ),
    ),
    (
        [("testmonitor:Create", "Product")],
        lambda discovery: any(
            product.workspace in discovery.workspaces.selected
            for product in discovery.test_monitor.products
        ),
    ),
    (
        [
            ("testmonitor:Query", "Product"),
            ("testmonitor:Create", "Result"),
            ("testmonitor:Update", "Result"),
            ("testmonitor:Create", "Step"),
        ],
        lambda discovery: any(
            result.workspace in discovery.workspaces.selected
            for result in discovery.test_monitor.results
        ),
    ),
]


def check_permissions_needed_for_discovery(
    source: MigrationConnection,
    workspaces: DiscoveredWorkspaces,
    explicit_workspace_selection: Optional[List[str]],
) -> MigrationPermissionReport:
    """Check source-read permissions after workspace discovery and before resource discovery."""
    requirements = [
        PermissionRequirement(
            source.profile_name,
            source.base_url,
            workspace,
            workspaces.source[workspace].id,
            action,
            resource,
        )
        for action, resource in _DISCOVERY_PER_WORKSPACE_REQUIREMENTS
        for workspace in workspaces.selected
    ]

    source_permissions = AuthClient(source).query_permissions()
    missing = evaluate_missing_permissions(requirements, source_permissions)

    given_specific_workspaces = explicit_workspace_selection is not None
    have_generic_workspace_read_access = grants(source_permissions, "workspace:Read", "*")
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
    source_requirements = _source_requirements_for_resource_migration(source, discovery)
    source_permissions = AuthClient(source).query_permissions()
    missing = evaluate_missing_permissions(source_requirements, source_permissions)

    destination_requirements = _destination_requirements_for_resource_migration(
        destination, discovery
    )
    destination_permissions = AuthClient(destination).query_permissions()
    missing.extend(evaluate_missing_permissions(destination_requirements, destination_permissions))

    given_specific_workspaces = explicit_workspace_mappings is not None
    have_generic_workspace_read_access = grants(source_permissions, "workspace:Read", "*")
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

    destination_permissions = AuthClient(destination).query_permissions()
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
    missing = evaluate_missing_permissions(requirements, destination_permissions)
    return MigrationPermissionReport(
        missing=tuple(missing),
    )


def _source_requirements_for_resource_migration(
    source: MigrationConnection,
    discovery: MigrationDiscovery,
) -> List[PermissionRequirement]:
    requirements = [
        PermissionRequirement(
            source.profile_name,
            source.base_url,
            workspace,
            discovery.workspaces.source[workspace].id,
            action,
            resource,
        )
        for action, resource in _MIGRATION_PER_WORKSPACE_SOURCE_REQUIREMENTS
        for workspace in discovery.workspaces.selected
    ]
    _add(requirements, source, "", "global", "user:Read")
    _add(requirements, source, "", "global", "policy:Read")

    return requirements


def _destination_requirements_for_resource_migration(
    destination: MigrationConnection,
    discovery: MigrationDiscovery,
) -> List[PermissionRequirement]:
    return [
        PermissionRequirement(
            destination.profile_name,
            destination.base_url,
            "*",
            "*",
            action,
            resource,
        )
        for actions, predicate in _MIGRATION_DISCOVERY_DEPENDENT_DESTINATION_REQUIREMENTS
        if predicate(discovery)
        for action, resource in actions
    ]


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
