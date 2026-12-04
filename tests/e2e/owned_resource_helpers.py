"""Ownership marking for resources created by E2E fixtures."""

OWNER_PROPERTY = "slcli.e2e.owner"
"""Property that marks a resource as created and cleaned up by an E2E fixture."""


def owner_properties(owner: str) -> dict[str, str]:
    """Return the properties that mark a resource as owned by ``owner``."""
    return {OWNER_PROPERTY: owner}
