"""Tests for migration summaries."""

from datetime import datetime, timezone

from slcli.migration.assets.models import (
    AssetDiscovery,
    AssetLocation,
    DiscoveredAsset,
    UnmappedFileLink,
)
from slcli.migration.files.models import DiscoveredFile, FileDiscovery
from slcli.migration.summary import format_asset_plan, format_migration_summary, format_summary
from slcli.migration.testmonitor.models import (
    BatchResult,
    DiscoveredProduct,
    DiscoveredResult,
    FailedItem,
    MigratedItem,
    ProductConflict,
    TestMonitorDiscovery,
    WorkspaceFailure,
)
from slcli.migration.testmonitor.models import TestMonitorMigration

DISCOVERY = TestMonitorDiscovery(
    products=(DiscoveredProduct(id="p", workspace="Lab"),),
    results=(
        DiscoveredResult(
            id="r",
            product_id="p",
            workspace="Lab",
            status="PASSED",
            updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        ),
    ),
    failures=(WorkspaceFailure(workspace="Broken", error_type="HTTPError"),),
    workspaces=("Broken", "Lab"),
)
FILES = FileDiscovery(
    files=(DiscoveredFile(id="f", workspace="Lab", name="a.txt", size_bytes=3),),
    failures=(WorkspaceFailure(workspace="Broken", error_type="HTTPError"),),
    workspaces=("Broken", "Lab"),
)

MIGRATION = TestMonitorMigration(
    products=(
        BatchResult(
            resource="products",
            batch=0,
            migrated=(MigratedItem(source_id="p1", destination_id="d1"),),
            conflicts=(
                ProductConflict(
                    source_id="p2",
                    part_number="PN-2",
                    expected_workspace="Dest-id",
                ),
            ),
        ),
    ),
    results=(
        BatchResult(
            resource="results",
            batch=0,
            migrated=(MigratedItem(source_id="r1", destination_id="dr1", steps=3),),
            failed=(
                FailedItem(
                    source_id="r2", stage="steps", error_type="HTTPError", destination_id="dr2"
                ),
            ),
        ),
    ),
)


def test_summary_is_deterministic() -> None:
    """The summary reports counts and each failed workspace."""
    assert format_summary(DISCOVERY, FILES) == (
        "Test Monitor discovery:\n"
        "  Products: 1\n"
        "  Terminal results: 1\n"
        "  Failed workspaces: 1\n"
        "    Broken: HTTPError\n"
        "  Product workspaces were inferred without the failed workspaces.\n"
        "File discovery:\n"
        "  Files: 1\n"
        "  Failed workspaces: 1\n"
        "    Broken: HTTPError"
    )


def test_summary_omits_failure_note_without_failures() -> None:
    """The inference caveat appears only when a workspace failed."""
    summary = format_summary(DISCOVERY.model_copy(update={"failures": ()}), FILES)

    assert "  Failed workspaces: 0\nFile discovery:" in summary


def test_migration_summary_lists_conflicts_and_failures() -> None:
    """Counts precede conflict and failure details with their identifiers."""
    assert format_migration_summary(MIGRATION) == (
        "Test Monitor migration:\n"
        "  Products migrated: 1\n"
        "  Product conflicts: 1\n"
        "  Products failed: 0\n"
        "  Results migrated: 1\n"
        "  Results failed: 1\n"
        "    Conflict: product p2 part number 'PN-2' already exists on the destination\n"
        "    Failed result r2: stage=steps error=HTTPError destination=dr2"
    )


def test_migration_summary_truncates_long_failure_lists() -> None:
    """Only the first failures are listed; the remainder points at the log."""
    failed = tuple(
        FailedItem(source_id=f"r{i}", stage="create", error_type="HTTPError") for i in range(12)
    )
    migration = TestMonitorMigration(
        results=(BatchResult(resource="results", batch=0, failed=failed),)
    )

    summary = format_migration_summary(migration)

    assert "Failed result r9:" in summary
    assert "Failed result r10:" not in summary
    assert "+2 more failures (see log)" in summary


def test_asset_plan_lists_exclusions_and_warnings_with_guidance() -> None:
    """Counts precede each exclusion and warning, followed by what the administrator can do."""
    plan = AssetDiscovery(
        assets=(
            DiscoveredAsset(
                id="a1",
                workspace="Lab",
                name="DAQ",
                decision="include",
                location=AssetLocation(minion_id="minion-1"),
                missing_destination_system=True,
                unmapped_file_links=(
                    UnmappedFileLink(file_id="f1", cause="workspace-not-selected"),
                    UnmappedFileLink(file_id="f2", cause="source-file-missing"),
                ),
            ),
            DiscoveredAsset(
                id="a2",
                workspace="Lab",
                decision="exclude",
                exclusion_reason="no destination workspace mapping",
            ),
        ),
        out_of_scope_count=3,
    )

    assert format_asset_plan(plan) == (
        "Asset plan:\n"
        "  Assets are not migrated yet; this shows how they will be migrated.\n"
        "  Included: 1\n"
        "  Excluded: 1\n"
        "    a2: no destination workspace mapping\n"
        "  Outside selected workspaces: 3\n"
        "  Assets without a destination system: 1\n"
        "    DAQ (a1): minion minion-1\n"
        "  These assets will still be migrated and connect when their system moves to the "
        "destination.\n"
        "  Unmapped file links: 2\n"
        "    DAQ (a1): file f1 (workspace not selected)\n"
        "    DAQ (a1): file f2 (missing or inaccessible on the source)\n"
        "  These assets will be migrated without their unmapped file links. To keep a link, "
        "select its file's workspace or fix the link on the source, then create a new plan."
    )


def test_asset_plan_lists_only_counts_for_clean_assets() -> None:
    """An asset plan without warnings shows only counts."""
    plan = AssetDiscovery(
        assets=(DiscoveredAsset(id="a1", workspace="Lab", decision="include"),),
    )

    assert format_asset_plan(plan) == (
        "Asset plan:\n"
        "  Assets are not migrated yet; this shows how they will be migrated.\n"
        "  Included: 1\n"
        "  Excluded: 0\n"
        "  Outside selected workspaces: 0\n"
        "  Assets without a destination system: 0\n"
        "  Unmapped file links: 0"
    )


def test_asset_plan_truncates_long_warning_lists() -> None:
    """Only the first links are listed; the remainder points at the saved plan."""
    plan = AssetDiscovery(
        assets=(
            DiscoveredAsset(
                id="a1",
                workspace="Lab",
                decision="include",
                unmapped_file_links=tuple(UnmappedFileLink(file_id=f"f{i}") for i in range(12)),
            ),
        ),
    )

    summary = format_asset_plan(plan)

    assert "a1: file f9 (cause unknown)" in summary
    assert "a1: file f10" not in summary
    assert "+2 more in the saved plan" in summary
