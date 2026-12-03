"""Preflight migration permissions using each profile's effective auth context."""

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import click
import requests

from slcli.migration.api import REQUEST_TIMEOUT_SECONDS
from slcli.migration.connection import MigrationConnection
from slcli.migration.state import MigrationDiscovery
from slcli.migration.workspace_client import WorkspaceClient
from slcli.migration.workspaces import destination_names

AUTH_PATH = "/niauth/v1/auth"


@dataclass(frozen=True)
class PermissionRequirement:
    """One action required by a profile for an operation in a workspace."""

    profile: str
    system: str
    workspace: str
    workspace_id: Optional[str]
    operation: str
    action: str


@dataclass(frozen=True)
class PermissionFinding:
    """One missing permission or a permission that could not be verified."""

    requirement: PermissionRequirement
    reason: str


@dataclass(frozen=True)
class MigrationPermissionReport:
    """Permission findings and workspace-listing limitations for one migration."""

    missing: Tuple[PermissionRequirement, ...] = ()
    unverified: Tuple[PermissionFinding, ...] = ()
    source_can_list_all_workspaces: bool = False


def report_permission_findings(report: MigrationPermissionReport, stage: str) -> None:
    """Display authorization findings and stop when required permissions are missing."""
    if report.missing:
        click.echo(f"Authorization {stage} check found missing permissions:", err=True)
        for requirement in report.missing:
            click.echo(
                f"  profile={requirement.profile} system={requirement.system} "
                f"workspace={requirement.workspace} operation={requirement.operation} "
                f"permission={requirement.action}",
                err=True,
            )
    elif not report.unverified:
        click.echo(f"No missing permissions were found in the {stage} check.")

    for finding in report.unverified:
        requirement = finding.requirement
        click.echo(
            f"Warning: could not verify permissions for profile={requirement.profile} "
            f"system={requirement.system} "
            f"workspace={requirement.workspace} operation={requirement.operation}: "
            f"{finding.reason}",
            err=True,
        )

    if not report.source_can_list_all_workspaces:
        click.echo(
            "Warning: the source profile's access to all workspaces could not be confirmed; "
            "there may be workspaces that are not migrated.",
            err=True,
        )
    elif stage == "plan":
        click.echo("Source workspace listing is available; selected workspaces were checked.")

    if report.missing:
        raise click.ClickException(
            f"Migration stopped because required permissions are missing "
            f"from the {stage} authorization check."
        )


def _auth_context(connection: MigrationConnection) -> Dict[str, Any]:
    """Fetch the effective authorization context for one profile."""
    response = connection.create_session().get(
        f"{connection.base_url.rstrip('/')}{AUTH_PATH}",
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("policies"), list):
        raise ValueError("The authorization response does not contain policy statements")
    return payload


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        yield from (item for item in value if isinstance(item, str))


def _action_matches(granted: str, required: str) -> bool:
    granted = granted.casefold()
    required = required.casefold()
    return (
        granted in {"*", "*:*"}
        or granted == required
        or (granted.endswith(":*") and required.startswith(granted[:-1]))
    )


def _statement_grants(statement: Dict[str, Any], action: str, workspace_id: Optional[str]) -> bool:
    granted_actions = tuple(_strings(statement.get("actions")))
    if not any(_action_matches(granted, action) for granted in granted_actions):
        return False

    workspaces = tuple(_strings(statement.get("workspace", "*")))
    if workspace_id is not None and not any(
        workspace == "*" or workspace.casefold() == workspace_id.casefold()
        for workspace in workspaces
    ):
        return False
    if workspace_id is None and not any(workspace == "*" for workspace in workspaces):
        return False

    resources = tuple(_strings(statement.get("resource", "*")))
    return not resources or "*" in resources


def _grants(context: Dict[str, Any], action: str, workspace_id: Optional[str]) -> bool:
    for policy in context["policies"]:
        if not isinstance(policy, dict):
            continue
        statements = policy.get("statements", [])
        if not isinstance(statements, list):
            continue
        if any(
            _statement_grants(statement, action, workspace_id)
            for statement in statements
            if isinstance(statement, dict)
        ):
            return True
    return False


