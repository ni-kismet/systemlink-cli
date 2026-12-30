"""Tests for the migrate command surface and run composition."""

import json
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple
from unittest.mock import MagicMock

import click
import pytest
import questionary
import requests
from click.testing import CliRunner, Result

from slcli import migrate_click
from slcli.migrate_click import register_migrate_command
from slcli.migration import command, orchestration, trust
from slcli.migration.assets.models import (
    AssetBatchFailure,
    AssetBatchReconciliation,
    AssetDiscovery,
    AssetMigration,
    MigratedAsset,
)
from slcli.migration.auth import report as authorization_report
from slcli.migration.auth.requirements import (
    MigrationPermissionReport,
    PermissionRequirement,
    check_permissions_needed_for_discovery,
    check_permissions_needed_for_resource_migration,
)
from slcli.migration.connection import MigrationConnection
from slcli.migration.diff import DiffState, MigrationDiff, ResourceDiff, UnreadableSource
from slcli.migration.feeds.models import FeedDiscovery
from slcli.migration.files.models import DiscoveredFile, FileDiscovery, FileFailure, FileTransfer
from slcli.migration.flows import discover as discovery_flow
from slcli.migration.flows import migrate as migration_flow
from slcli.migration.flows.discover import MigrationDiscovery
from slcli.migration.flows.migrate import MigrationOutcome
from slcli.migration.prefect_server import ManagedPrefectServer
from slcli.migration.state import (
    STATE_DIR_ENV,
    MigrationPlan,
    MigrationRun,
    RunInputs,
    create_migration_run,
)
from slcli.migration.testmonitor.models import (
    DiscoveredProduct,
    DiscoveredResult,
    BatchResult,
    FailedItem,
    MigratedItem,
    ProductConflict,
    TestMonitorDiscovery,
    WorkspaceFailure,
)
from slcli.migration.testmonitor.models import TestMonitorMigration
from slcli.migration.trust import ServerEvidence
from slcli.migration.users.client import User
from slcli.migration.users.models import UserMigrationSelections, UserToMigrate
from slcli.migration.workspace_client import Workspace
from slcli.migration.workspace_task import synchronize_workspaces_task
from slcli.migration.workspaces import discover_workspaces, synchronize_workspaces
from slcli.utils import ExitCodes
from tests.migration_servers import SERVERS
from tests.unit.migration.flow_test_helpers import submitted_task

TEST_MONITOR_DISCOVERY = TestMonitorDiscovery(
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
FILES_DISCOVERY = FileDiscovery(
    files=(DiscoveredFile(id="f", workspace="Lab", name="a.txt", size_bytes=3),),
    workspaces=("Broken", "Lab"),
)


def _migrate(*args: str) -> Result:
    @click.group()
    def cli() -> None:
        pass

    register_migrate_command(cli)
    return CliRunner().invoke(cli, ["migrate", *args])


def _named(names: Iterable[str]) -> List[Workspace]:
    return [Workspace(id=f"{name}-id", name=name) for name in names]


def _stub_asset_and_feed_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        discovery_flow, "discover_assets_task", submitted_task(lambda *_args: AssetDiscovery())
    )
    monkeypatch.setattr(
        discovery_flow, "plan_assets_task", submitted_task(lambda *_args: AssetDiscovery())
    )
    monkeypatch.setattr(
        discovery_flow, "discover_feeds_task", submitted_task(lambda *_args: FeedDiscovery())
    )
    monkeypatch.setattr(
        discovery_flow, "plan_feeds_task", submitted_task(lambda *_args: FeedDiscovery())
    )
    monkeypatch.setattr(discovery_flow, "reconcile_feeds_task", lambda *_args: FeedDiscovery())


@dataclass
class FakeDiscovery:
    """Records discovery requests in place of a Prefect server and flow."""

    test_monitor_outcome: Optional[TestMonitorDiscovery] = TEST_MONITOR_DISCOVERY
    files_outcome: FileDiscovery = FILES_DISCOVERY
    calls: List[Dict[str, object]] = field(default_factory=list)
    state_root: Path = Path()
    source_workspaces: Tuple[str, ...] = ("Lab", "Default")
    destination_workspaces: Tuple[str, ...] = ("Lab", "Default", "Dest")
    created_destination_workspaces: List[str] = field(default_factory=list)
    migration: TestMonitorMigration = TestMonitorMigration()
    file_transfer: FileTransfer = FileTransfer()
    assets: AssetMigration = AssetMigration()
    inputs: List[RunInputs] = field(default_factory=list)
    destination_error: Optional[Exception] = None
    certificates: Dict[str, str] = field(default_factory=dict)
    """TLS leaf certificate fingerprints by URL; servers not listed have none."""

    def runs(self) -> List[MigrationRun]:
        """Return the runs created under the state root."""
        return [MigrationRun(path.name, path) for path in self.state_root.iterdir()]


@pytest.fixture
def fake_discovery(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeDiscovery:
    """Arrange profiles and state on disk and replace Prefect execution with a recorder."""
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "profiles": {
                    "source": {"server": "https://source", "api-key": "key"},
                    "destination": {"server": "https://destination", "api-key": "key"},
                    "insecure": {"server": "http://source", "api-key": "k", "ssl-verify": False},
                }
            }
        ),
        encoding="utf-8",
    )
    fake = FakeDiscovery(state_root=tmp_path / "state")
    monkeypatch.setenv("SLCLI_CONFIG", str(config_path))
    monkeypatch.setenv(STATE_DIR_ENV, str(fake.state_root))

    @contextmanager
    def prefect_server(
        run: MigrationRun, api_url: Optional[str], managed_server: Optional[ManagedPrefectServer]
    ) -> Generator[str, None, None]:
        yield api_url or "http://managed/api"

    def run_migration(run: MigrationRun, api_url: str) -> MigrationOutcome:
        inputs = run.inputs
        mappings = inputs.workspace_mappings
        workspaces = list(mappings) if mappings is not None else None
        discovered = discover_workspaces(_named(fake.source_workspaces), workspaces)
        if fake.test_monitor_outcome is None:
            raise RuntimeError("discovery failed")
        if fake.destination_error is not None:
            raise fake.destination_error
        migration_discovery = MigrationDiscovery(
            workspaces=discovered,
            files=fake.files_outcome,
            test_monitor=fake.test_monitor_outcome,
            feeds=FeedDiscovery(),
            assets=AssetDiscovery(),
        )
        fake.calls.append(
            {
                "run": run,
                "profile": inputs.source_profile,
                "workspaces": workspaces,
                "api_url": api_url,
            }
        )
        fake.inputs.append(inputs)

        def create_destination_workspace(name: str) -> Workspace:
            fake.created_destination_workspaces.append(name)
            return Workspace(id=f"{name}-created-id", name=name)

        mapping = synchronize_workspaces(
            discovered,
            _named(fake.destination_workspaces),
            create_destination_workspace,
            mappings,
        )
        return MigrationOutcome(
            mapping=mapping,
            discovery=migration_discovery,
            test_monitor=fake.migration,
            files=fake.file_transfer,
            assets=fake.assets,
        )

    monkeypatch.setattr(
        discovery_flow,
        "check_permissions_needed_for_discovery",
        lambda *args: MigrationPermissionReport(),
    )
    monkeypatch.setattr(
        orchestration,
        "check_permissions_needed_for_resource_migration",
        lambda *args: MigrationPermissionReport(),
    )
    monkeypatch.setattr(command, "prefect_server", prefect_server)
    monkeypatch.setattr(command, "run_migration", run_migration)
    monkeypatch.setattr(trust, "certificate_sha256", lambda url: fake.certificates.get(url))
    monkeypatch.setattr(command, "certificate_sha256", lambda url: fake.certificates.get(url))
    return fake


