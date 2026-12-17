"""Apply a migration plan by synchronizing workspaces and migrating resources."""

import logging
from typing import Dict, Optional, TypeVar

import click
from prefect import flow
from prefect.futures import PrefectFuture
from pydantic import ConfigDict, Field

from slcli.migration.assets.migration_task import migrate_assets_task
from slcli.migration.assets.models import AssetMigration
from slcli.migration.auth.report import report_missing_permissions_and_prompt_to_continue
from slcli.migration.auth.requirements import check_permissions_needed_for_user_migration
from slcli.migration.connection import resolve_migration_connection
from slcli.migration.feeds.apply_task import migrate_feeds_task
from slcli.migration.feeds.models import FeedMigration
from slcli.migration.files.models import FileTransfer
from slcli.migration.files.transfer_task import transfer_files_task
from slcli.migration.flows.service import migration_task_runner
from slcli.migration.interrupt import raise_if_interrupted, wait_for_task
from slcli.migration.schema import VersionedModel
from slcli.migration.state import MigrationDiscovery
from slcli.migration.summary import MAX_LISTED_ITEMS, format_feed_migration_summary
from slcli.migration.testmonitor.migration_task import migrate_test_monitor_task
from slcli.migration.testmonitor.models import TestMonitorMigration
from slcli.migration.users.migration_task import migrate_users_task
from slcli.migration.users.models import UserMigrationSelections
from slcli.migration.users.select_task import select_users_task
from slcli.migration.workspace_task import synchronize_workspaces_task
from slcli.migration.workspaces import WorkspaceMapping

_logger = logging.getLogger("slcli.migration")
_T = TypeVar("_T")


class MigrationOutcome(VersionedModel):
    """Workspace mapping, discovery, and migration outcomes of one run."""

    model_config = ConfigDict(frozen=True)

    mapping: WorkspaceMapping
    discovery: MigrationDiscovery
    test_monitor: TestMonitorMigration
    files: FileTransfer
    assets: AssetMigration = Field(default_factory=AssetMigration)
    feeds: FeedMigration = Field(default_factory=FeedMigration)


def format_file_transfer_summary(transfer: FileTransfer) -> str:
    """Returns a formatted summary of the file transfer results."""
    lines = [
        "File transfer:",
        f"  Transferred: {transfer.transferred}",
        f"  Already present: {transfer.already_present}",
        f"  Failed: {len(transfer.failures)}",
        *(
            f"    Failed file {failure.id}: workspace={failure.workspace} error={failure.error_type}"
            for failure in transfer.failures[:MAX_LISTED_ITEMS]
        ),
    ]
    if len(transfer.failures) > MAX_LISTED_ITEMS:
        lines.append(f"    +{len(transfer.failures) - MAX_LISTED_ITEMS} more failures (see log)")
    return "\n".join(lines)


@flow(
    name="systemlink-migration",
    flow_run_name="migration-{migration_id}",
    persist_result=True,
    result_serializer="json",
    task_runner=migration_task_runner(),
)
def migrate_flow(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    workspace_mappings: Optional[Dict[str, str]],
    product_batch_size: int,
    result_batch_size: int,
    discovery: MigrationDiscovery,
    asset_batch_size: int,
) -> MigrationOutcome:
    """Apply previously discovered resources to the destination.

    Interactive user review/selection follows workspace synchronization, then all other migrations
    run in parallel.

    Args:
        migration_id: Migration that scopes task cache keys.
        source_profile: Name of the source profile.
        destination_profile: Name of the destination profile.
        workspace_mappings: Source to destination workspace names; all by name when None.
        product_batch_size: Products per migration task.
        result_batch_size: Results, with their steps, per migration task.
        discovery: Completed discovery results, including the planned file IDs.
        asset_batch_size: Assets per reconciliation task.
    """
    raise_if_interrupted()
    click.echo("Creating missing destination workspaces...")
    mapping = synchronize_workspaces_task(
        migration_id, destination_profile, discovery.workspaces, workspace_mappings
    )
    raise_if_interrupted()
    click.echo("Reviewing users...")
    selected_users = select_users_task(source_profile, mapping)
    raise_if_interrupted()
    _verify_user_migration_permissions(destination_profile, selected_users)
    raise_if_interrupted()
    click.echo("Migrating resources...")
    users_future = migrate_users_task.submit(destination_profile, selected_users)
    files_future = transfer_files_task.submit(
        migration_id, source_profile, destination_profile, discovery.files, mapping
    )
    test_monitor_future = migrate_test_monitor_task.submit(
        migration_id,
        source_profile,
        destination_profile,
        mapping,
        discovery.test_monitor,
        product_batch_size,
        result_batch_size,
        discovery.files.source_to_destination_id_map,
    )
    assets_future = migrate_assets_task.submit(
        migration_id,
        destination_profile,
        discovery.assets,
        asset_batch_size,
    )
    feeds_future = migrate_feeds_task.submit(
        migration_id, source_profile, destination_profile, discovery.feeds, mapping
    )
    join("User", users_future)
    # Join feeds before services whose failure would raise and suppress the feed summary.
    feeds = join("Feed", feeds_future)
    feeds_summary = format_feed_migration_summary(feeds, migration_id)
    _logger.info(feeds_summary)
    click.echo(feeds_summary)
    test_monitor_result = join("Test Monitor", test_monitor_future)
    files = join("File", files_future)
    assets = join("Asset", assets_future)

    files_summary = format_file_transfer_summary(files)
    _logger.info(files_summary)
    click.echo(files_summary)

    return MigrationOutcome(
        mapping=mapping,
        discovery=discovery,
        test_monitor=test_monitor_result,
        files=files,
        assets=assets,
        feeds=feeds,
    )


def _verify_user_migration_permissions(
    profile: str, selected_users: UserMigrationSelections
) -> None:
    if selected_users.users:
        report_missing_permissions_and_prompt_to_continue(
            lambda: check_permissions_needed_for_user_migration(
                resolve_migration_connection(profile), selected_users
            )
        )


def join(label: str, future: PrefectFuture[_T]) -> _T:
    """Wait for a task without delaying the flow's cancellation checkpoint.

    Args:
        label: Resource name to include in failure logs.
        future: The Prefect future to wait on.

    Returns:
        The future's result.

    """
    wait_for_task(future)
    if not future.state.is_completed():
        _logger.error("%s migration failed: %s", label, future.state.message)
    return future.result()
