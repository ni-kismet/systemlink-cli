"""Tests for migration summaries."""

from datetime import datetime, timezone

from slcli.migration.assets.models import (
    AssetApplication,
    AssetBatchFailure,
    AssetBatchReconciliation,
    AssetDiscovery,
    AssetLocation,
    AssetMigration,
    DiscoveredAsset,
    MigratedAsset,
    UnmappedFileLink,
)
from slcli.migration.feeds.models import (
    DiscoveredFeed,
    DiscoveredPackage,
    FeedConflict,
    FeedDiscovery,
    FeedExclusionReason,
    FeedReconciliation,
    PackageConflict,
    PackageReconciliation,
)
from slcli.migration.feeds.planning import plan_feeds
from slcli.migration.files.models import DiscoveredFile, FileDiscovery, FileFailure, FileTransfer
from slcli.migration.flows.migrate import format_file_transfer_summary
from slcli.migration.summary import (
    format_asset_plan,
    format_asset_migration,
    format_feed_summary,
    format_migration_summary,
    format_summary,
)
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
            started_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        ),
    ),
    failures=(WorkspaceFailure(workspace="Broken", error_type="HTTPError"),),
    workspaces=("Broken", "Lab"),
)
FILES = FileDiscovery(
    files=(DiscoveredFile(id="f", workspace="Lab", name="a.txt", size_bytes=3),),
    previously_migrated=(DiscoveredFile(id="old", workspace="Lab"),),
    failures=(WorkspaceFailure(workspace="Broken", error_type="HTTPError"),),
    workspaces=("Broken", "Lab"),
)