def test_missing_permissions_stop_before_migration(
    fake_discovery: FakeDiscovery, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing plan permission prevents writes without offering to continue."""
    missing = PermissionRequirement(
        profile="destination",
        system="https://destination",
        workspace="Lab",
        workspace_id="Lab-id",
        action="file:Create",
    )
    monkeypatch.setattr(
        discovery_flow,
        "check_permissions_needed_for_discovery",
        lambda *args: MigrationPermissionReport(),
    )
    monkeypatch.setattr(
        orchestration,
        "check_permissions_needed_for_resource_migration",
        lambda *args: MigrationPermissionReport(missing=(missing,)),
    )
    monkeypatch.setattr(command, "is_interactive_environment", lambda: True, raising=False)
    confirm = MagicMock(return_value=MagicMock(ask=MagicMock(return_value=True)))
    monkeypatch.setattr(questionary, "confirm", confirm)
    discovery = MigrationDiscovery(
        workspaces=discover_workspaces(_named(["Lab"]), None),
        files=FileDiscovery(),
        test_monitor=TestMonitorDiscovery(),
        feeds=FeedDiscovery(),
        assets=AssetDiscovery(),
    )
    monkeypatch.setattr(command, "run_migration", orchestration.run_migration)
    monkeypatch.setattr(orchestration, "run_discovery", lambda *args: discovery)
    migrate_flow = MagicMock()
    monkeypatch.setattr(orchestration, "migrate_flow", migrate_flow)

    result = _migrate("run", "--source-profile", "source", "--destination-profile", "destination")

    assert result.exit_code == 1
    assert "file:Create" in result.output
    assert "Migration stopped because required permissions are missing" in result.output
    confirm.assert_not_called()
    migrate_flow.assert_not_called()
    assert fake_discovery.calls == []


@pytest.mark.parametrize("subcommand", ["run", "plan"])
def test_missing_source_read_permission_stops_before_resource_discovery(
    fake_discovery: FakeDiscovery, monkeypatch: pytest.MonkeyPatch, subcommand: str
) -> None:
    """Workspace discovery precedes the permission check; resource discovery does not."""
    missing = PermissionRequirement(
        profile="source",
        system="https://source",
        workspace="Lab",
        workspace_id="Lab-id",
        action="file:Read",
    )
    check = MagicMock(return_value=MigrationPermissionReport(missing=(missing,)))
    monkeypatch.setattr(discovery_flow, "check_permissions_needed_for_discovery", check)
    monkeypatch.setattr(command, "is_interactive_environment", lambda: True, raising=False)
    confirm = MagicMock(return_value=MagicMock(ask=MagicMock(return_value=True)))
    monkeypatch.setattr(questionary, "confirm", confirm)
    monkeypatch.setattr(command, "run_migration", orchestration.run_migration)
    monkeypatch.setattr(command, "finish_plan", orchestration.finish_plan)
    discovered = discover_workspaces(_named(["Lab"]), ["Lab"])
    workspace_discovery = MagicMock(return_value=discovered)
    files_discovery = MagicMock()
    test_monitor_discovery = MagicMock()
    monkeypatch.setattr(discovery_flow, "discover_workspaces_task", workspace_discovery)
    monkeypatch.setattr(discovery_flow, "discover_files_task", files_discovery)
    monkeypatch.setattr(discovery_flow, "discover_test_monitor_task", test_monitor_discovery)
    discover = MagicMock(
        side_effect=lambda run, source, destination, workspaces, api_url: (
            discovery_flow.discover_flow.fn(run.migration_id, source, destination, workspaces)
        )
    )
    monkeypatch.setattr(orchestration, "run_discovery", discover)

    result = _migrate(
        subcommand,
        "--source-profile",
        "source",
        "--destination-profile",
        "destination",
        "--workspace-mappings",
        "Lab:Dest",
    )

    assert result.exit_code == 1
    assert "file:Read" in result.output
    assert "Migration stopped because required permissions are missing" in result.output
    confirm.assert_not_called()
    discover.assert_called_once()
    workspace_discovery.assert_called_once()
    files_discovery.assert_not_called()
    test_monitor_discovery.assert_not_called()
    assert check.call_args.args[0].profile_name == "source"
    assert check.call_args.args[1] == discovered
    assert check.call_args.args[2] == ["Lab"]
    assert fake_discovery.calls == []


def test_discovery_checks_permissions_after_workspaces_before_resources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: List[str] = []
    workspaces = discover_workspaces(_named(["Lab"]), ["Lab"])

    def discover_workspaces_first(*args: object) -> object:
        events.append("workspaces")
        return workspaces

    def check_permissions(*args: object) -> MigrationPermissionReport:
        assert args[1] == workspaces
        assert args[2] == ["Lab"]
        events.append("permissions")
        return MigrationPermissionReport()

    def discover_files(*args: object) -> FileDiscovery:
        events.append("files")
        return FileDiscovery()

    def discover_test_monitor(*args: object) -> TestMonitorDiscovery:
        events.append("test monitor")
        return TestMonitorDiscovery()

    def reconcile_feeds(*args: object) -> FeedDiscovery:
        events.append("reconcile feeds")
        return FeedDiscovery()

    monkeypatch.setattr(discovery_flow, "discover_workspaces_task", discover_workspaces_first)
    monkeypatch.setattr(
        discovery_flow,
        "find_destination_workspaces_task",
        submitted_task(lambda *_args: {}),
    )
    monkeypatch.setattr(discovery_flow, "check_permissions_needed_for_discovery", check_permissions)
    monkeypatch.setattr(
        discovery_flow,
        "resolve_migration_connection",
        lambda profile: MigrationConnection(profile, f"https://{profile}", {}),
    )
    monkeypatch.setattr(discovery_flow, "discover_files_task", submitted_task(discover_files))
    monkeypatch.setattr(
        discovery_flow,
        "discover_test_monitor_task",
        submitted_task(discover_test_monitor),
    )
    monkeypatch.setattr(
        discovery_flow, "plan_files_task", submitted_task(lambda *_args: FileDiscovery())
    )
    monkeypatch.setattr(
        discovery_flow,
        "plan_test_monitor_task",
        submitted_task(lambda *_args: TestMonitorDiscovery()),
    )
    _stub_asset_and_feed_discovery(monkeypatch)
    monkeypatch.setattr(discovery_flow, "reconcile_feeds_task", reconcile_feeds)

    discovery_flow.discover_flow.fn("migration", "source", "destination", {"Lab": "Lab"})

    assert events[:2] == ["workspaces", "permissions"]
    assert set(events[2:-1]) == {"files", "test monitor"}
    assert events[-1] == "reconcile feeds"


@pytest.mark.parametrize("stage", ["discovery", "plan", "user"])
@pytest.mark.parametrize("failure", ["missing", "exception"])
def test_preflight_continues_when_interactive_user_accepts(
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    failure: str,
) -> None:
    report = MigrationPermissionReport(
        missing=(PermissionRequirement("source", "https://source", "Lab", "Lab-id", "file:Query"),)
    )
    check = MagicMock(
        side_effect=RuntimeError("check failed") if failure == "exception" else None,
        return_value=report,
    )
    monkeypatch.setattr(authorization_report, "is_interactive_environment", lambda: True)
    confirm = MagicMock(return_value=True)
    monkeypatch.setattr(click, "confirm", confirm)

    def connection(profile: str) -> MigrationConnection:
        return MigrationConnection(profile, f"https://{profile}", {})

    if stage == "discovery":
        workspaces = discover_workspaces(_named(["Lab"]), None)
        monkeypatch.setattr(discovery_flow, "resolve_migration_connection", connection)
        monkeypatch.setattr(discovery_flow, "check_permissions_needed_for_discovery", check)
        monkeypatch.setattr(discovery_flow, "discover_workspaces_task", lambda *_args: workspaces)
        files = submitted_task(lambda *_args: FileDiscovery())
        test_monitor = submitted_task(lambda *_args: TestMonitorDiscovery())
        monkeypatch.setattr(
            discovery_flow,
            "find_destination_workspaces_task",
            submitted_task(lambda *_args: {}),
        )
        monkeypatch.setattr(discovery_flow, "discover_files_task", files)
        monkeypatch.setattr(
            discovery_flow, "plan_files_task", submitted_task(lambda *_args: FileDiscovery())
        )
        monkeypatch.setattr(discovery_flow, "discover_test_monitor_task", test_monitor)
        monkeypatch.setattr(
            discovery_flow,
            "plan_test_monitor_task",
            submitted_task(lambda *_args: TestMonitorDiscovery()),
        )
        _stub_asset_and_feed_discovery(monkeypatch)
        discovery_flow.discover_flow.fn("migration", "source", "destination", None)
        files.submit.assert_called_once()
        test_monitor.submit.assert_called_once()
    elif stage == "plan":
        monkeypatch.setattr(orchestration, "resolve_migration_connection", connection)
        monkeypatch.setattr(orchestration, "check_permissions_needed_for_resource_migration", check)
        discovery = MigrationDiscovery(
            workspaces=discover_workspaces(_named(["Lab"]), None),
            files=FileDiscovery(),
            test_monitor=TestMonitorDiscovery(),
            feeds=FeedDiscovery(),
            assets=AssetDiscovery(),
        )
        orchestration._verify_migration_permissions("source", "destination", discovery, None)
    else:
        monkeypatch.setattr(migration_flow, "resolve_migration_connection", connection)
        monkeypatch.setattr(migration_flow, "check_permissions_needed_for_user_migration", check)
        selections = UserMigrationSelections(
            users=[UserToMigrate(user=User(id="user", email="user@example.com"), workspaces=())]
        )
        migration_flow._verify_user_migration_permissions("destination", selections)

    check.assert_called_once()
    confirm.assert_called_once_with("Continue migration anyway?", default=False)


@pytest.mark.parametrize("subcommand", ["plan", "apply"])
def test_authorization_lookup_failure_stops_migration(
    fake_discovery: FakeDiscovery, monkeypatch: pytest.MonkeyPatch, subcommand: str
) -> None:
    """Authorization failures stop discovery or writes and identify the affected profile."""
    run = create_migration_run("source", "destination", None, fake_discovery.state_root, **SERVERS)
    failing_profile = "source" if subcommand == "plan" else "destination"
    if subcommand == "apply":
        run.write_plan(
            MigrationPlan(
                migration_id=run.migration_id,
                discovery=MigrationDiscovery(
                    workspaces=discover_workspaces(_named(["Lab"]), None),
                    files=FileDiscovery(),
                    test_monitor=TestMonitorDiscovery(),
                    feeds=FeedDiscovery(),
                    assets=AssetDiscovery(),
                ),
            )
        )
    monkeypatch.setattr(command, "finish_plan", orchestration.finish_plan)
    monkeypatch.setattr(command, "apply_saved_plan", orchestration.apply_saved_plan)
    monkeypatch.setattr(
        discovery_flow,
        "check_permissions_needed_for_discovery",
        check_permissions_needed_for_discovery,
    )
    monkeypatch.setattr(
        orchestration,
        "check_permissions_needed_for_resource_migration",
        check_permissions_needed_for_resource_migration,
    )
    monkeypatch.setattr(
        discovery_flow,
        "discover_workspaces_task",
        MagicMock(return_value=discover_workspaces(_named(["Lab"]), None)),
    )
    files_discovery = MagicMock()
    test_monitor_discovery = MagicMock()
    monkeypatch.setattr(discovery_flow, "discover_files_task", files_discovery)
    monkeypatch.setattr(discovery_flow, "discover_test_monitor_task", test_monitor_discovery)
    discover = MagicMock(
        side_effect=lambda run, source, destination, workspaces, api_url: (
            discovery_flow.discover_flow.fn(run.migration_id, source, destination, workspaces)
        )
    )
    migrate_flow = MagicMock()
    monkeypatch.setattr(orchestration, "run_discovery", discover)
    monkeypatch.setattr(orchestration, "migrate_flow", migrate_flow)

    def get(url: str, **kwargs: object) -> requests.Response:
        if url.endswith("/niuser/v1/workspaces"):
            response = requests.Response()
            response.status_code = 200
            response._content = b'{"workspaces":[{"id":"destination-id","name":"Lab"}]}'
            response.url = url
            return response
        assert url.endswith("/niauth/v1/auth")
        response = requests.Response()
        response.status_code = 403 if url.startswith(f"https://{failing_profile}/") else 200
        response._content = b'{"policies":[]}'
        response.url = url
        return response

    session = MagicMock()
    session.get.side_effect = get
    monkeypatch.setattr(MigrationConnection, "create_session", lambda self, query_paths=(): session)

    result = _migrate(subcommand, "--migration-id", run.migration_id)

    assert result.exit_code == 1
    assert f"profile '{failing_profile}'" in result.output
    assert "HTTP 403" in result.output
    if subcommand == "plan":
        discover.assert_called_once()
    else:
        discover.assert_not_called()
    files_discovery.assert_not_called()
    test_monitor_discovery.assert_not_called()
    migrate_flow.assert_not_called()


def test_unknown_mapped_workspace_fails_discovery(fake_discovery: FakeDiscovery) -> None:
    """Mapping a workspace the source lacks fails the run during discovery."""
    result = _migrate(
        "run",
        "--source-profile",
        "source",
        "--destination-profile",
        "destination",
        "--workspace-mappings",
        "Lab,Missing",
    )

    assert result.exit_code == 1
    assert "unknown source workspace: Missing" in result.output
    [run] = fake_discovery.runs()
    assert "WorkspaceMappingError" in (run.directory / "migration.log").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Lab", {"Lab": "Lab"}),
        (" Lab : Dest , Default ", {"Lab": "Dest", "Default": "Default"}),
        ("Lab\\:A:Dest", {"Lab:A": "Dest"}),
        ("Lab\\:A:Dest\\,B", {"Lab:A": "Dest,B"}),
        ("a\\, b:c\\:d", {"a, b": "c:d"}),
        ('Say "hi":/x/y', {'Say "hi"': "/x/y"}),
    ],
)
def test_workspace_mappings_support_escaping(value: str, expected: Dict[str, str]) -> None:
    """Escaped delimiters are part of names; quotes and slashes are literal."""
    assert migrate_click._parse_workspace_mappings(None, None, value) == expected  # type: ignore[arg-type]


def test_mapping_name_with_colon_reaches_discovery(fake_discovery: FakeDiscovery) -> None:
    """An escaped source name containing ':' resolves against discovered workspaces."""
    fake_discovery.source_workspaces = ("Lab:A", "Default")
    fake_discovery.destination_workspaces = ("Dest",)

    result = _migrate(
        "run",
        "--source-profile",
        "source",
        "--destination-profile",
        "destination",
        "--workspace-mappings",
        "Lab\\:A:Dest",
    )

    assert result.exit_code == 0, result.output
    assert fake_discovery.calls[0]["workspaces"] == ["Lab:A"]


def test_missing_mapped_destination_workspace_is_created(
    fake_discovery: FakeDiscovery,
) -> None:
    """A mapping to an absent destination workspace is created during synchronization."""
    result = _migrate(
        "run",
        "--source-profile",
        "source",
        "--destination-profile",
        "destination",
        "--workspace-mappings",
        "Lab:Absent",
    )

    assert result.exit_code == 0, result.output
    assert fake_discovery.created_destination_workspaces == ["Absent"]


def test_failed_workspace_query_uses_api_exit_code(fake_discovery: FakeDiscovery) -> None:
    """A workspace query error raised by the run uses the API exit code."""
    fake_discovery.destination_error = requests.ConnectionError("unreachable")

    result = _migrate("run", "--source-profile", "source", "--destination-profile", "destination")

    assert result.exit_code == ExitCodes.NETWORK_ERROR
    assert "unreachable" in result.output


def test_omitted_mappings_create_missing_same_named_destinations(
    fake_discovery: FakeDiscovery,
) -> None:
    """Without explicit mappings, missing destinations are created by source name."""
    fake_discovery.destination_workspaces = ("Lab",)

    result = _migrate("run", "--source-profile", "source", "--destination-profile", "destination")

    assert result.exit_code == 0, result.output
    assert fake_discovery.created_destination_workspaces == ["Default"]


def test_workspace_mappings_are_persisted_for_the_run(fake_discovery: FakeDiscovery) -> None:
    """The requested workspace mapping is persisted as a migration input."""
    result = _migrate(
        "run",
        "--source-profile",
        "source",
        "--destination-profile",
        "destination",
        "--workspace-mappings",
        "Lab:Dest",
    )

    assert result.exit_code == 0, result.output
    [run] = fake_discovery.runs()
    assert run.inputs.destination_profile == "destination"
    assert run.inputs.workspace_mappings == {"Lab": "Dest"}


def test_run_log_records_inputs_without_secrets(fake_discovery: FakeDiscovery) -> None:
    """The run log identifies migration inputs without exposing credentials."""
    result = _migrate(
        "run",
        "--source-profile",
        "source",
        "--destination-profile",
        "destination",
        "--workspace-mappings",
        "Lab",
    )

    assert result.exit_code == 0, result.output
    [run] = fake_discovery.runs()
    log = (run.directory / "migration.log").read_text(encoding="utf-8")
    assert f"migration={run.migration_id}" in log
    assert "profile=source endpoint=https://source workspaces=['Lab']" in log
    assert "key" not in log.replace("api-key", "")


def test_success_reports_log_path(fake_discovery: FakeDiscovery) -> None:
    """A successful run prints where its log was written."""
    result = _migrate("run", "--source-profile", "source", "--destination-profile", "destination")

    assert result.exit_code == 0, result.output
    [run] = fake_discovery.runs()
    log = (run.directory / "migration.log").read_text(encoding="utf-8")
    assert f"Log: {run.directory / 'migration.log'}" in result.output
    assert "files=1" in log
    assert "failed_file_workspaces=[]" in log


@pytest.mark.parametrize("external", [False, True])
def test_service_startup_stage_only_for_managed_server(
    fake_discovery: FakeDiscovery, external: bool
) -> None:
    """Redirected output reports startup only when slcli starts the service."""
    options = ["--prefect-api-url", "http://prefect/api"] if external else []
    result = _migrate(
        "run", "--source-profile", "source", "--destination-profile", "destination", *options
    )

    assert result.exit_code == 0, result.output
    assert ("Starting migration service..." in result.stdout) != external
    assert "Starting migration service..." not in result.stderr
    assert "\r" not in result.stdout


def test_every_workspace_failing_is_an_error(fake_discovery: FakeDiscovery) -> None:
    """Test Monitor discovery with no successful workspace exits non-zero after the summary."""
    fake_discovery.test_monitor_outcome = TEST_MONITOR_DISCOVERY.model_copy(
        update={"workspaces": ("Broken",)}
    )

    result = _migrate("run", "--source-profile", "source", "--destination-profile", "destination")

    assert result.exit_code == 1
    assert "Failed workspaces: 1" in result.output
    assert "Discovery failed for every workspace." in result.output


def test_every_file_workspace_failing_is_an_error(fake_discovery: FakeDiscovery) -> None:
    """File discovery failures fail the run even when Test Monitor discovery succeeds."""
    fake_discovery.test_monitor_outcome = TestMonitorDiscovery(workspaces=("Lab",))
    fake_discovery.files_outcome = FileDiscovery(
        workspaces=("Lab",),
        failures=(WorkspaceFailure(workspace="Lab", error_type="HTTPError"),),
    )

    result = _migrate(
        "run",
        "--source-profile",
        "source",
        "--destination-profile",
        "destination",
        "--workspace-mappings",
        "Lab",
    )

    assert result.exit_code == 1
    assert "Files: 0" in result.output
    assert "Failed workspaces: 1\n    Lab: HTTPError" in result.output
    assert "Discovery failed for every workspace." in result.output


def test_no_workspaces_is_not_a_failure(fake_discovery: FakeDiscovery) -> None:
    """A source with no workspaces discovers nothing without erroring."""
    fake_discovery.test_monitor_outcome = TestMonitorDiscovery()

    result = _migrate("run", "--source-profile", "source", "--destination-profile", "destination")

    assert result.exit_code == 0, result.output


def test_new_migration_discovers_selected_workspaces(fake_discovery: FakeDiscovery) -> None:
    """A new run shows the source and ID before invoking discovery."""
    result = _migrate(
        "run",
        "--source-profile",
        "source",
        "--destination-profile",
        "destination",
        "--workspace-mappings",
        "Lab:Dest,Default",
    )

    assert result.exit_code == 0, result.output
    [run] = fake_discovery.runs()
    assert result.output.index("Source: source (https://source)") < result.output.index(
        f"Migration ID: {run.migration_id}"
    )
    assert fake_discovery.calls == [
        {
            "run": run,
            "profile": "source",
            "workspaces": ["Lab", "Default"],
            "api_url": "http://managed/api",
        }
    ]
    inputs = run.inputs
    assert inputs.workspace_mappings == {"Lab": "Dest", "Default": "Default"}


def test_omitted_mappings_discover_all_workspaces(fake_discovery: FakeDiscovery) -> None:
    """Without mappings the flow receives no workspace restriction."""
    result = _migrate(
        "run",
        "--source-profile",
        "source",
        "--destination-profile",
        "destination",
        "--prefect-api-url",
        "http://external/api",
    )

    assert result.exit_code == 0, result.output
    assert fake_discovery.calls[0]["workspaces"] is None
    assert fake_discovery.calls[0]["api_url"] == "http://external/api"
    [run] = fake_discovery.runs()
    log = (run.directory / "migration.log").read_text(encoding="utf-8")
    assert "prefect_server=external" in log


def test_insecure_source_is_warned(fake_discovery: FakeDiscovery) -> None:
    """Plain HTTP and disabled certificate verification are called out."""
    result = _migrate("run", "--source-profile", "insecure", "--destination-profile", "destination")

    assert "does not use HTTPS" in result.output
    assert "verification is disabled" in result.output


def test_destination_profile_is_reused_by_migration_id(fake_discovery: FakeDiscovery) -> None:
    """A missing destination profile for an existing run fails before discovery."""
    run = create_migration_run("source", "gone", None, fake_discovery.state_root, **SERVERS)

    result = _migrate("run", "--migration-id", run.migration_id)

    assert result.exit_code == 1
    assert "Profile 'gone' not found" in result.output
    assert not fake_discovery.calls


def test_missing_profile_creates_no_run(fake_discovery: FakeDiscovery) -> None:
    """Profile errors happen before any migration state exists."""
    result = _migrate("run", "--source-profile", "missing", "--destination-profile", "destination")

    assert result.exit_code != 0
    assert "Profile 'missing' not found" in result.output
    assert not fake_discovery.state_root.exists()


def test_failed_discovery_is_logged(fake_discovery: FakeDiscovery) -> None:
    """A run-level failure is logged; Prefect holds the failed flow-run state."""
    fake_discovery.test_monitor_outcome = None

    result = _migrate("run", "--source-profile", "source", "--destination-profile", "destination")

    assert result.exit_code != 0
    [run] = fake_discovery.runs()
    log = (run.directory / "migration.log").read_text(encoding="utf-8")
    assert "Migration failed: RuntimeError: discovery failed" in log
    assert f"Log: {run.directory / 'migration.log'}" in result.output


def test_existing_migration_reuses_persisted_inputs(fake_discovery: FakeDiscovery) -> None:
    """A migration ID restores the original profile and workspace selection."""
    run = create_migration_run(
        "source", "destination", {"Lab": "Dest"}, fake_discovery.state_root, **SERVERS
    )

    result = _migrate("run", "--migration-id", run.migration_id)

    assert result.exit_code == 0, result.output
    assert fake_discovery.calls[0]["profile"] == "source"
    assert fake_discovery.calls[0]["workspaces"] == ["Lab"]


@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize("readonly", [False, True])
@pytest.mark.parametrize("destination_exists", [False, True])
def test_destination_readonly_applies_to_workspace_creation(
    fake_discovery: FakeDiscovery,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    resume: bool,
    readonly: bool,
    destination_exists: bool,
) -> None:
    """New and resumed runs use the selected destination's current read-only setting."""
    run = create_migration_run(
        "source", "destination", {"Lab": "New"}, fake_discovery.state_root, **SERVERS
    )
    config_path = tmp_path / "config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["current-profile"] = "source"
    config["profiles"]["source"]["readonly"] = not readonly
    config["profiles"]["destination"]["readonly"] = readonly
    config_path.write_text(json.dumps(config), encoding="utf-8")

    session = MagicMock()
    session.get.return_value.json.return_value = {
        "workspaces": ([{"id": "existing-id", "name": "New"}] if destination_exists else [])
    }
    session.post.return_value.json.return_value = {"id": "created-id"}
    monkeypatch.setattr(
        "slcli.migration.connection.MigrationConnection.create_session",
        MagicMock(return_value=session),
    )

    def run_migration(run: MigrationRun, api_url: str) -> MigrationOutcome:
        inputs = run.inputs
        discovered = discover_workspaces([Workspace(id="lab-id", name="Lab")], None)
        migration_discovery = MigrationDiscovery(
            workspaces=discovered,
            files=FileDiscovery(),
            test_monitor=TEST_MONITOR_DISCOVERY,
            feeds=FeedDiscovery(),
            assets=AssetDiscovery(),
        )
        mapping = synchronize_workspaces_task.fn(
            run.migration_id, inputs.destination_profile, discovered, inputs.workspace_mappings
        )
        return MigrationOutcome(
            discovery=migration_discovery,
            mapping=mapping,
            test_monitor=fake_discovery.migration,
            files=FileTransfer(),
        )

    monkeypatch.setattr(command, "run_migration", run_migration)
    if resume:
        result = _migrate("run", "--migration-id", run.migration_id)
    else:
        result = _migrate(
            "run",
            "--source-profile",
            "source",
            "--destination-profile",
            "destination",
            "--workspace-mappings",
            "Lab:New",
        )

    if readonly and not destination_exists:
        assert result.exit_code != 0
        assert "profile 'destination' is in readonly mode" in result.output
    else:
        assert result.exit_code == 0, result.output
    assert session.post.call_count == int(not readonly and not destination_exists)


def test_unknown_migration_id_is_reported(fake_discovery: FakeDiscovery) -> None:
    """Invalid IDs are a user error, not a traceback."""
    result = _migrate("run", "--migration-id", "not-a-uuid")

    assert result.exit_code == 1
    assert "Migration ID 'not-a-uuid' is invalid" in result.output


_NEW = ["--source-profile", "s", "--destination-profile", "d"]


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ([], "Usage:"),
        (["run"], "Missing option '--source-profile'"),
        (["plan", "--source-profile", "s"], "Missing option '--destination-profile'"),
        (["apply"], "Missing option '--migration-id'"),
        (["resume"], "No such command 'resume'"),
        (["apply", "--migration-id", "id", "--workspace-mappings", "Lab"], "No such option"),
        (["run", *_NEW, "--prefect-api-url", "not-a-url"], "HTTP or HTTPS URL"),
        (["run", *_NEW, "--workspace-mappings", ""], "SOURCE:DESTINATION"),
        (["run", *_NEW, "--workspace-mappings", ":Dest"], "SOURCE:DESTINATION"),
        (["run", *_NEW, "--workspace-mappings", "Lab:"], "SOURCE:DESTINATION"),
        (["plan", *_NEW, "--workspace-mappings", "Lab,Lab:X"], "mapped more than once"),
        (["run", *_NEW, "--workspace-mappings", "A:B:C"], "SOURCE:DESTINATION"),
        (["run", *_NEW, "--workspace-mappings", "Lab\\"], "end with an escape"),
    ],
)
def test_rejects_invalid_usage(args: List[str], message: str) -> None:
    """Invalid option combinations fail before any migration work."""
    result = _migrate(*args)

    assert result.exit_code == 2
    assert message in result.output


