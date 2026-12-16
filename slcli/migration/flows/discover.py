"""Discovery-only migration flow."""

from typing import Any, Dict, Optional, TypeVar, cast

import click
from prefect import flow
from prefect.futures import PrefectFuture
from prefect.task_runners import TaskRunner, ThreadPoolTaskRunner

from slcli.migration.assets.discovery_task import discover_assets_task
from slcli.migration.assets.planning_task import plan_assets_task
from slcli.migration.auth.report import report_missing_permissions_and_prompt_to_continue
from slcli.migration.auth.requirements import check_permissions_needed_for_discovery
from slcli.migration.connection import resolve_migration_connection
from slcli.migration.feeds.discovery_task import discover_feeds_task
from slcli.migration.feeds.planning_task import plan_feeds_task
from slcli.migration.files.discovery_task import discover_files_task
from slcli.migration.files.planning_task import plan_files_task
from slcli.migration.interrupt import raise_if_interrupted, wait_for_task
from slcli.migration.progress import (
    discovery_activity,
    discovery_found,
    discovery_progress,
    submit_discovery_task,
)
from slcli.migration.state import MigrationDiscovery
from slcli.migration.testmonitor.discovery_task import discover_test_monitor_task
from slcli.migration.testmonitor.planning_task import plan_test_monitor_task
from slcli.migration.workspace_task import (
    discover_workspaces_task,
    find_destination_workspaces_task,
)
from slcli.migration.workspaces import destination_names

_T = TypeVar("_T")


@flow(
    name="systemlink-migration-discovery",
    flow_run_name="migration-discovery-{migration_id}",
    persist_result=True,
    result_serializer="json",
    task_runner=cast(TaskRunner[PrefectFuture[Any]], ThreadPoolTaskRunner(max_workers=4)),
)
def discover_flow(
    migration_id: str,
    source_profile: str,
    destination_profile: str,
    workspace_mappings: Optional[Dict[str, str]],
) -> MigrationDiscovery:
    """Discover source workspaces and resource types concurrently, then plan them.

    Planning reads the destination without changing it. Files and Test Monitor
    resources are reconciled with earlier migrations from the same source. Feeds
    are planned against destination constraints from the persisted discovery
    result, without contacting the destination.

    Args:
        migration_id: Migration that scopes task cache keys.
        source_profile: Name of the source profile.
        destination_profile: Name of the destination profile, used to reconcile resources,
            plan unused file IDs, and plan asset dependencies.
        workspace_mappings: Source to destination names of the workspaces to discover; all
            workspaces, by name, when None.

    Raises:
        WorkspaceMappingError: If a requested workspace does not exist on the source.
    """
    with discovery_progress():
        raise_if_interrupted()
        explicit_workspace_selection = (
            list(workspace_mappings) if workspace_mappings is not None else None
        )
        workspaces = discover_workspaces_task(
            migration_id,
            source_profile,
            explicit_workspace_selection,
        )
        discovery_found(workspaces=len(workspaces.selected))
        raise_if_interrupted()
        discovery_activity("Checking discovery permissions...")
        click.echo("Checking discovery permissions...")
        report_missing_permissions_and_prompt_to_continue(
            lambda: check_permissions_needed_for_discovery(
                resolve_migration_connection(source_profile),
                workspaces,
                explicit_workspace_selection,
            )
        )
        raise_if_interrupted()
        click.echo("Discovering resources...")
        discovery_activity("Discovering and planning resources...")
        discovered_files_future = submit_discovery_task(
            discover_files_task,
            "Files",
            migration_id,
            source_profile,
            workspaces,
        )
        discovered_test_monitor_future = submit_discovery_task(
            discover_test_monitor_task, "Test Monitor", migration_id, source_profile, workspaces
        )
        discovered_assets_future = submit_discovery_task(
            discover_assets_task, "Assets (plan only)", migration_id, source_profile, workspaces
        )
        feeds_future = submit_discovery_task(
            discover_feeds_task,
            "Feeds (plan only)",
            migration_id,
            source_profile,
            workspaces,
            workspace_mappings,
        )
        destination_workspace_ids_future = submit_discovery_task(
            find_destination_workspaces_task,
            "Destination workspaces",
            migration_id,
            destination_profile,
            workspaces,
            workspace_mappings,
        )
        discovered_files = _join(discovered_files_future)
        discovery_found(files=len(discovered_files.files))
        destination_workspace_ids = _join(destination_workspace_ids_future)
        files_future = submit_discovery_task(
            plan_files_task,
            "Planning files",
            migration_id,
            source_profile,
            destination_profile,
            discovered_files,
            destination_workspace_ids,
        )
        files = _join(files_future)
        raise_if_interrupted()
        discovered_assets = _join(discovered_assets_future)
        discovery_found(**{"assets (plan only)": len(discovered_assets.assets)})
        assets_future = submit_discovery_task(
            plan_assets_task,
            "Planning assets",
            migration_id,
            source_profile,
            destination_profile,
            discovered_assets,
            destination_names(workspaces, workspace_mappings),
            files.source_to_destination_id_map,
        )
        raise_if_interrupted()
        discovered_test_monitor = _join(discovered_test_monitor_future)
        discovery_found(
            products=len(discovered_test_monitor.products),
            results=len(discovered_test_monitor.results),
        )
        test_monitor_future = submit_discovery_task(
            plan_test_monitor_task,
            "Planning Test Monitor",
            migration_id,
            source_profile,
            destination_profile,
            discovered_test_monitor,
            destination_workspace_ids,
        )
        raise_if_interrupted()
        feeds = _join(feeds_future)
        discovery_found(**{"feeds (plan only)": len(feeds.feeds), "packages": feeds.package_count})
        raise_if_interrupted()
        planned_feeds_future = submit_discovery_task(
            plan_feeds_task, "Planning feeds", migration_id, feeds
        )
        discovery_activity("Planning resources...")
        assets = _join(assets_future)
        test_monitor = _join(test_monitor_future)
        planned_feeds = _join(planned_feeds_future)
        raise_if_interrupted()
        return MigrationDiscovery(
            workspaces=workspaces,
            files=files,
            test_monitor=test_monitor,
            feeds=planned_feeds,
            assets=assets,
        )


def _join(future: PrefectFuture[_T]) -> _T:
    """Wait for a task while keeping the flow responsive to cancellation."""
    wait_for_task(future)
    result = future.result()
    raise_if_interrupted()
    return result
