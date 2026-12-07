"""Human-readable summaries of migration discovery, mapping, and outcomes."""

from collections import Counter
from typing import List, Sequence

from slcli.migration.feeds.models import FeedDiscovery, FeedWarning
from slcli.migration.feeds.validation import MAX_DESCRIPTION_UTF16_UNITS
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
    lines.append(format_feed_summary(feeds))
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