@pytest.mark.parametrize("subcommand", ["run", "plan"])
@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("--source-profile", "source"),
        ("--destination-profile", "destination"),
        ("--workspace-mappings", "Lab"),
        ("--product-batch-size", "500"),
        ("--result-batch-size", "100"),
    ],
)
def test_existing_migration_rejects_input_overrides(
    fake_discovery: FakeDiscovery, subcommand: str, option: str, value: str
) -> None:
    """Saved inputs cannot be silently ignored or replaced, even with default batch sizes."""
    run = create_migration_run("source", "destination", None, fake_discovery.state_root, **SERVERS)
    before = run.metadata_path.read_bytes()

    result = _migrate(subcommand, "--migration-id", run.migration_id, option, value)

    assert result.exit_code == 2, result.output
    assert f"{option} cannot be used with --migration-id" in result.output
    assert not fake_discovery.calls
    assert run.metadata_path.read_bytes() == before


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
                    source_id="r2",
                    stage="steps",
                    error_type="HTTPError",
                    destination_id="dr2",
                ),
            ),
        ),
    ),
)


def test_failed_items_exit_non_zero_after_summary(fake_discovery: FakeDiscovery) -> None:
    """Item failures fail the command; conflicts alone do not."""
    fake_discovery.migration = MIGRATION

    result = _migrate("run", "--source-profile", "source", "--destination-profile", "destination")

    assert result.exit_code == 1
    assert "Results failed: 1" in result.output
    assert "1 items failed to migrate." in result.output


