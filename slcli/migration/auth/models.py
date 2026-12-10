"""Models for migration authorization requirements and findings."""

from typing import Dict, Set, Tuple

from pydantic.dataclasses import dataclass

ActionsByResource = Dict[str, Set[str]]
PermissionsByWorkspace = Dict[str, ActionsByResource]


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
