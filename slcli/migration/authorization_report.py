"""Authorization requirements and CLI reporting for migration preflight."""

from dataclasses import dataclass
from typing import Optional, Tuple

import click


@dataclass(frozen=True)
class PermissionRequirement:
    """A required action and resource; ``*`` is all workspaces, None is unresolved."""

    profile: str
    system: str
    workspace: str
    workspace_id: Optional[str]
    operation: str
    action: str
    resource: str = "*"


@dataclass(frozen=True)
class PermissionFinding:
    """A permission that is known missing or unverified as present."""

    requirement: PermissionRequirement
    reason: str


@dataclass(frozen=True)
class MigrationPermissionReport:
    """Permission findings and workspace-listing limitations for one migration."""

    missing: Tuple[PermissionRequirement, ...] = ()
    unverified: Tuple[PermissionFinding, ...] = ()
    missing_source_workspace_read_access: bool = False


def report_permission_findings(report: MigrationPermissionReport, stage: str) -> None:
    """Display authorization findings and stop when required permissions are missing."""
    if report.missing:
        click.echo(f"Authorization {stage} check found missing permissions:", err=True)
        for requirement in report.missing:
            click.echo(
                f"  profile={requirement.profile} system={requirement.system} "
                f"workspace={requirement.workspace} operation={requirement.operation} "
                f"permission={requirement.action} resource={requirement.resource}",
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

    if report.missing_source_workspace_read_access:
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