def test_file_failures_exit_non_zero_after_summary(fake_discovery: FakeDiscovery) -> None:
    """Completed partial file batches still fail the command after reporting outcomes."""
    fake_discovery.file_transfer = FileTransfer(
        transferred=1,
        failures=(FileFailure(id="f", workspace="Lab", error_type="HTTPError"),),
    )

    result = _migrate("run", "--source-profile", "source", "--destination-profile", "destination")

    assert result.exit_code == 1, result.output
    assert "1 items failed to migrate." in result.output


def test_conflicts_alone_succeed(fake_discovery: FakeDiscovery) -> None:
    """A part-number conflict is reported without failing the run."""
    fake_discovery.migration = MIGRATION.model_copy(update={"results": ()})

    result = _migrate("run", "--source-profile", "source", "--destination-profile", "destination")

    assert result.exit_code == 0, result.output
    assert "Product conflicts: 1" in result.output


def test_incomplete_assets_are_reported_without_failing(fake_discovery: FakeDiscovery) -> None:
    """Assets left incomplete by an earlier attempt are reported and do not fail the run."""
    fake_discovery.assets = AssetMigration(
        batches=(
            AssetBatchReconciliation(
                batch=0,
                to_migrate=("a1", "a2"),
                incomplete=(MigratedAsset(source_id="a2", destination_id="d2"),),
            ),
        )
    )

    result = _migrate("run", "--source-profile", "source", "--destination-profile", "destination")

    assert result.exit_code == 0, result.output
    assert "  To migrate: 2" in result.output
    assert "    a2: destination d2" in result.output


