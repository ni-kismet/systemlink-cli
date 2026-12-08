"""Authorization requirements and CLI reporting for migration preflight."""

import logging
from dataclasses import dataclass
from textwrap import fill, indent
from typing import Dict, FrozenSet, List, Set, Tuple

import click
from tabulate import tabulate

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PermissionRequirement:
    """A required action and resource; ``*`` is all workspaces."""

    profile: str
    system: str
    workspace: str
    workspace_id: str
    action: str
    resource: str = "*"


@dataclass(frozen=True)
class MigrationPermissionReport:
    """Permission findings and workspace-listing limitations for one migration."""

    missing: Tuple[PermissionRequirement, ...] = ()
    might_silently_omit_workspaces: bool = False


def report_permission_findings(report: MigrationPermissionReport, stage: str) -> None:
    """Display authorization findings and stop when required permissions are missing."""
    if report.missing:
        click.echo(_build_missing_permissions_message(report), err=True)
        raise click.ClickException(
            f"Migration stopped because required permissions are missing "
            f"from the {stage} authorization check."
        )

    _logger.info("No missing permissions in the %s check.", stage)

    if report.might_silently_omit_workspaces:
        click.echo(
            'Warning: the source profile lacks generic ("*") workspace read access, '
            "and explicit workspace mappings were not provided; inaccessible workspaces "
            "will be silently omitted from migration.",
        )


def _build_missing_permissions_message(report: MigrationPermissionReport) -> str:
    tables: List[Tuple[str, str, List[Tuple[str, str, str]]]] = []
    grouped = _group_missing_permissions(report)
    for (profile, system), by_workspace_set in grouped.items():
        sortable_rows: List[Tuple[bool, str, str, str]] = []
        scope_names = {
            requirement.workspace_id: requirement.workspace
            for requirement in report.missing
            if requirement.profile == profile and requirement.system == system
        }
        scope_names["global"] = "N/A (global)"
        scope_names["*"] = "*"
        for workspace_set, by_resource in by_workspace_set.items():
            scopes = ", ".join(sorted(scope_names[scope] for scope in workspace_set))
            for resource, requirements in by_resource.items():
                actions = ", ".join(dict.fromkeys(req.action for req in requirements))
                sortable_rows.append(
                    (
                        "global" not in workspace_set,
                        scopes,
                        resource,
                        actions,
                    )
                )
        sortable_rows.sort(key=lambda row: (row[0], row[1], row[2]))
        tables.append(
            (
                profile,
                system,
                [
                    (
                        fill(scopes, width=40, break_on_hyphens=False),
                        resource,
                        fill(actions, width=40, break_on_hyphens=False),
                    )
                    for _, scopes, resource, actions in sortable_rows
                ],
            )
        )

    scope_width = max(
        [len("WORKSPACE SCOPES")]
        + [
            len(line)
            for _, _, rows in tables
            for scopes, _, _ in rows
            for line in scopes.splitlines()
        ]
    )
    resource_width = max(
        [len("RESOURCE")] + [len(resource) for _, _, rows in tables for _, resource, _ in rows]
    )
    lines = [
        "Cannot proceed with migration because the following permissions are required but missing:",
        "",
        f'    {"WORKSPACE SCOPES":<{scope_width}}  {"RESOURCE":<{resource_width}}  ACTIONS',
        f'    {"-" * scope_width}  {"-" * resource_width}  -------',
    ]
    for index, (profile, system, rows) in enumerate(tables):
        padded_rows = [
            (
                "\n".join(line.ljust(scope_width) for line in scopes.splitlines()),
                resource.ljust(resource_width),
                actions,
            )
            for scopes, resource, actions in rows
        ]
        if index:
            lines.append("")
        lines.append(f'On "{profile}" ({system})')
        lines.append(
            indent(
                tabulate(
                    padded_rows, tablefmt="plain", preserve_whitespace=True, disable_numparse=True
                ),
                "    ",
            )
        )
    return "\n".join(lines)


def _group_missing_permissions(
    report: MigrationPermissionReport,
) -> Dict[Tuple[str, str], Dict[FrozenSet[str], Dict[str, List[PermissionRequirement]]]]:
    """Group by profile, system, equivalent workspace scopes, and resource."""
    by_profile_then_scope: Dict[Tuple[str, str], Dict[str, List[PermissionRequirement]]] = {}
    for requirement in report.missing:
        by_profile_then_scope.setdefault((requirement.profile, requirement.system), {}).setdefault(
            requirement.workspace_id, []
        ).append(requirement)

    grouped: Dict[Tuple[str, str], Dict[FrozenSet[str], Dict[str, List[PermissionRequirement]]]] = (
        {}
    )
    for profile_and_system, scopes in by_profile_then_scope.items():
        wildcard_requirements = {
            (requirement.resource, requirement.action) for requirement in scopes.get("*", [])
        }
        by_requirements: Dict[Tuple[bool, FrozenSet[Tuple[str, str]]], List[str]] = {}
        for scope, requirements in scopes.items():
            if scope not in ("*", "global"):
                requirements = [
                    requirement
                    for requirement in requirements
                    if (requirement.resource, requirement.action) not in wildcard_requirements
                ]
                scopes[scope] = requirements
            if not requirements:
                continue
            signature = frozenset(
                (requirement.resource, requirement.action) for requirement in requirements
            )
            by_requirements.setdefault((scope == "global", signature), []).append(scope)

        grouped[profile_and_system] = {}
        for workspace_scopes in by_requirements.values():
            by_resource: Dict[str, List[PermissionRequirement]] = {}
            seen_requirements: Set[PermissionRequirement] = set()
            for scope in workspace_scopes:
                for requirement in scopes[scope]:
                    if requirement in seen_requirements:
                        continue
                    seen_requirements.add(requirement)
                    by_resource.setdefault(requirement.resource, []).append(requirement)
            grouped[profile_and_system][frozenset(workspace_scopes)] = by_resource

    return grouped
