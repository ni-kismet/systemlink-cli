"""Human-readable summaries of migration discovery, mapping, and outcomes."""

from typing import List, Sequence

from slcli.migration.files.models import FileDiscovery
from slcli.migration.testmonitor.models import BatchResult, FailedItem, TestMonitorDiscovery
from slcli.migration.testmonitor.models import TestMonitorMigration
from slcli.migration.workspaces import WorkspaceMapping

MAX_LISTED_ITEMS = 10


def format_workspace_mapping(mapping: WorkspaceMapping) -> str:
    """Return each source workspace and the destination workspace it migrates to."""
    return "\n".join(
        [
            "Workspace mapping:",
            *(
                f"  {workspace.source_name} -> {workspace.destination_name}"
                for workspace in mapping.workspaces
            ),
        ]
    )


def format_summary(discovery: TestMonitorDiscovery, files: FileDiscovery) -> str:
    """Return deterministic discovery counts and failures."""
    lines = [
        "Test Monitor discovery:",
        f"  Products: {len(discovery.products)}",
        f"  Results: {len(discovery.results)}",
    ]
    if discovery.failures:
        lines.append(f"  Failed workspaces: {len(discovery.failures)}")
        lines.extend(
            f"    {failure.workspace}: {failure.error_type}" for failure in discovery.failures
        )
        lines.append("  Product workspaces were inferred without the failed workspaces.")
    lines.extend(
        [
            "File discovery:",
            f"  Files: {len(files.files)}",
        ]
    )
    if files.failures:
        lines.append(f"  Failed workspaces: {len(files.failures)}")
        lines.extend(f"    {failure.workspace}: {failure.error_type}" for failure in files.failures)
    return "\n".join(lines)


def failed_items(batches: Sequence[BatchResult]) -> List[FailedItem]:
    """Return the failed items of every batch."""
    return [item for batch in batches for item in batch.failed]


def format_migration_summary(migration: TestMonitorMigration) -> str:
    """Return Test Monitor migration counts, conflicts, and the first failed items."""
    conflicts = [c for batch in migration.products for c in batch.conflicts]
    failed_products = failed_items(migration.products)
    failed_results = failed_items(migration.results)
    lines = [
        "Test Monitor migration:",
        f"  Products migrated: {sum(len(b.migrated) for b in migration.products)}",
        f"  Product conflicts: {len(conflicts)}",
        f"  Products failed: {len(failed_products)}",
        f"  Results migrated: {sum(len(b.migrated) for b in migration.results)}",
        f"  Results failed: {len(failed_results)}",
    ]
    for conflict in conflicts[:MAX_LISTED_ITEMS]:
        lines.append(
            f"    Conflict: product {conflict.source_id} part number "
            f"{conflict.part_number!r} already exists on the destination"
        )
    if len(conflicts) > MAX_LISTED_ITEMS:
        lines.append(f"    +{len(conflicts) - MAX_LISTED_ITEMS} more conflicts (see log)")
    failures = [("product", f) for f in failed_products] + [("result", f) for f in failed_results]
    for kind, item in failures[:MAX_LISTED_ITEMS]:
        details = [f"stage={item.stage}", f"error={item.error_type}"]
        if item.destination_id:
            details.append(f"destination={item.destination_id}")
        lines.append(f"    Failed {kind} {item.source_id}: {' '.join(details)}")
    if len(failures) > MAX_LISTED_ITEMS:
        lines.append(f"    +{len(failures) - MAX_LISTED_ITEMS} more failures (see log)")
    return "\n".join(lines)