def test_failed_asset_batches_exit_non_zero_after_summary(fake_discovery: FakeDiscovery) -> None:
    """Each asset of a failed reconciliation batch counts as a failed item."""
    fake_discovery.assets = AssetMigration(
        failures=(AssetBatchFailure(batch=0, source_ids=("a1", "a2"), error_type="HTTPError"),)
    )

    result = _migrate("run", "--source-profile", "source", "--destination-profile", "destination")

    assert result.exit_code == 1
    assert "batch 0 (2 assets): HTTPError" in result.output
    assert "2 items failed to migrate." in result.output


def test_batch_sizes_are_persisted(fake_discovery: FakeDiscovery) -> None:
    """Hidden batch-size options are stored with the run and reused on resume."""
    result = _migrate(
        "run",
        "--source-profile",
        "source",
        "--destination-profile",
        "destination",
        "--product-batch-size",
        "7",
        "--result-batch-size",
        "3",
    )
    assert result.exit_code == 0, result.output
    [run] = fake_discovery.runs()

    resumed = _migrate("run", "--migration-id", run.migration_id)

    assert resumed.exit_code == 0, resumed.output
    assert [(i.product_batch_size, i.result_batch_size) for i in fake_discovery.inputs] == [
        (7, 3),
        (7, 3),
    ]


