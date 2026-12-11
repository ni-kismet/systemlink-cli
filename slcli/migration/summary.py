"""Human-readable summaries of migration discovery, mapping, and outcomes."""

from collections import Counter
from typing import Dict, List, Optional, Sequence

from slcli.migration.assets.models import (
    AssetDiscovery,
    AssetMigration,
    DiscoveredAsset,
    ReconciliationDecision,
    UnmappedFileLinkCause,
)
from slcli.migration.feeds.models import FeedDiscovery, FeedWarning
from slcli.migration.feeds.validation import MAX_DESCRIPTION_UTF16_UNITS
from slcli.migration.files.models import FileDiscovery
from slcli.migration.testmonitor.models import BatchResult, FailedItem, TestMonitorDiscovery
from slcli.migration.testmonitor.models import TestMonitorMigration
from slcli.migration.workspaces import WorkspaceMapping

MAX_LISTED_ITEMS = 10
_UNMAPPED_FILE_CAUSES = {
    "workspace-not-selected": "workspace not selected",
    "source-file-missing": "missing or inaccessible on the source",
}
_RECONCILIATION_LABELS: Dict[ReconciliationDecision, str] = {
    "create": "To create",
    "recreate": "To recreate",
    "resume-merge": "To resume",
    "accepted-existing": "Existing, to adopt",
    "skipped": "Already migrated",
    "conflict": "Conflicts",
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


def _format_bytes(count: int) -> str:
    if count < 1024:
        return f"{count} B"
    size = float(count)
    for unit in ("KiB", "MiB", "GiB", "TiB"):
        size /= 1024
        if size < 1024 or unit == "TiB":
            break
    return f"{size:.1f} {unit} ({count} bytes)"


def format_feed_summary(feeds: FeedDiscovery) -> str:
    """Return the feed plan: included and excluded feeds, renames, packages, and warnings."""
    included = feeds.included
    excluded = [feed for feed in feeds.feeds if feed.decision == "exclude"]
    reasons = Counter(reason.value for feed in excluded for reason in feed.exclusion_reasons)
    lines = [
        "Feeds:",
        f"  Included: {len(included)}",
        f"  Excluded: {len(excluded)}",
        *(f"    {reason}: {count}" for reason, count in sorted(reasons.items())),
    ]
    for feed in excluded[:MAX_LISTED_ITEMS]:
        lines.append(f"    {feed.source_workspace}/{feed.name}: {feed.detail}")
    if len(excluded) > MAX_LISTED_ITEMS:
        lines.append(f"    +{len(excluded) - MAX_LISTED_ITEMS} more excluded feeds (see log)")
    renamed = [feed for feed in included if feed.destination_name != feed.name]
    if renamed:
        lines.append(f"  Renamed: {len(renamed)}")
        lines.extend(
            f"    {feed.source_workspace}/{feed.name} -> {feed.destination_name}"
            for feed in renamed
        )
    missing_md5 = sum(1 for feed in included for p in feed.packages if p.md5 is None)
    lines.extend(
        [
            f"  Packages: {feeds.package_count}",
            f"  Total size: {_format_bytes(feeds.total_bytes)}",
            f"  Packages with unknown size: {feeds.unknown_size_count}",
            f"  Packages without MD5: {missing_md5}",
        ]
    )
    shared = sum(1 for feed in included if FeedWarning.SHARED_PACKAGES in feed.warnings)
    if shared:
        lines.append(
            f"  Feeds sharing packages: {shared} (each feed gets its own copy; "
            "the total size counts every copy)"
        )
    with_sources = sum(
        1 for feed in included if FeedWarning.PACKAGE_SOURCES_NOT_MIGRATED in feed.warnings
    )
    if with_sources:
        lines.append(f"  Feeds with package sources that won't be migrated: {with_sources}")
    not_ready = sum(1 for feed in included if FeedWarning.FEED_NOT_READY in feed.warnings)
    if not_ready:
        lines.append(f"  Feeds not ready on the source: {not_ready}")
    truncated = sum(1 for feed in included if FeedWarning.DESCRIPTION_TRUNCATED in feed.warnings)
    if truncated:
        lines.append(
            f"  Feeds with descriptions truncated to {MAX_DESCRIPTION_UTF16_UNITS} characters: "
            f"{truncated}"
        )
    lines.append(f"  Feeds outside the selected workspaces: {feeds.out_of_scope_count}")
    return "\n".join(lines)


def format_summary(
    discovery: TestMonitorDiscovery, files: FileDiscovery, feeds: FeedDiscovery
) -> str:
    """Return deterministic discovery counts, failures, and the feed plan."""
    lines = [
        "Test Monitor discovery:",
        f"  Products: {len(discovery.products)}",
        f"  Previously migrated products: {len(discovery.previously_migrated_products)}",
        f"  Terminal results: {len(discovery.results)}",
        f"  Previously migrated results: {len(discovery.previously_migrated_results)}",
        f"  Failed workspaces: {len(discovery.failures)}",
        *(f"    {failure.workspace}: {failure.error_type}" for failure in discovery.failures),
    ]
    if discovery.failures:
        lines.append("  Product workspaces were inferred without the failed workspaces.")
    lines.extend(
        [
            "File discovery:",
            f"  Files: {len(files.files)}",
            f"  Previously migrated files: {len(files.previously_migrated)}",
            f"  Failed workspaces: {len(files.failures)}",
            *(f"    {failure.workspace}: {failure.error_type}" for failure in files.failures),
        ]
    )
    lines.append(format_feed_summary(feeds))
    return "\n".join(lines)


def _asset_label(asset: DiscoveredAsset) -> str:
    return f"{asset.name} ({asset.id})" if asset.name else asset.id


def _cause(cause: Optional[UnmappedFileLinkCause]) -> str:
    return _UNMAPPED_FILE_CAUSES[cause] if cause else "cause unknown"


def _limited(items: Sequence[str], where: str = "in the saved plan") -> List[str]:
    lines = [f"    {item}" for item in items[:MAX_LISTED_ITEMS]]
    if len(items) > MAX_LISTED_ITEMS:
        lines.append(f"    +{len(items) - MAX_LISTED_ITEMS} more {where}")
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


def format_asset_reconciliation(migration: AssetMigration) -> str:
    """Return how planned assets reconcile with the destination, with the first problems."""
    counts = Counter(reconciliation.decision for reconciliation in migration.reconciliations)
    conflicts = [
        f"{reconciliation.source_id}: {reconciliation.reason}"
        for reconciliation in migration.reconciliations
        if reconciliation.decision == "conflict"
    ]
    elsewhere = [
        f"{reconciliation.source_id}: expected workspace {reconciliation.expected_workspace}"
        for reconciliation in migration.reconciliations
        if reconciliation.expected_workspace
    ]
    failures = [
        f"batch {failure.batch} ({len(failure.source_ids)} assets): {failure.error_type}"
        for failure in migration.failures
    ]
    return "\n".join(
        [
            "Asset reconciliation:",
            "  Assets are not created or changed yet; this shows how they reconcile with the "
            "destination.",
            *(
                f"  {label}: {counts[decision]}"
                for decision, label in _RECONCILIATION_LABELS.items()
            ),
            *_limited(conflicts, "conflicts (see log)"),
            f"  Existing assets in another workspace: {len(elsewhere)}",
            *_limited(elsewhere, "(see log)"),
            f"  Failed batches: {len(failures)}",
            *_limited(failures, "failures (see log)"),
        ]
    )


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
        f"  Products already migrated: {sum(len(b.already_migrated) for b in migration.products)}",
        f"  Products migrated: {sum(len(b.migrated) for b in migration.products)}",
        f"  Product conflicts: {len(conflicts)}",
        f"  Products failed: {len(failed_products)}",
        f"  Results already migrated: {sum(len(b.already_migrated) for b in migration.results)}",
        f"  Incomplete results deleted: {sum(len(b.deleted) for b in migration.results)}",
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
