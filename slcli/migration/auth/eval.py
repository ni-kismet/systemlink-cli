"""Evaluate migration permission requirements against effective grants."""

import re
from typing import Iterable, List

from slcli.migration.auth.client import PermissionsByWorkspace
from slcli.migration.auth.models import PermissionRequirement


def evaluate_missing_permissions(
    requirements: Iterable[PermissionRequirement],
    permissions: PermissionsByWorkspace,
) -> List[PermissionRequirement]:
    """Return requirements not covered by the effective permissions."""
    return [
        requirement
        for requirement in requirements
        if not grants(
            permissions, requirement.action, requirement.workspace_id, requirement.resource
        )
    ]


def grants(
    permissions: PermissionsByWorkspace, action: str, workspace: str, resource: str = "*"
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


def _matches(pattern: str, value: str, *, ignore_case: bool = False) -> bool:
    expression = re.escape(pattern).replace(r"\*", ".*")
    flags = re.DOTALL | (re.IGNORECASE if ignore_case else 0)
    return re.fullmatch(expression, value, flags=flags) is not None