def _unexpected_create(name: str) -> Workspace:
    raise AssertionError(f"unexpected workspace creation: {name}")


@pytest.fixture
def fake_plan(fake_discovery: FakeDiscovery, monkeypatch: pytest.MonkeyPatch) -> List[str]:
    """Replace planning and plan application with recorders; return the call order."""
    calls: List[str] = []

    def finish_plan(run: MigrationRun, api_url: str) -> MigrationPlan:
        if run.plan_complete:
            return run.read_plan()
        calls.append("plan")
        plan = MigrationPlan(
            migration_id=run.migration_id,
            discovery=MigrationDiscovery(
                workspaces=discover_workspaces(_named(["Lab"]), None),
                files=FileDiscovery(),
                test_monitor=TEST_MONITOR_DISCOVERY.model_copy(update={"failures": ()}),
                feeds=FeedDiscovery(),
                assets=AssetDiscovery(),
            ),
        )
        run.write_plan(plan)
        return plan

    def apply_saved_plan(run: MigrationRun, api_url: str) -> MigrationOutcome:
        calls.append("apply")
        fake_discovery.inputs.append(run.inputs)
        discovered = discover_workspaces(_named(["Lab"]), None)
        return MigrationOutcome(
            mapping=synchronize_workspaces(discovered, _named(["Lab"]), _unexpected_create, None),
            discovery=run.read_plan().discovery,
            test_monitor=TestMonitorMigration(),
            files=FileTransfer(),
        )

    def run_migration(run: MigrationRun, api_url: str) -> MigrationOutcome:
        finish_plan(run, api_url)
        return apply_saved_plan(run, api_url)

    monkeypatch.setattr(command, "finish_plan", finish_plan)
    monkeypatch.setattr(command, "apply_saved_plan", apply_saved_plan)
    monkeypatch.setattr(command, "run_migration", run_migration)
    return calls


