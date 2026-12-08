"""Human-readable summaries of migration discovery, mapping, and outcomes."""

from typing import List, Optional, Sequence

from slcli.migration.assets.models import AssetDiscovery, DiscoveredAsset, UnmappedFileLinkCause
from slcli.migration.files.models import FileDiscovery
from slcli.migration.testmonitor.models import BatchResult, FailedItem, TestMonitorDiscovery
from slcli.migration.testmonitor.models import TestMonitorMigration
from slcli.migration.workspaces import WorkspaceMapping

MAX_LISTED_ITEMS = 10
_UNMAPPED_FILE_CAUSES = {
    "workspace-not-selected": "workspace not selected",
    "source-file-missing": "missing or inaccessible on the source",
}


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
        f"  Terminal results: {len(discovery.results)}",
        f"  Failed workspaces: {len(discovery.failures)}",
        *(f"    {failure.workspace}: {failure.error_type}" for failure in discovery.failures),
    ]
    if discovery.failures:
        lines.append("  Product workspaces were inferred without the failed workspaces.")
    lines.extend(
        [
            "File discovery:",
            f"  Files: {len(files.files)}",
            f"  Failed workspaces: {len(files.failures)}",
            *(f"    {failure.workspace}: {failure.error_type}" for failure in files.failures),
        ]
    )
    return "\n".join(lines)


def _asset_label(asset: DiscoveredAsset) -> str:
    return f"{asset.name} ({asset.id})" if asset.name else asset.id


def _cause(cause: Optional[UnmappedFileLinkCause]) -> str:
    return _UNMAPPED_FILE_CAUSES[cause] if cause else "cause unknown"


def _limited(items: Sequence[str]) -> List[str]:
    lines = [f"    {item}" for item in items[:MAX_LISTED_ITEMS]]
    if len(items) > MAX_LISTED_ITEMS:
        lines.append(f"    +{len(items) - MAX_LISTED_ITEMS} more in the saved plan")
    return lines


def format_asset_plan(plan: AssetDiscovery) -> str:
    """Return asset plan counts and the first exclusions and warnings of each kind."""
    included = [asset for asset in plan.assets if asset.decision == "include"]
    excluded = [
        f"{_asset_label(asset)}: {asset.exclusion_reason}"
        for asset in plan.assets
        if asset.decision == "exclude"
    ]
    missing_systems = [
        f"{_asset_label(asset)}: minion {asset.location.minion_id}"
        for asset in included
        if asset.missing_destination_system
    ]
    unmapped_links = [
        f"{_asset_label(asset)}: file {link.file_id} ({_cause(link.cause)})"
        for asset in included
        for link in asset.unmapped_file_links
    ]
    lines = [
        "Asset plan:",
        "  Assets are not migrated yet; this shows how they will be migrated.",
        f"  Included: {len(included)}",
        f"  Excluded: {len(excluded)}",
        *_limited(excluded),
        f"  Outside selected workspaces: {plan.out_of_scope_count}",
        f"  Assets without a destination system: {len(missing_systems)}",
        *_limited(missing_systems),
    ]
    if missing_systems:
        lines.append(
            "  These assets will still be migrated and connect when their system moves to the "
            "destination."
        )
    lines.extend([f"  Unmapped file links: {len(unmapped_links)}", *_limited(unmapped_links)])
    if unmapped_links:
        lines.append(
            "  These assets will be migrated without their unmapped file links. To keep a link, "
            "select its file's workspace or fix the link on the source, then create a new plan."
        )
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
