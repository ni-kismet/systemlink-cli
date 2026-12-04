"""Run migration flows against a Prefect server."""

from collections.abc import Generator
from contextlib import contextmanager
from typing import Dict, List, Optional

import click
from prefect.events.worker import EventsWorker
from prefect.settings import (
    PREFECT_API_URL,
    PREFECT_HOME,
    PREFECT_LOGGING_TO_API_ENABLED,
    temporary_settings,
)
from pydantic import ValidationError

from slcli.migration.authorization import (
    check_discovery_permissions,
    check_migration_permissions,
)
from slcli.migration.authorization_report import report_permission_findings
from slcli.migration.connection import resolve_migration_connection
from slcli.migration.flows.discover import discover_flow
from slcli.migration.flows.migrate import MigrationOutcome, migrate_flow
from slcli.migration.prefect_server import ManagedPrefectServer
from slcli.migration.state import MigrationDiscovery, MigrationPlan, MigrationRun


@contextmanager
def prefect_server(run: MigrationRun, api_url: Optional[str] = None) -> Generator[str, None, None]:
    """Yield a Prefect API URL for a run.

    Args:
        run: Migration run whose ``server_home`` can host a managed server.
        api_url: An externally managed server to use instead; the caller owns its
            lifecycle and database.
    """
    if api_url is not None:
        yield api_url
        return
    with ManagedPrefectServer(run.server_home) as managed_api_url:
        yield managed_api_url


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
    workspaces: Optional[List[str]],
    api_url: str,
) -> MigrationDiscovery:
    """Run the discovery flow for a migration run on a Prefect server.

    Args:
        run: Migration run that provides the client home and result storage.
        source_profile: Name of the source profile.
        destination_profile: Name of the destination profile.
        workspaces: Source workspace names to discover; all workspaces when None.
        api_url: Prefect API URL from :func:`prefect_server`.
    """
    with _run_settings(run, api_url):
        return discover_flow(run.migration_id, source_profile, destination_profile, workspaces)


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
    inputs = run.inputs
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


def finish_plan(run: MigrationRun, api_url: str) -> MigrationPlan:
    """Return the run's saved plan, finishing discovery first if it has none."""
    try:
        return _read_plan(run)
    except FileNotFoundError:
        return create_plan(run, api_url)


def create_plan(run: MigrationRun, api_url: str) -> MigrationPlan:
    """Discover all selected resources and atomically save the completed plan."""
    inputs = run.inputs
    mappings = inputs.workspace_mappings
    _verify_source_permissions(inputs.source_profile, mappings)
    workspaces = list(mappings) if mappings is not None else None
    discovery = run_discovery(
        run, inputs.source_profile, inputs.destination_profile, workspaces, api_url
    )
    try:
        plan = MigrationPlan(migration_id=run.migration_id, discovery=discovery)
    except ValidationError as exc:
        raise click.ClickException("Discovery did not produce a complete migration plan.") from exc

    try:
        run.write_plan(plan)
    except OSError as exc:
        raise click.ClickException(f"Cannot save the migration plan: {exc}") from exc
    return plan


def _verify_source_permissions(profile: str, mappings: dict[str, str] | None) -> None:
    source = resolve_migration_connection(profile)
    report = check_discovery_permissions(source, mappings)
    report_permission_findings(report, "discovery")


def _verify_migration_permissions(
    source_profile: str,
    destination_profile: str,
    discovery: MigrationDiscovery,
    workspace_mappings: Optional[Dict[str, str]],
) -> None:
    source = resolve_migration_connection(source_profile)
    destination = resolve_migration_connection(destination_profile)
    report = check_migration_permissions(source, destination, discovery, workspace_mappings)
    report_permission_findings(report, "plan")