def test_plan_saves_discovery_without_applying(
    fake_discovery: FakeDiscovery, fake_plan: List[str]
) -> None:
    """Planning stops after the plan is saved and names the run to apply."""
    result = _migrate("plan", "--source-profile", "source", "--destination-profile", "destination")

    assert result.exit_code == 0, result.output
    [run] = fake_discovery.runs()
    assert fake_plan == ["plan"]
    assert "Plan saved." in result.output
    assert run.plan_path.is_file()
    assert result.output.index(f"Migration ID: {run.migration_id}") < result.output.index(
        "  Products: 1"
    )
    assert f"slcli migrate apply --migration-id {run.migration_id}" in result.output
    assert "Feeds:\n  Included: 0\n  Excluded: 0" in result.output
    assert "Plan saved: products=1 results=1" in (run.directory / "migration.log").read_text(
        "utf-8"
    )


def test_apply_uses_the_plan_profiles_and_mappings(
    fake_discovery: FakeDiscovery, fake_plan: List[str]
) -> None:
    """Apply reads the run's saved inputs and never rediscovers the source."""
    planned = _migrate(
        "plan",
        "--source-profile",
        "source",
        "--destination-profile",
        "destination",
        "--workspace-mappings",
        "Lab:Dest",
    )
    [run] = fake_discovery.runs()

    result = _migrate("apply", "--migration-id", run.migration_id)

    assert planned.exit_code == 0, planned.output
    assert result.exit_code == 0, result.output
    assert fake_plan == ["plan", "apply"]
    [inputs] = fake_discovery.inputs
    assert (inputs.source_profile, inputs.destination_profile) == ("source", "destination")
    assert inputs.workspace_mappings == {"Lab": "Dest"}
    assert f"Migration ID: {run.migration_id}" in result.output


@pytest.mark.parametrize("subcommand", ["run", "apply"])
def test_saved_plan_checks_permissions_before_writes_without_rediscovery(
    fake_discovery: FakeDiscovery,
    fake_plan: List[str],
    monkeypatch: pytest.MonkeyPatch,
    subcommand: str,
) -> None:
    """Saved plans are rechecked before writes without requiring new discovery."""
    planned = _migrate("plan", "--source-profile", "source", "--destination-profile", "destination")
    assert planned.exit_code == 0, planned.output
    [run] = fake_discovery.runs()
    discovery_check = MagicMock(side_effect=AssertionError("unexpected discovery check"))
    monkeypatch.setattr(discovery_flow, "check_permissions_needed_for_discovery", discovery_check)
    missing = PermissionRequirement(
        "destination", "https://destination", "Lab", "Lab-id", "file:Create"
    )
    monkeypatch.setattr(
        orchestration,
        "check_permissions_needed_for_resource_migration",
        lambda *args: MigrationPermissionReport(missing=(missing,)),
    )
    monkeypatch.setattr(command, "run_migration", orchestration.run_migration)
    monkeypatch.setattr(command, "apply_saved_plan", orchestration.apply_saved_plan)
    migrate_flow = MagicMock()
    monkeypatch.setattr(orchestration, "migrate_flow", migrate_flow)

    result = _migrate(subcommand, "--migration-id", run.migration_id)

    assert result.exit_code == 1
    assert "file:Create" in result.output
    assert fake_plan == ["plan"]
    discovery_check.assert_not_called()
    migrate_flow.assert_not_called()


@pytest.mark.parametrize("saved", [False, True])
def test_orchestration_checks_plan_before_writes(
    fake_discovery: FakeDiscovery, monkeypatch: pytest.MonkeyPatch, saved: bool
) -> None:
    """Both applying a saved plan and running a new plan require preflight."""
    run = create_migration_run("source", "destination", None, fake_discovery.state_root, **SERVERS)
    discovery = MigrationDiscovery(
        workspaces=discover_workspaces(_named(["Lab"]), None),
        files=FileDiscovery(),
        test_monitor=TestMonitorDiscovery(),
        feeds=FeedDiscovery(),
        assets=AssetDiscovery(),
    )
    plan = MigrationPlan(migration_id=run.migration_id, discovery=discovery)
    if saved:
        run.write_plan(plan)
    else:
        monkeypatch.setattr(orchestration, "run_discovery", lambda *args: discovery)
    missing = PermissionRequirement(
        "destination", "https://destination", "Lab", "Lab-id", "file:Create"
    )
    monkeypatch.setattr(
        orchestration,
        "check_permissions_needed_for_resource_migration",
        lambda *args: MigrationPermissionReport(missing=(missing,)),
    )
    migrate_flow = MagicMock()
    monkeypatch.setattr(orchestration, "migrate_flow", migrate_flow)

    with pytest.raises(click.ClickException, match="required permissions are missing"):
        if saved:
            orchestration.apply_saved_plan(run, "http://prefect/api")
        else:
            orchestration.run_migration(run, "http://prefect/api")
    migrate_flow.assert_not_called()


def test_plan_by_id_finishes_planning_and_reuses_the_completed_plan(
    fake_discovery: FakeDiscovery, fake_plan: List[str]
) -> None:
    """Planning an existing run never applies it, even after an earlier apply."""
    run = create_migration_run("source", "destination", None, fake_discovery.state_root, **SERVERS)

    result = _migrate("plan", "--migration-id", run.migration_id)

    assert result.exit_code == 0, result.output
    assert fake_plan == ["plan"]
    assert f"slcli migrate apply --migration-id {run.migration_id}" in result.output

    repeated = _migrate("plan", "--migration-id", run.migration_id)
    assert repeated.exit_code == 0, repeated.output
    assert "Plan reused." in repeated.output
    assert "Plan saved." not in repeated.output
    assert fake_plan == ["plan"]

    applied = _migrate("apply", "--migration-id", run.migration_id)
    assert applied.exit_code == 0, applied.output
    after_apply = _migrate("plan", "--migration-id", run.migration_id)
    assert after_apply.exit_code == 0, after_apply.output
    assert "Plan reused." in after_apply.output
    assert fake_plan == ["plan", "apply"]
    log = (run.directory / "migration.log").read_text("utf-8")
    assert log.count("Plan saved:") == 1
    assert log.count("Plan reused:") == 2


@pytest.mark.parametrize("completed_plan", [False, True])
def test_run_by_id_finishes_planning_then_applies(
    fake_discovery: FakeDiscovery, fake_plan: List[str], completed_plan: bool
) -> None:
    """Run by ID plans only when needed and applies without changing the saved inputs."""
    run = create_migration_run(
        "source", "destination", {"Lab": "Dest"}, fake_discovery.state_root, **SERVERS
    )
    before = run.metadata_path.read_bytes()
    if completed_plan:
        planned = _migrate("plan", "--migration-id", run.migration_id)
        assert planned.exit_code == 0, planned.output

    result = _migrate("run", "--migration-id", run.migration_id)

    assert result.exit_code == 0, result.output
    assert fake_plan == ["plan", "apply"]
    assert fake_discovery.runs() == [run]
    assert run.metadata_path.read_bytes() == before
    [inputs] = fake_discovery.inputs
    assert inputs.workspace_mappings == {"Lab": "Dest"}


def test_apply_without_a_plan_fails_without_discovery(fake_discovery: FakeDiscovery) -> None:
    """Apply requires a completed plan; it does not silently discover."""
    run = create_migration_run("source", "destination", None, fake_discovery.state_root, **SERVERS)

    result = _migrate("apply", "--migration-id", run.migration_id)

    assert result.exit_code == 1
    assert "has no completed plan" in result.output
    assert not fake_discovery.calls


