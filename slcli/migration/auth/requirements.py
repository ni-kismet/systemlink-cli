"""Preflight migration permissions using each profile's effective auth context."""

from typing import Callable, Dict, Iterable, List, Optional, Tuple

from slcli.migration.auth.client import AuthClient
from slcli.migration.auth.eval import evaluate_missing_permissions, grants
from slcli.migration.auth.models import PermissionRequirement
from slcli.migration.auth.report import MigrationPermissionReport
from slcli.migration.connection import MigrationConnection
from slcli.migration.feeds.models import DiscoveredFeed
from slcli.migration.state import MigrationDiscovery
from slcli.migration.users.models import UserMigrationSelections
from slcli.migration.workspace_client import WorkspaceClient
from slcli.migration.workspaces import DiscoveredWorkspaces, destination_names


def _feeds_with_action(
    discovery: MigrationDiscovery, actions: Tuple[str, ...]
) -> List[DiscoveredFeed]:
    """Return included feeds whose planned action needs apply calls."""
    return [
        feed
        for feed in discovery.feeds.included
        if feed.reconciliation is not None and feed.reconciliation.action in actions
    ]


SourceRequirementPredicate = Callable[[Iterable[str], MigrationDiscovery], bool]
DestinationRequirementPredicate = Callable[
    [Iterable[str], MigrationDiscovery, Dict[str, str]], bool
]
PermissionActionAndResource = Tuple[str, str]
ConditionalSourceRequirement = Tuple[List[PermissionActionAndResource], SourceRequirementPredicate]
ConditionalDestinationRequirement = Tuple[
    List[PermissionActionAndResource], DestinationRequirementPredicate
]


_DISCOVERY_GLOBAL_REQUIREMENTS: List[PermissionActionAndResource] = [
    ("testmonitor:Query", "Product"),
]

_DISCOVERY_WORKSPACE_SCOPED_REQUIREMENTS: List[PermissionActionAndResource] = [
    ("workspace:Read", "*"),
    ("file:Query", "*"),
    ("testmonitor:Query", "Result"),
    ("feed:Read", "*"),
]

_MIGRATION_GLOBAL_SOURCE_REQUIREMENTS: List[ConditionalSourceRequirement] = [
    (
        [("user:Read", "*"), ("policy:Read", "*")],
        lambda _, discovery: bool(discovery.workspaces.selected),
    ),
    (
        [("testmonitor:Query", "Product")],
        lambda _, discovery: bool(discovery.test_monitor.products),
    ),
]

_MIGRATION_WORKSPACE_SCOPED_SOURCE_REQUIREMENTS: List[ConditionalSourceRequirement] = [
    (
        [
            ("testmonitor:Query", "Result"),
            ("testmonitor:Query", "Step"),
        ],
        lambda to_match, discovery: any(
            result.workspace in to_match for result in discovery.test_monitor.results
        ),
    ),
    (
        [("file:Download", "*")],
        lambda to_match, discovery: any(
            file.workspace in to_match for file in discovery.files.files
        ),
    ),
    (
        [("feed:Read", "*")],
        lambda to_match, discovery: any(
            feed.source_workspace in to_match
            for feed in _feeds_with_action(discovery, ("create", "reuse"))
        ),
    ),
]


_MIGRATION_WORKSPACE_SCOPED_DESTINATION_REQUIREMENTS: List[ConditionalDestinationRequirement] = [
    (
        [
            ("file:Query", "*"),
            ("file:Upload", "*"),
        ],
        lambda to_match, discovery, name_translation: any(
            name_translation[file.workspace] in to_match for file in discovery.files.files
        ),
    ),
    (
        [("testmonitor:Create", "Product")],
        lambda to_match, discovery, name_translation: any(
            name_translation[product.workspace] in to_match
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
        lambda to_match, discovery, name_translation: any(
            name_translation[result.workspace] in to_match
            for result in discovery.test_monitor.results
        ),
    ),
    (
        [("feed:Read", "*"), ("feed:Update", "*")],
        lambda to_match, discovery, name_translation: any(
            name_translation[feed.source_workspace] in to_match
            for feed in _feeds_with_action(discovery, ("create", "reuse"))
        ),
    ),
    (
        [("feed:Create", "*")],
        lambda to_match, discovery, name_translation: any(
            name_translation[feed.source_workspace] in to_match
            for feed in _feeds_with_action(discovery, ("create",))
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
        for action, resource in _DISCOVERY_WORKSPACE_SCOPED_REQUIREMENTS
        for workspace in workspaces.selected
    ] + [
        PermissionRequirement(
            source.profile_name,
            source.base_url,
            "",
            "global",
            action,
            resource,
        )
        for action, resource in _DISCOVERY_GLOBAL_REQUIREMENTS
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
    return [
        PermissionRequirement(
            source.profile_name,
            source.base_url,
            workspace,
            discovery.workspaces.source[workspace].id,
            action,
            resource,
        )
        for workspace in discovery.workspaces.selected
        for actions, predicate in _MIGRATION_WORKSPACE_SCOPED_SOURCE_REQUIREMENTS
        if predicate([workspace], discovery)
        for action, resource in actions
    ] + [
        PermissionRequirement(
            source.profile_name,
            source.base_url,
            "",
            "global",
            action,
            resource,
        )
        for actions, predicate in _MIGRATION_GLOBAL_SOURCE_REQUIREMENTS
        if predicate([], discovery)
        for action, resource in actions
    ]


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

    def _add_requirements_for_workspace_set(
        to_match: Iterable[str],
        predicate: DestinationRequirementPredicate,
        actions: List[Tuple[str, str]],
        workspace_name: str,
        workspace_id: str,
    ) -> bool:
        if predicate(to_match, discovery, selected_workspace_name_mappings):
            for action, resource in actions:
                _add(requirements, destination, workspace_name, workspace_id, action, resource)
            return True
        return False

    for actions, predicate in _MIGRATION_WORKSPACE_SCOPED_DESTINATION_REQUIREMENTS:
        if _add_requirements_for_workspace_set(workspaces_to_create, predicate, actions, "*", "*"):
            continue
        # Check individual workspaces when wildcard permissions are not required.
        existing_selected_workspaces = (
            w for w in selected_workspace_destination_names if w not in workspaces_to_create
        )
        for workspace in existing_selected_workspaces:
            _add_requirements_for_workspace_set(
                [workspace],
                predicate,
                actions,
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
