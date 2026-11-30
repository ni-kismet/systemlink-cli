"""Compose a migration run for the ``migrate`` command."""

import logging
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple, TypeVar
from urllib.parse import urlparse

import click
import requests
from pydantic import ValidationError

from slcli._version import __version__
from slcli.migration.connection import MigrationConnection, resolve_migration_connection
from slcli.migration.files.models import FileDiscovery
from slcli.migration.flows.migrate import MigrationOutcome
from slcli.migration.orchestration import (
    apply_saved_plan,
    finish_plan,
    prefect_server,
    run_migration,
)
from slcli.migration.state import (
    DEFAULT_PRODUCT_BATCH_SIZE,
    DEFAULT_RESULT_BATCH_SIZE,
    MigrationRun,
    RunMetadata,
    create_migration_run,
    open_migration_run,
)
from slcli.migration.summary import (
    failed_items,
    format_migration_summary,
    format_summary,
    format_workspace_mapping,
)
from slcli.migration.testmonitor.models import TestMonitorDiscovery
from slcli.migration.workspaces import WorkspaceMappingError
from slcli.utils import handle_api_error

_logger = logging.getLogger("slcli.migration")
MIGRATION_LOG = "migration.log"
_T = TypeVar("_T")


def start_migration(
    source_profile: str,
    destination_profile: str,
    workspace_mappings: Optional[Dict[str, str]],
    prefect_api_url: Optional[str],
    product_batch_size: int = DEFAULT_PRODUCT_BATCH_SIZE,
    result_batch_size: int = DEFAULT_RESULT_BATCH_SIZE,
) -> None:
    """Create a new migration run, then plan and apply it."""
    source, destination = _connections(source_profile, destination_profile)
    run, metadata = _create_run(
        source_profile,
        destination_profile,
        workspace_mappings,
        product_batch_size,
        result_batch_size,
        plan_only=False,
    )
    _apply(run, metadata, source, destination, prefect_api_url, run_migration)


def plan_migration(
    source_profile: str,
    destination_profile: str,
    workspace_mappings: Optional[Dict[str, str]],
    prefect_api_url: Optional[str],
    product_batch_size: int = DEFAULT_PRODUCT_BATCH_SIZE,
    result_batch_size: int = DEFAULT_RESULT_BATCH_SIZE,
) -> None:
    """Create a new migration run and save its plan without changing the destination."""
    source, destination = _connections(source_profile, destination_profile)
    run, metadata = _create_run(
        source_profile,
        destination_profile,
        workspace_mappings,
        product_batch_size,
        result_batch_size,
        plan_only=True,
    )
    _plan(run, metadata, source, destination, prefect_api_url)


def apply_migration(migration_id: str, prefect_api_url: Optional[str]) -> None:
    """Apply the saved plan of a run with its original profiles and mappings."""
    run, metadata = _open_run(migration_id)
    source, destination = _connections(metadata.source_profile, metadata.destination_profile)
    if metadata.plan_only:
        metadata = metadata.model_copy(update={"plan_only": False})
        run.write_metadata(metadata)
    _apply(run, metadata, source, destination, prefect_api_url, apply_saved_plan)


def resume_migration(migration_id: str, prefect_api_url: Optional[str]) -> None:
    """Finish a run with its original inputs, reusing cached work and any saved plan.

    A run started by ``plan`` and not yet applied stops after saving its plan.
    """
    run, metadata = _open_run(migration_id)
    source, destination = _connections(metadata.source_profile, metadata.destination_profile)
    if metadata.plan_only:
        _plan(run, metadata, source, destination, prefect_api_url)
    else:
        _apply(run, metadata, source, destination, prefect_api_url, run_migration)


def _plan(
    run: MigrationRun,
    metadata: RunMetadata,
    source: MigrationConnection,
    destination: MigrationConnection,
    prefect_api_url: Optional[str],
) -> None:
    log_path = run.directory / MIGRATION_LOG
    with _run_log(log_path):
        plan = _execute(run, metadata, source, destination, prefect_api_url, finish_plan)
        discovery = plan.discovery
        _logger.info(
            "Plan saved: products=%d results=%d files=%d",
            len(discovery.test_monitor.products),
            len(discovery.test_monitor.results),
            len(discovery.files.files),
        )
    click.echo(format_summary(discovery.test_monitor, discovery.files))
    click.echo(f"Log: {log_path}")
    click.echo(f"Apply the plan with: slcli migrate apply --migration-id {run.migration_id}")


def _connections(
    source_profile: str, destination_profile: str
) -> Tuple[MigrationConnection, MigrationConnection]:
    source = resolve_migration_connection(source_profile)
    destination = resolve_migration_connection(destination_profile)
    _echo_connections(source, destination)
    return source, destination


def _create_run(
    source_profile: str,
    destination_profile: str,
    workspace_mappings: Optional[Dict[str, str]],
    product_batch_size: int,
    result_batch_size: int,
    *,
    plan_only: bool,
) -> Tuple[MigrationRun, RunMetadata]:
    return create_migration_run(
        source_profile,
        destination_profile,
        workspace_mappings,
        product_batch_size=product_batch_size,
        result_batch_size=result_batch_size,
        plan_only=plan_only,
    )


