"""Compose a migration run for the ``migrate`` command."""

import logging
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple, TypeVar
from urllib.parse import urlparse

import click
import questionary
import requests
from pydantic import ValidationError

from slcli._version import __version__
from slcli.cli_utils import is_interactive_environment
from slcli.migration.authorization import check_migration_permissions
from slcli.migration.connection import (
    MigrationConnection,
    migration_base_url,
    resolve_migration_connection,
)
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
    MigrationDiscovery,
    MigrationRun,
    RunInputs,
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
from slcli.migration.trust import (
    ServerChangedError,
    certificate_change,
    certificate_sha256,
    collect_evidence,
    verify_url,
)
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
    run = _create_run(
        source,
        destination,
        workspace_mappings,
        product_batch_size,
        result_batch_size,
    )
    _apply(run, source, destination, prefect_api_url, run_migration)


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
    run = _create_run(
        source,
        destination,
        workspace_mappings,
        product_batch_size,
        result_batch_size,
    )
    _plan(run, source, destination, prefect_api_url)


def apply_migration(migration_id: str, prefect_api_url: Optional[str]) -> None:
    """Apply the saved plan of a run with its original profiles and mappings."""
    run = _open_run(migration_id)
    _verify_servers(run)
    inputs = run.inputs
    source, destination = _connections(inputs.source_profile, inputs.destination_profile)
    _apply(run, source, destination, prefect_api_url, apply_saved_plan)


def continue_migration(migration_id: str, prefect_api_url: Optional[str]) -> None:
    """Finish planning and applying a run with its original inputs and cached work."""
    run = _open_run(migration_id)
    _verify_servers(run)
    inputs = run.inputs
    source, destination = _connections(inputs.source_profile, inputs.destination_profile)
    _apply(run, source, destination, prefect_api_url, run_migration)


def continue_plan(migration_id: str, prefect_api_url: Optional[str]) -> None:
    """Finish planning a run with its original inputs, without applying it."""
    run = _open_run(migration_id)
    _verify_servers(run)
    inputs = run.inputs
    source, destination = _connections(inputs.source_profile, inputs.destination_profile)
    _plan(run, source, destination, prefect_api_url)


def _plan(
    run: MigrationRun,
    source: MigrationConnection,
    destination: MigrationConnection,
    prefect_api_url: Optional[str],
) -> None:
    log_path = run.directory / MIGRATION_LOG
    reused = run.plan_path.is_file()
    with _run_log(log_path):
        plan = _execute(run, source, destination, prefect_api_url, finish_plan)
        discovery = plan.discovery
        status = "Plan reused" if reused else "Plan saved"
        _logger.info(
            "%s: products=%d results=%d files=%d",
            status,
            len(discovery.test_monitor.products),
            len(discovery.test_monitor.results),
            len(discovery.files.files),
        )
    click.echo(f"{status}.")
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
    source: MigrationConnection,
    destination: MigrationConnection,
    workspace_mappings: Optional[Dict[str, str]],
    product_batch_size: int,
    result_batch_size: int,
) -> MigrationRun:
    return create_migration_run(
        source.profile_name,
        destination.profile_name,
        workspace_mappings,
        product_batch_size=product_batch_size,
        result_batch_size=result_batch_size,
        source_server=collect_evidence(source.base_url),
        destination_server=collect_evidence(destination.base_url),
    )


def _verify_servers(run: MigrationRun) -> None:
    """Reject a run whose profiles now point at different servers.

    Saved migrations do not include credentials, so they must re-resolve profiles by name.
    Verify that the current profiles point to the same server.
    """
    inputs = run.inputs
    with _run_log(run.directory / MIGRATION_LOG):
        for role, saved, profile in (
            ("source", inputs.source_server, inputs.source_profile),
            ("destination", inputs.destination_server, inputs.destination_profile),
        ):
            url = migration_base_url(profile)
            try:
                verify_url(role, saved, url)
            except ServerChangedError as exc:
                _logger.error("Resume rejected: %s", exc)
                raise click.ClickException(str(exc)) from exc
            change = certificate_change(saved, certificate_sha256(url))
            if change is not None:
                _logger.info("Server certificate changed: role=%s %s", role, change)


def _open_run(migration_id: str) -> MigrationRun:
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
        click.echo(f"{role}: {connection.profile_name} ({_safe_system(connection.base_url)})")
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
    source: MigrationConnection,
    destination: MigrationConnection,
    prefect_api_url: Optional[str],
    work: Callable[[MigrationRun, str], _T],
) -> _T:
    """Run ``work`` on a Prefect server, logging inputs and translating failures."""
    inputs = run.inputs
    click.echo(f"Migration ID: {run.migration_id}")
    workspace_mappings = inputs.workspace_mappings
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
        inputs.product_batch_size,
        inputs.result_batch_size,
    )
    log_path = run.directory / MIGRATION_LOG
    try:
        with prefect_server(run, prefect_api_url) as api_url:
            return work(run, api_url)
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
    source: MigrationConnection,
    destination: MigrationConnection,
    prefect_api_url: Optional[str],
    work: Callable[
        [MigrationRun, str, Optional[Callable[[MigrationDiscovery], None]]], MigrationOutcome
    ],
) -> None:
    log_path = run.directory / MIGRATION_LOG
    with _run_log(log_path):
        outcome = _execute(
            run,
            source,
            destination,
            prefect_api_url,
            lambda run, api_url: work(
                run,
                api_url,
                lambda discovery: _preflight_permissions(
                    source, destination, run.inputs, discovery
                ),
            ),
        )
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


def _preflight_permissions(
    source: MigrationConnection,
    destination: MigrationConnection,
    metadata: RunInputs,
    discovery: MigrationDiscovery,
) -> None:
    """Display missing permission warnings and require confirmation before writes."""
    report = check_migration_permissions(
        source, destination, discovery, metadata.workspace_mappings
    )
    workspace_count = len(discovery.workspaces.selected)
    click.echo(
        f"Authorization preflight checked {workspace_count} source and "
        f"{workspace_count} destination workspace(s)."
    )
    if report.missing:
        click.echo("Migration authorization preflight found missing permissions:", err=True)
        for requirement in report.missing:
            click.echo(
                f"  profile={requirement.profile} system={_safe_system(requirement.system)} "
                f"workspace={requirement.workspace} operation={requirement.operation} "
                f"permission={requirement.action}",
                err=True,
            )
    else:
        click.echo("No missing permissions were found among verifiable checks.")

    for finding in report.unverified:
        requirement = finding.requirement
        click.echo(
            f"Warning: could not verify permissions for profile={requirement.profile} "
            f"system={_safe_system(requirement.system)} "
            f"operation={requirement.operation}: {finding.reason}",
            err=True,
        )

    if not report.source_can_list_all_workspaces:
        click.echo(
            "Warning: the source profile's access to all workspaces could not be confirmed; "
            "there may be workspaces that are not migrated.",
            err=True,
        )
    else:
        click.echo("Source workspace listing is available; selected workspaces were checked.")

    if not report.missing:
        return
    if not is_interactive_environment():
        raise click.ClickException(
            "Missing permissions were found. Run interactively to review them and confirm "
            "whether to continue."
        )
    if not questionary.confirm(
        "Continue with the migration despite these missing permissions?", default=False
    ).ask():
        raise click.ClickException("Migration cancelled after authorization preflight.")


def _safe_system(system: str) -> str:
    """Return a system URL without any embedded user information."""
    parsed = urlparse(system)
    return parsed._replace(netloc=parsed.netloc.rsplit("@", 1)[-1]).geturl()
