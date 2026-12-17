"""Run migration flows against a Prefect server."""

import logging
from collections.abc import Generator
from contextlib import contextmanager
from typing import Dict, Optional

import click
from prefect.events.worker import EventsWorker
from prefect.settings import (
    PREFECT_API_URL,
    PREFECT_HOME,
    PREFECT_LOGGING_TO_API_ENABLED,
    temporary_settings,
)
from pydantic import ValidationError

from slcli.migration.auth.report import report_missing_permissions_and_prompt_to_continue
from slcli.migration.auth.requirements import check_permissions_needed_for_resource_migration
from slcli.migration.connection import resolve_migration_connection
from slcli.migration.diff import MigrationDiff
from slcli.migration.flows.diff import diff_flow
from slcli.migration.flows.discover import discover_flow
from slcli.migration.flows.migrate import MigrationOutcome, migrate_flow
from slcli.migration.interrupt import raise_if_interrupted
from slcli.migration.prefect_server import ManagedPrefectServer
from slcli.migration.state import MigrationDiscovery, MigrationPlan, MigrationRun
from slcli.migration.summary import format_feed_summary

_logger = logging.getLogger(__name__)


@contextmanager
def prefect_server(
    run: MigrationRun,
    api_url: Optional[str] = None,
    managed_server: Optional[ManagedPrefectServer] = None,
) -> Generator[str, None, None]:
    """Yield a Prefect API URL for a run.

    Args:
        run: Migration run whose ``server_home`` can host a managed server.
        api_url: An externally managed server to use instead; the caller owns its
            lifecycle and database.
        managed_server: An existing server controller, used for interruption cleanup.
    """
    if api_url is not None:
        yield api_url
        return
    with managed_server or ManagedPrefectServer(run.server_home) as managed_api_url:
        try:
            yield managed_api_url
        finally:
            _logger.info("Shutdown: prefect_server=managed")


@contextmanager
def _run_settings(run: MigrationRun, api_url: str) -> Generator[None, None, None]:
    with temporary_settings(
        updates={
            PREFECT_HOME: run.client_home,
            PREFECT_API_URL: api_url,
            PREFECT_LOGGING_TO_API_ENABLED: False,
            "results.local_storage_path": run.results_path,
        }
    ):
        try:
            yield
        finally:
            # Deliver queued task-state events before the server may be stopped.
            EventsWorker.drain_all()


def run_discovery(
    run: MigrationRun,
    source_profile: str,
    destination_profile: str,
    workspace_mappings: Optional[Dict[str, str]],
    api_url: str,
) -> MigrationDiscovery:
    """Run the discovery flow for a migration run on a Prefect server.

    Args:
        run: Migration run that provides the client home and result storage.
        source_profile: Name of the source profile.
        destination_profile: Name of the destination profile.
        workspace_mappings: Source to destination names of the workspaces to discover; all
            workspaces, by name, when None.
        api_url: Prefect API URL from :func:`prefect_server`.
    """
    with _run_settings(run, api_url):
        return discover_flow(
            run.migration_id, source_profile, destination_profile, workspace_mappings
        )


def run_migration(
    run: MigrationRun,
    api_url: str,
) -> MigrationOutcome:
    """Apply a saved plan, finishing discovery first if the run has no plan yet.

    Args:
        run: Migration run that provides the client home and result storage.
        api_url: Prefect API URL from :func:`prefect_server`.
    """
    return _execute_plan(run, api_url, finish_plan(run, api_url))


def apply_saved_plan(run: MigrationRun, api_url: str) -> MigrationOutcome:
    """Apply a completed plan from disk, never running discovery."""
    try:
        plan = _read_plan(run)
    except FileNotFoundError as exc:
        raise click.ClickException(
            f"Migration '{run.migration_id}' has no completed plan."
        ) from exc
    return _execute_plan(run, api_url, plan)


def _execute_plan(run: MigrationRun, api_url: str, plan: MigrationPlan) -> MigrationOutcome:
    raise_if_interrupted()
    inputs = run.inputs
    click.echo("Checking migration permissions...")
    _verify_migration_permissions(
        inputs.source_profile, inputs.destination_profile, plan.discovery, inputs.workspace_mappings
    )
    with _run_settings(run, api_url):
        try:
            return migrate_flow(
                run.migration_id,
                inputs.source_profile,
                inputs.destination_profile,
                inputs.workspace_mappings,
                inputs.product_batch_size,
                inputs.result_batch_size,
                plan.discovery,
                inputs.asset_batch_size,
            )
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc


def _read_plan(run: MigrationRun) -> MigrationPlan:
    try:
        return run.read_plan()
    except FileNotFoundError:
        raise
    except (OSError, ValidationError) as exc:
        raise click.ClickException(
            f"Cannot load the completed plan for migration '{run.migration_id}'. "
            "The plan is unreadable, incomplete, or incompatible. Create a new plan with "
            "'slcli migrate plan'."
        ) from exc
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


def run_diff(run: MigrationRun, api_url: str) -> MigrationDiff:
    """Diff the run's source and destination, saving the detailed diff in the run directory."""
    inputs = run.inputs
    with _run_settings(run, api_url):
        diff = diff_flow(
            run.migration_id,
            inputs.source_profile,
            inputs.destination_profile,
            inputs.workspace_mappings,
        )
    run.diff_path.write_text(diff.model_dump_json(indent=2), encoding="utf-8")
    return diff


def finish_plan(run: MigrationRun, api_url: str) -> MigrationPlan:
    """Return the run's saved plan, finishing discovery first if it has none."""
    try:
        plan = _read_plan(run)
    except FileNotFoundError:
        return create_plan(run, api_url)
    raise_if_interrupted()
    click.echo("Using saved migration plan.")
    return plan


def create_plan(run: MigrationRun, api_url: str) -> MigrationPlan:
    """Discover all selected resources and atomically save the completed plan."""
    inputs = run.inputs
    raise_if_interrupted()
    click.echo("Discovering resources and preparing migration plan...")
    discovery = run_discovery(
        run, inputs.source_profile, inputs.destination_profile, inputs.workspace_mappings, api_url
    )
    raise_if_interrupted()
    try:
        plan = MigrationPlan(migration_id=run.migration_id, discovery=discovery)
    except ValidationError as exc:
        raise click.ClickException("Discovery did not produce a complete migration plan.") from exc

    try:
        run.write_plan(plan)
    except OSError as exc:
        raise click.ClickException(f"Cannot save the migration plan: {exc}") from exc
    _logger.info("Feed plan saved:\n%s", format_feed_summary(plan.discovery.feeds))
    return plan


def _verify_migration_permissions(
    source_profile: str,
    destination_profile: str,
    discovery: MigrationDiscovery,
    workspace_mappings: Optional[Dict[str, str]],
) -> None:
    report_missing_permissions_and_prompt_to_continue(
        lambda: check_permissions_needed_for_resource_migration(
            resolve_migration_connection(source_profile),
            resolve_migration_connection(destination_profile),
            discovery,
            workspace_mappings,
        )
    )