def _action_available_in_any_workspace(context: Dict[str, Any], action: str) -> bool:
    for policy in context["policies"]:
        if not isinstance(policy, dict):
            continue
        statements = policy.get("statements", [])
        if not isinstance(statements, list):
            continue
        for statement in statements:
            if not isinstance(statement, dict):
                continue
            actions = tuple(_strings(statement.get("actions")))
            resources = tuple(_strings(statement.get("resource", "*")))
            if any(_action_matches(granted, action) for granted in actions) and (
                not resources or "*" in resources
            ):
                return True
    return False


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
            workspace_id=None,
            operation=operation,
            action=action,
        )
        for operation, action in (
            ("list source workspaces", "workspace:Read"),
            ("read Test Monitor products", "testproduct:Read"),
            ("read Test Monitor results", "testresult:Read"),
            ("read files", "file:Read"),
        )
    ]

    try:
        context = _auth_context(source)
    except (requests.RequestException, ValueError) as exc:
        response = getattr(exc, "response", None)
        status = f"HTTP {response.status_code}" if response is not None else type(exc).__name__
        return MigrationPermissionReport(
            unverified=(
                PermissionFinding(
                    PermissionRequirement(
                        source.profile_name,
                        source.base_url,
                        requirement_workspace,
                        None,
                        "read effective permissions",
                        "",
                    ),
                    f"Could not verify permissions ({status}).",
                ),
            )
        )

    missing: List[PermissionRequirement] = []
    unverified: List[PermissionFinding] = []
    for requirement in requirements:
        if _grants(context, requirement.action, None):
            continue
        if _action_available_in_any_workspace(context, requirement.action):
            unverified.append(
                PermissionFinding(
                    requirement,
                    "Workspace-scoped access cannot be matched to the selected workspaces "
                    "until discovery resolves their IDs.",
                )
            )
        else:
            missing.append(requirement)

    can_list_all = _grants(context, "workspace:Read", None)
    return MigrationPermissionReport(
        missing=tuple(missing),
        unverified=tuple(unverified),
        source_can_list_all_workspaces=can_list_all,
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
    ) -> None:
        requirements.append(
            PermissionRequirement(
                profile=connection.profile_name,
                system=connection.base_url,
                workspace=workspace,
                workspace_id=workspace_id,
                operation=operation,
                action=action,
            )
        )

    for name in selected:
        source_workspace = discovery.workspaces.source[name]
        add(source, name, source_workspace.id, "read workspace resources", "workspace:Read")
        add(source, name, source_workspace.id, "read Test Monitor products", "testproduct:Read")
        add(source, name, source_workspace.id, "read Test Monitor results", "testresult:Read")
        add(source, name, source_workspace.id, "read files", "file:Read")
        if any(result.workspace == name for result in discovery.test_monitor.results):
            add(source, name, source_workspace.id, "read Test Monitor steps", "teststep:Read")

    if discovery.files.files:
        add(destination, "(all)", None, "check destination file IDs", "file:Read")

    products_by_workspace = {product.workspace for product in discovery.test_monitor.products}
    results_by_workspace = {result.workspace for result in discovery.test_monitor.results}
    files_by_workspace = {file.workspace for file in discovery.files.files}

    for source_name, destination_name in target_names.items():
        destination_id = destination_workspace_ids.get(destination_name)
        if destination_name in known_missing_destination_names:
            add(
                destination,
                destination_name,
                None,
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
        if source_name in products_by_workspace:
            add(
                destination,
                destination_name,
                destination_id,
                "create Test Monitor products",
                "testproduct:Create",
            )
        if source_name in results_by_workspace:
            add(
                destination,
                destination_name,
                destination_id,
                "create Test Monitor results",
                "testresult:Create",
            )
            add(
                destination,
                destination_name,
                destination_id,
                "complete Test Monitor results",
                "testresult:Update",
            )
            add(
                destination,
                destination_name,
                destination_id,
                "create Test Monitor steps",
                "teststep:Create",
            )
        if source_name in files_by_workspace:
            add(destination, destination_name, destination_id, "upload files", "file:Create")

    return requirements


def check_migration_permissions(
    source: MigrationConnection,
    destination: MigrationConnection,
    discovery: MigrationDiscovery,
    workspace_mappings: Optional[Dict[str, str]],
) -> MigrationPermissionReport:
    """Check policy actions required by the discovered migration before writes.

    The authorization endpoint can be unavailable on some deployments. Such
    failures are returned as unverified findings; API authorization remains
    authoritative when migration proceeds.
    """
    contexts: Dict[str, Dict[str, Any]] = {}
    unverified: List[PermissionFinding] = []
    for connection in (source, destination):
        requirement = PermissionRequirement(
            profile=connection.profile_name,
            system=connection.base_url,
            workspace="(all)",
            workspace_id=None,
            operation="read effective permissions",
            action="",
        )
        try:
            contexts[connection.profile_name] = _auth_context(connection)
        except (requests.RequestException, ValueError) as exc:
            response = getattr(exc, "response", None)
            status = f"HTTP {response.status_code}" if response is not None else type(exc).__name__
            unverified.append(
                PermissionFinding(requirement, f"Could not verify permissions ({status}).")
            )

    target_names = destination_names(discovery.workspaces, workspace_mappings)
    destination_workspace_ids: Dict[str, str] = {}
    destination_lookup_succeeded = True
    try:
        names = target_names.values()
        destination_workspace_ids = {
            workspace.name: workspace.id
            for workspace in WorkspaceClient(destination).find_workspaces(names)
        }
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
                    None,
                    "list destination workspaces",
                    "workspace:Read",
                ),
                f"Could not determine which destination workspaces already exist ({status}).",
            )
        )

    destination_context = contexts.get(destination.profile_name)
    destination_can_list_all = destination_context is not None and _grants(
        destination_context, "workspace:Read", None
    )
    target_destination_names = set(target_names.values())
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
    known_missing_destination_names = (
        target_destination_names.difference(destination_workspace_ids)
        if destination_lookup_succeeded and destination_can_list_all
        else set()
    )
    requirements = _requirements(
        source,
        destination,
        discovery,
        workspace_mappings,
        destination_workspace_ids,
        known_missing_destination_names,
    )
    missing: List[PermissionRequirement] = []
    for requirement in requirements:
        context = contexts.get(requirement.profile)
        if context is None:
            continue
        if (
            requirement.profile == destination.profile_name
            and requirement.workspace_id is None
            and requirement.action not in {"workspace:Create", "file:Read"}
            and not _grants(context, requirement.action, None)
        ):
            unverified.append(
                PermissionFinding(
                    requirement,
                    "The destination workspace scope could not be resolved.",
                )
            )
            continue
        if not _grants(context, requirement.action, requirement.workspace_id):
            missing.append(requirement)

    source_context = contexts.get(source.profile_name)
    can_list_all = source_context is not None and _grants(source_context, "workspace:Read", None)
    return MigrationPermissionReport(
        missing=tuple(missing),
        unverified=tuple(unverified),
        source_can_list_all_workspaces=can_list_all,
    )