MIGRATION = TestMonitorMigration(
    products=(
        BatchResult(
            resource="products",
            batch=0,
            migrated=(MigratedItem(source_id="p1", destination_id="d1"),),
            already_migrated=(MigratedItem(source_id="p0", destination_id="d0"),),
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
            already_migrated=(MigratedItem(source_id="r0", destination_id="dr0"),),
            deleted=(MigratedItem(source_id="r3", destination_id="dr3"),),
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
    assert format_summary(DISCOVERY, FILES, FeedDiscovery()) == (
        "Test Monitor discovery:\n"
        "  Products: 1\n"
        "  Previously migrated products: 0\n"
        "  Terminal results: 1\n"
        "  Previously migrated results: 0\n"
        "  Failed workspaces: 1\n"
        "    Broken: HTTPError\n"
        "  Product workspaces were inferred without the failed workspaces.\n"
        "File discovery:\n"
        "  Files: 1\n"
        "  Previously migrated files: 1\n"
        "  Failed workspaces: 1\n"
        "    Broken: HTTPError\n"
        "Feeds:\n"
        "  Included: 0\n"
        "  Excluded: 0\n"
        "  Packages: 0\n"
        "  Total size: 0 B\n"
        "  Packages with unknown size: 0\n"
        "  Packages without MD5: 0\n"
        "  Feeds outside the selected workspaces: 0"
    )


def test_summary_omits_failure_note_without_failures() -> None:
    """The inference caveat appears only when a workspace failed."""
    summary = format_summary(DISCOVERY.model_copy(update={"failures": ()}), FILES, FeedDiscovery())

    assert "  Failed workspaces: 0\nFile discovery:" in summary


def test_migration_summary_lists_conflicts_and_failures() -> None:
    """Counts precede conflict and failure details with their identifiers."""
    assert format_migration_summary(MIGRATION) == (
        "Test Monitor migration:\n"
        "  Products already migrated: 1\n"
        "  Products migrated: 1\n"
        "  Product conflicts: 1\n"
        "  Products failed: 0\n"
        "  Results already migrated: 1\n"
        "  Incomplete results deleted: 1\n"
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


def _feed(
    feed_id: str,
    name: str,
    *packages: DiscoveredPackage,
    workspace: str = "Lab",
    platform: str = "windows",
) -> DiscoveredFeed:
    return DiscoveredFeed(
        id=feed_id,
        name=name,
        platform=platform,
        source_workspace=workspace,
        destination_workspace=workspace,
        packages=packages,
        decision="include",
    )


def test_feed_summary_lists_plan_counts_exclusions_and_renames() -> None:
    """Included and excluded feeds, renames, package totals, and warnings appear."""
    shared = DiscoveredPackage(id="shared", file_name="s.nipkg", size_bytes=1024, md5="aa")
    plan = plan_feeds(
        FeedDiscovery(
            feeds=(
                _feed("1", ".NET packages", shared).model_copy(update={"ready": False}),
                _feed(
                    "2", "Drivers", shared, DiscoveredPackage(id="u", file_name="u.nipkg")
                ).model_copy(update={"description": "d" * 501}),
                _feed("3", "Bad", DiscoveredPackage(id="b", file_name="b.deb", md5="bb")),
                _feed("4", "Linux", platform="vxworks").model_copy(
                    update={"package_sources": ("http://example",)}
                ),
                DiscoveredFeed(
                    id="5",
                    name="Unmapped",
                    platform="windows",
                    source_workspace="Other",
                    decision="exclude",
                    exclusion_reasons=(FeedExclusionReason.NO_WORKSPACE_MAPPING,),
                ),
            ),
            out_of_scope_count=4,
        )
    )

    assert format_feed_summary(plan) == (
        "Feeds:\n"
        "  Included: 2\n"
        "  Excluded: 3\n"
        "    invalid_packages: 1\n"
        "    no_workspace_mapping: 1\n"
        "    unsupported_platform: 1\n"
        "    Lab/Bad: invalid packages: b.deb (incompatible_extension)\n"
        '    Lab/Linux: unsupported platform "vxworks"\n'
        '    Other/Unmapped: no destination workspace mapping for "Other"\n'
        "  Renamed: 1\n"
        "    Lab/.NET packages -> NET packages\n"
        "  Packages: 3\n"
        "  Total size: 2.0 KiB (2048 bytes)\n"
        "  Packages with unknown size: 1\n"
        "  Packages without MD5: 1\n"
        "  Feeds sharing packages: 2 (each feed gets its own copy; the total size counts "
        "every copy)\n"
        "  Feeds not ready on the source: 1\n"
        "  Feeds with descriptions truncated to 500 characters: 1\n"
        "  Feeds outside the selected workspaces: 4"
    )


def test_feed_summary_caps_excluded_feeds_but_lists_every_rename() -> None:
    """Excluded feeds are capped with a pointer to the log; renames are never capped."""
    excluded = tuple(_feed(f"x{i}", f"Bad{i:02}", platform="vxworks") for i in range(12))
    renamed = tuple(_feed(f"r{i}", f"{i:02} feed {i}") for i in range(12))

    summary = format_feed_summary(plan_feeds(FeedDiscovery(feeds=excluded + renamed)))

    assert "Lab/Bad09:" in summary
    assert "Lab/Bad10:" not in summary
    assert "+2 more excluded feeds (see log)" in summary
    assert "  Renamed: 12" in summary
    assert all(f"Lab/{i:02} feed {i} -> feed {i}" in summary for i in range(12))


def test_feed_summary_reports_package_sources() -> None:
    """Included feeds with package sources are counted."""
    plan = plan_feeds(
        FeedDiscovery(
            feeds=(_feed("1", "Lab").model_copy(update={"package_sources": ("http://x",)}),)
        )
    )

    assert "  Feeds with package sources that won't be migrated: 1" in format_feed_summary(plan)


def test_feed_summary_reports_reconciliation_and_feed_limit() -> None:
    """Destination actions, conflicts, unreadable feeds, and limit warnings are summarized."""
    create = _feed(
        "create",
        "Create",
        DiscoveredPackage(id="create-p", file_name="create.nipkg"),
    ).model_copy(
        update={
            "destination_name": "Create",
            "reconciliation": FeedReconciliation(action="create"),
        }
    )
    reuse = _feed(
        "reuse",
        "Reuse",
        DiscoveredPackage(id="upload-p", file_name="upload.nipkg"),
        DiscoveredPackage(id="accepted-p", file_name="accepted.nipkg"),
        DiscoveredPackage(id="conflict-p", file_name="conflict.nipkg"),
    ).model_copy(
        update={
            "destination_name": "Reuse",
            "reconciliation": FeedReconciliation(
                action="reuse",
                destination_feed_id="destination-reuse",
                packages=(
                    PackageReconciliation(package_id="upload-p", action="upload"),
                    PackageReconciliation(
                        package_id="accepted-p",
                        action="accept_existing",
                        destination_package_id="package-accepted",
                    ),
                    PackageReconciliation(
                        package_id="conflict-p",
                        action="content_conflict",
                        destination_package_id="package-conflict",
                        conflict=PackageConflict.MD5_MISMATCH,
                    ),
                ),
            ),
        }
    )
    existing = _feed(
        "existing", "Existing", DiscoveredPackage(id="existing-p", file_name="existing.nipkg")
    ).model_copy(
        update={
            "destination_name": "Existing",
            "reconciliation": FeedReconciliation(action="accept_existing"),
        }
    )
    skipped = _feed("skipped", "Skipped").model_copy(
        update={
            "destination_workspace": "Mapped",
            "destination_name": "Skipped",
            "reconciliation": FeedReconciliation(
                action="skip",
                matching_feed_ids=("destination-skip",),
                conflicts=(FeedConflict.DESCRIPTION,),
            ),
        }
    )

    summary = format_feed_summary(
        FeedDiscovery(
            feeds=(create, reuse, existing, skipped),
            destination_feed_count=1000,
        )
    )

    assert (
        "  Destination: create 1, reuse 1 (1 packages to upload, 1 accepted), "
        "already migrated 1, conflicts 1"
    ) in summary
    assert (
        'Conflict: "Mapped/Skipped": destination feed destination-skip has a different '
        "description"
    ) in summary
    assert (
        'Package conflict: "Lab/Reuse" conflict.nipkg: md5_mismatch '
        "(destination package package-conflict)"
    ) in summary
    assert (
        "Warning: 1000 destination feeds + 1 to create exceeds the destination 1000-feed limit"
        in summary
    )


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
                destination_workspace="Target",
                existing_destination_id="d1",
                existing_in_other_workspace=True,
            ),
            DiscoveredAsset(
                id="a2",
                workspace="Lab",
                decision="exclude",
                exclusion_reason="no destination workspace mapping",
            ),
        ),
        previously_migrated=(DiscoveredAsset(id="a3", workspace="Lab", decision="include"),),
        out_of_scope_count=3,
    )

    assert format_asset_plan(plan) == (
        "Asset plan:\n"
        "  Assets are not migrated yet; this shows how they will be migrated.\n"
        "  Included: 1\n"
        "    Accepted existing assets: 1\n"
        "  Excluded: 1\n"
        "    a2: no destination workspace mapping\n"
        "  Previously migrated: 1\n"
        "  Outside selected workspaces: 3\n"
        "  Assets without a destination system: 1\n"
        "    DAQ (a1): minion minion-1\n"
        "  These assets will still be migrated and connect when their system moves to the "
        "destination.\n"
        "  Unmapped file links: 2\n"
        "    DAQ (a1): file f1 (workspace not selected)\n"
        "    DAQ (a1): file f2 (missing or inaccessible on the source)\n"
        "  These assets will be migrated without their unmapped file links. To keep a link, "
        "select its file's workspace or fix the link on the source, then create a new plan.\n"
        "  Accepted existing assets in another workspace: 1\n"
        "    DAQ (a1): mapped to Target\n"
        "  These assets will stay in their current destination workspace."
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
        "    Accepted existing assets: 0\n"
        "  Excluded: 0\n"
        "  Previously migrated: 0\n"
        "  Outside selected workspaces: 0\n"
        "  Assets without a destination system: 0\n"
        "  Unmapped file links: 0\n"
        "  Accepted existing assets in another workspace: 0"
    )


def test_asset_migration_counts_applications_and_lists_problems() -> None:
    """Counts of what was written precede the details of each conflict and failure."""
    migration = AssetMigration(
        batches=(
            AssetBatchReconciliation(
                batch=0,
                already_migrated=(MigratedAsset(source_id="a2", destination_id="d2"),),
            ),
        ),
        applications=(
            AssetApplication(source_id="a1", action="created", destination_id="n1"),
            AssetApplication(source_id="a3", action="recreated", destination_id="n3"),
            AssetApplication(
                source_id="a4",
                action="accepted-existing",
                destination_id="d4",
                conflicts=("custom-calibration-interval", "file-links"),
            ),
            AssetApplication(source_id="a5", action="resumed", destination_id="d5"),
            AssetApplication(
                source_id="a6", action="conflict", reason="Skyline.AlreadyExists: exists"
            ),
            AssetApplication(source_id="a7", action="failed", reason="NotAcknowledged"),
        ),
        failures=(AssetBatchFailure(batch=2, source_ids=("a6", "a7"), error_type="HTTPError"),),
    )

    assert format_asset_migration(migration) == (
        "Asset migration:\n"
        "  Written assets stay incomplete until their calibration history is migrated.\n"
        "  Already migrated: 1\n"
        "  Created: 1\n"
        "  Created again after an earlier attempt: 1\n"
        "  Accepted existing assets: 1\n"
        "  Accepted existing assets resumed after an earlier attempt: 1\n"
        "  Conflicts or failures: 2\n"
        "    a6: conflict, Skyline.AlreadyExists: exists\n"
        "    a7: failed, NotAcknowledged\n"
        "  Accepted existing assets left unchanged where they differ: 1\n"
        "    a4: custom-calibration-interval, file-links\n"
        "  Failed batches: 1\n"
        "    batch 2 (2 assets): HTTPError"
    )


def test_asset_migration_truncates_long_problem_lists() -> None:
    """Only the first problems are listed; the remainder points at the log."""
    applications = tuple(
        AssetApplication(source_id=f"a{i}", action="failed", reason="NotAcknowledged")
        for i in range(12)
    )
    migration = AssetMigration(applications=applications)

    summary = format_asset_migration(migration)

    assert "a9: failed, NotAcknowledged" in summary
    assert "a10: failed" not in summary
    assert "+2 more (see log)" in summary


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


def test_file_transfer_summary_reports_partial_outcomes() -> None:
    """A completed file task must not hide failed files behind its successful transfers."""
    outcome = FileTransfer(
        transferred=2,
        already_present=1,
        failures=(FileFailure(id="bad", workspace="Lab", error_type="HTTPError"),),
    )

    assert format_file_transfer_summary(outcome) == (
        "File transfer:\n"
        "  Transferred: 2\n"
        "  Already present: 1\n"
        "  Failed: 1\n"
        "    Failed file bad: workspace=Lab error=HTTPError"
    )
