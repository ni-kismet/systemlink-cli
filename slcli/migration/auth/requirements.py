"""Preflight migration permissions using each profile's effective auth context."""

from typing import Callable, Dict, Iterable, List, Optional, Tuple

from slcli.migration.auth.client import AuthClient
from slcli.migration.auth.eval import evaluate_missing_permissions, grants
from slcli.migration.auth.models import PermissionRequirement
from slcli.migration.auth.report import MigrationPermissionReport
from slcli.migration.connection import MigrationConnection
from slcli.migration.state import MigrationDiscovery
from slcli.migration.users.models import UserMigrationSelections
from slcli.migration.workspace_client import WorkspaceClient
from slcli.migration.workspaces import DiscoveredWorkspaces, destination_names

ConditionalRequirement = Tuple[
    List[Tuple[str, str]],
    Callable[[MigrationDiscovery, Dict[str, str], Iterable[str]], bool],
]


def _always(
    discovery: MigrationDiscovery, name_translation: Dict[str, str], match_list: Iterable[str]
) -> bool:
    return True


_DISCOVERY_REQUIREMENTS: List[ConditionalRequirement] = [
    (
        [
            ("workspace:Read", "*"),
            ("file:Query", "*"),
            ("testmonitor:Query", "Product"),
            ("testmonitor:Query", "Result"),
        ],
        _always,
    ),
]

_MIGRATION_SOURCE_REQUIREMENTS: List[ConditionalRequirement] = [
    *_DISCOVERY_REQUIREMENTS,
    (
        [("testmonitor:Query", "Step")],
        lambda discovery, _, match_list: any(
            result.workspace in match_list for result in discovery.test_monitor.results
        ),
    ),
    (
        [("file:Download", "*")],
        lambda discovery, _, match_list: any(
            file.workspace in match_list for file in discovery.files.files
        ),
    ),
]


_MIGRATION_DESTINATION_REQUIREMENTS: List[ConditionalRequirement] = [
    (
        [
            ("file:Query", "*"),
            ("file:Upload", "*"),
        ],
        lambda discovery, name_translation, match_list: any(
            name_translation[file.workspace] in match_list for file in discovery.files.files
        ),
    ),
    (
        [("testmonitor:Create", "Product")],
        lambda discovery, name_translation, match_list: any(
            name_translation[product.workspace] in match_list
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
        lambda discovery, name_translation, match_list: any(
            name_translation[result.workspace] in match_list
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
        for actions, _ in _DISCOVERY_REQUIREMENTS
        for action, resource in actions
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
        destination, discovery, explicit_workspace_mappings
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
        for workspace in discovery.workspaces.selected
        for actions, predicate in _MIGRATION_SOURCE_REQUIREMENTS
        if predicate(discovery, {}, [workspace])
        for action, resource in actions
    ]
    _add(requirements, source, "", "global", "user:Read")
    _add(requirements, source, "", "global", "policy:Read")

    return requirements


def _destination_requirements_for_resource_migration(
    destination: MigrationConnection,
    discovery: MigrationDiscovery,
    explicit_workspace_mappings: Optional[Dict[str, str]],
) -> List[PermissionRequirement]:
    selected_workspace_name_mappings = destination_names(
        discovery.workspaces, explicit_workspace_mappings
    )
    selected_workspace_destination_names = set(selected_workspace_name_mappings.values())
    found = list(WorkspaceClient(destination).find_workspaces(selected_workspace_destination_names))
    workspace_id_lookup = {workspace.name: workspace.id for workspace in found}
    workspaces_to_create = selected_workspace_destination_names - {
        workspace.name for workspace in found
    }
    requirements: List[PermissionRequirement] = []

    if workspaces_to_create:
        _add(requirements, destination, "*", "*", "workspace:Create")

    def _add_requirements_if_meets_predicate(
        actions: List[Tuple[str, str]],
        predicate: Callable[[MigrationDiscovery, Dict[str, str], Iterable[str]], bool],
        name_translation: Dict[str, str],
        to_match: Iterable[str],
        workspace_name: str,
        workspace_id: str,
    ) -> bool:
        if predicate(discovery, name_translation, to_match):
            for action, resource in actions:
                _add(requirements, destination, workspace_name, workspace_id, action, resource)
            return True
        return False

    for actions, predicate in _MIGRATION_DESTINATION_REQUIREMENTS:
        if not _add_requirements_if_meets_predicate(
            actions, predicate, selected_workspace_name_mappings, workspaces_to_create, "*", "*"
        ):
            existing_selected_workspaces = (
                w for w in selected_workspace_destination_names if w not in workspaces_to_create
            )
            # Check individual workspaces when wildcard permissions are not required.
            for workspace in existing_selected_workspaces:
                _add_requirements_if_meets_predicate(
                    actions,
                    predicate,
                    selected_workspace_name_mappings,
                    [workspace],
                    workspace,
                    workspace_id_lookup[workspace],
                )

    return requirements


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