def _open_run(migration_id: str) -> Tuple[MigrationRun, RunMetadata]:
    try:
        return open_migration_run(migration_id)
    except ValidationError as exc:
        raise click.ClickException(
            f"Migration '{migration_id}' was saved by an incompatible slcli version and cannot be "
            "resumed. Start a new migration with 'slcli migrate run' or 'slcli migrate plan'."
        ) from exc
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


def _all_workspaces_failed(discovery: TestMonitorDiscovery, files: FileDiscovery) -> bool:
    return any(
        bool(resource.workspaces) and len(resource.failures) == len(resource.workspaces)
        for resource in (discovery, files)
    )


def _echo_connections(source: MigrationConnection, destination: MigrationConnection) -> None:
    for role, connection in (("Source", source), ("Destination", destination)):
        click.echo(f"{role}: {connection.profile_name} ({connection.base_url})")
        if urlparse(connection.base_url).scheme.lower() != "https":
            click.echo(f"Warning: {role.lower()} connection does not use HTTPS.", err=True)
        if connection.ssl_verify is False:
            click.echo(
                f"Warning: {role.lower()} TLS certificate verification is disabled.", err=True
            )


def _mapping_error(exc: WorkspaceMappingError) -> click.ClickException:
    hint = (
        "Check that the requested source workspaces exist."
        if exc.missing_source
        else "Check destination workspace access and retry."
    )
    return click.ClickException(f"{exc}. {hint}")


@contextmanager
def _run_log(log_path: Path) -> Generator[None, None, None]:
    """Write migration logs to the run directory for the duration of the run."""
    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    previous_level = _logger.level
    _logger.addHandler(handler)
    _logger.setLevel(logging.INFO)
    try:
        yield
    finally:
        _logger.removeHandler(handler)
        _logger.setLevel(previous_level)
        handler.close()


def _execute(
    run: MigrationRun,
    metadata: RunMetadata,
    source: MigrationConnection,
    destination: MigrationConnection,
    prefect_api_url: Optional[str],
    work: Callable[[MigrationRun, RunMetadata, str], _T],
) -> _T:
    """Run ``work`` on a Prefect server, logging inputs and translating failures."""
    click.echo(f"Migration ID: {run.migration_id}")
    workspace_mappings = metadata.workspace_mappings
    workspaces = list(workspace_mappings) if workspace_mappings is not None else None
    server_mode = "managed" if prefect_api_url is None else "external"
    _logger.info(
        "Migration started: migration=%s cli=%s profile=%s endpoint=%s workspaces=%s "
        "destination_profile=%s destination_endpoint=%s prefect_server=%s "
        "product_batch_size=%d result_batch_size=%d",
        run.migration_id,
        __version__,
        source.profile_name,
        source.base_url,
        workspaces if workspaces is not None else "all",
        destination.profile_name,
        destination.base_url,
        server_mode,
        metadata.product_batch_size,
        metadata.result_batch_size,
    )
    log_path = run.directory / MIGRATION_LOG
    try:
        with prefect_server(run, prefect_api_url) as api_url:
            return work(run, metadata, api_url)
    except WorkspaceMappingError as exc:
        _log_failure(exc, log_path)
        raise _mapping_error(exc) from exc
    except requests.RequestException as exc:
        _log_failure(exc, log_path)
        handle_api_error(exc)
        raise
    except BaseException as exc:
        _log_failure(exc, log_path)
        raise


def _apply(
    run: MigrationRun,
    metadata: RunMetadata,
    source: MigrationConnection,
    destination: MigrationConnection,
    prefect_api_url: Optional[str],
    work: Callable[[MigrationRun, RunMetadata, str], MigrationOutcome],
) -> None:
    log_path = run.directory / MIGRATION_LOG
    with _run_log(log_path):
        outcome = _execute(run, metadata, source, destination, prefect_api_url, work)
        _logger.info(
            "Workspace mapping: %s",
            [
                f"{w.source_name}({w.source_id}) -> {w.destination_name}({w.destination_id})"
                for w in outcome.mapping.workspaces
            ],
        )
        test_monitor = outcome.discovery.test_monitor
        files = outcome.discovery.files
        migration = outcome.test_monitor
        failed = len(failed_items(migration.products)) + len(failed_items(migration.results))
        _logger.info(
            "Migration completed: products=%d results=%d files=%d failed_workspaces=%s "
            "failed_file_workspaces=%s failed_items=%d",
            len(test_monitor.products),
            len(test_monitor.results),
            len(files.files),
            [failure.workspace for failure in test_monitor.failures],
            [failure.workspace for failure in files.failures],
            failed,
        )
    click.echo(format_workspace_mapping(outcome.mapping))
    click.echo(format_summary(test_monitor, files))
    click.echo(format_migration_summary(migration))
    click.echo(f"Log: {log_path}")
    if _all_workspaces_failed(test_monitor, files):
        raise click.ClickException("Discovery failed for every workspace.")
    if failed:
        raise click.ClickException(f"{failed} items failed to migrate.")


def _log_failure(exc: BaseException, log_path: Path) -> None:
    _logger.error("Migration failed: %s: %s", type(exc).__name__, exc)
    click.echo(f"Log: {log_path}", err=True)