def test_incompatible_run_state_explains_recovery(fake_discovery: FakeDiscovery) -> None:
    """State from another schema version fails with guidance instead of a traceback."""
    run = create_migration_run("source", "destination", None, fake_discovery.state_root, **SERVERS)
    metadata = json.loads(run.metadata_path.read_text("utf-8"))
    run.metadata_path.write_text(json.dumps({**metadata, "schemaVersion": 1}), "utf-8")

    result = _migrate("run", "--migration-id", run.migration_id)

    assert result.exit_code == 1
    assert "incompatible slcli version" in result.output
    assert "slcli migrate plan" in result.output
    assert not fake_discovery.calls


def test_new_run_records_server_evidence(
    fake_discovery: FakeDiscovery, fake_plan: List[str]
) -> None:
    """A run stores each server's normalized URL and certificate fingerprint."""
    fake_discovery.certificates["https://source"] = "a" * 64

    result = _migrate("plan", "--source-profile", "source", "--destination-profile", "destination")

    assert result.exit_code == 0, result.output
    [run] = fake_discovery.runs()
    inputs = run.inputs
    assert inputs.source_server == ServerEvidence(url="https://source", certificate_sha256="a" * 64)
    assert inputs.destination_server == ServerEvidence(url="https://destination")


@pytest.mark.parametrize("subcommand", ["run", "plan", "apply"])
@pytest.mark.parametrize("role", ["source", "destination"])
@pytest.mark.parametrize(("auth_mode", "url_field"), [("api-key", "server"), ("pkce", "web-url")])
def test_profile_pointing_at_another_server_rejects_the_run(
    fake_discovery: FakeDiscovery,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    subcommand: str,
    role: str,
    auth_mode: str,
    url_field: str,
) -> None:
    """Existing runs refuse a changed server before resolving any credentials."""
    run = create_migration_run("source", "destination", None, fake_discovery.state_root, **SERVERS)
    config_path = tmp_path / "config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["profiles"][role].update({"auth-mode": auth_mode, url_field: "https://elsewhere"})
    config_path.write_text(json.dumps(config), encoding="utf-8")

    def resolve(profile_name: str) -> None:
        raise AssertionError("credentials were resolved before the server was verified")

    monkeypatch.setattr(command, "resolve_migration_connection", resolve)

    result = _migrate(subcommand, "--migration-id", run.migration_id)

    assert result.exit_code == 1
    assert f"{role} profile now points to https://elsewhere" in result.output
    assert not fake_discovery.calls
    log = (run.directory / "migration.log").read_text(encoding="utf-8")
    assert "Resume rejected" in log


def test_renewed_certificate_is_logged_and_resumes(fake_discovery: FakeDiscovery) -> None:
    """A changed TLS certificate at the same URL is expected after renewal; TLS decides trust."""
    run = create_migration_run(
        "source",
        "destination",
        None,
        fake_discovery.state_root,
        source_server=ServerEvidence(url="https://source", certificate_sha256="a" * 64),
        destination_server=SERVERS["destination_server"],
    )
    fake_discovery.certificates["https://source"] = "b" * 64

    result = _migrate("run", "--migration-id", run.migration_id)

    assert result.exit_code == 0, result.output
    assert "Warning" not in result.output
    log = (run.directory / "migration.log").read_text(encoding="utf-8")
    assert "Server certificate changed: role=source" in log


@pytest.mark.parametrize("subcommand", ["run", "plan", "apply"])
def test_external_prefect_server_option_is_hidden(subcommand: str) -> None:
    """Users are not offered a Prefect server whose ownership slcli cannot verify."""
    result = _migrate(subcommand, "--help")

    assert result.exit_code == 0
    assert "--prefect-api-url" not in result.output


@pytest.mark.parametrize(
    ("subcommand", "work"), [("run", "run_migration"), ("plan", "finish_plan")]
)
def test_interrupted_run_prints_the_resume_command(
    fake_discovery: FakeDiscovery,
    monkeypatch: pytest.MonkeyPatch,
    subcommand: str,
    work: str,
) -> None:
    """Ctrl+C stops with a distinct exit code and tells the user how to resume."""
    run = create_migration_run("source", "destination", None, fake_discovery.state_root, **SERVERS)

    def interrupted(run: MigrationRun, api_url: str) -> MigrationOutcome:
        raise KeyboardInterrupt

    monkeypatch.setattr(command, work, interrupted)

    result = _migrate(subcommand, "--migration-id", run.migration_id)

    assert result.exit_code == 130
    assert f"slcli migrate {subcommand} --migration-id {run.migration_id}" in result.output
    log = (run.directory / "migration.log").read_text(encoding="utf-8")
    assert f"Interrupted: migration={run.migration_id}" in log
    assert "Migration failed" not in log


@pytest.mark.parametrize(
    ("state", "unreadable", "exit_code"),
    [
        (DiffState.COMPLETE, (), 0),
        (DiffState.MISSING, (), ExitCodes.GENERAL_ERROR),
        (DiffState.COMPLETE, (UnreadableSource(resource="files"),), ExitCodes.GENERAL_ERROR),
    ],
)
def test_diff_saves_details_and_exits_non_zero_unless_fully_migrated(
    fake_discovery: FakeDiscovery,
    monkeypatch: pytest.MonkeyPatch,
    state: DiffState,
    unreadable: Tuple[UnreadableSource, ...],
    exit_code: int,
) -> None:
    diff = MigrationDiff(
        source_hostname="source.example",
        files=ResourceDiff(compared=1, state_counts={state: 1}),
        unreadable_source=unreadable,
    )

    def run_diff(run: MigrationRun, api_url: str) -> MigrationDiff:
        run.diff_path.write_text(diff.model_dump_json(), encoding="utf-8")
        return diff

    monkeypatch.setattr(command, "run_diff", run_diff)

    result = _migrate("diff", "--source-profile", "source", "--destination-profile", "destination")

    [run] = fake_discovery.runs()
    assert (result.exit_code, f"Details: {run.diff_path}" in result.output) == (exit_code, True)


@pytest.mark.parametrize("subcommand", ["run", "plan", "apply"])
def test_diff_cannot_be_continued_as_a_migration(
    fake_discovery: FakeDiscovery, monkeypatch: pytest.MonkeyPatch, subcommand: str
) -> None:
    """The ID a read-only diff prints is refused by every command that continues a migration."""
    monkeypatch.setattr(
        command, "run_diff", lambda run, api_url: MigrationDiff(source_hostname="source.example")
    )
    diff = _migrate("diff", "--source-profile", "source", "--destination-profile", "destination")
    [run] = fake_discovery.runs()

    result = _migrate(subcommand, "--migration-id", run.migration_id)

    assert f"Diff ID: {run.migration_id}" in diff.output
    assert "Migration ID" not in diff.output
    assert result.exit_code == ExitCodes.GENERAL_ERROR
    assert f"'{run.migration_id}' is a diff, not a migration." in result.output
