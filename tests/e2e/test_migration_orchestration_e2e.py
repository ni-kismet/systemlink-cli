"""Prefect-backed tests for persisted migration discovery."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from threading import Barrier, Event
from time import sleep
from typing import Any, Dict, List, Mapping, Optional, Sequence

import pytest

from slcli.migration import orchestration
from slcli.migration.annotations import SOURCE_ID
from slcli.migration.assets.discovery_task import discover_assets_task
from slcli.migration.assets.models import AssetDiscovery
from slcli.migration.assets.planning_task import plan_assets_task
from slcli.migration.auth.models import MigrationPermissionReport
from slcli.migration.connection import MigrationConnection
from slcli.migration.feeds.discovery_task import discover_feeds_task
from slcli.migration.feeds.models import FeedDiscovery
from slcli.migration.feeds.reconciliation_task import reconcile_feeds_task
from slcli.migration.files.client import FileContent, SourceFile
from slcli.migration.files.discovery_task import discover_files_task
from slcli.migration.files.models import DiscoveredFile, FileDiscovery, FileFailure, FileTransfer
from slcli.migration.files.planning_task import plan_files_task
from slcli.migration.files.transfer import UPLOAD_ATTEMPTS
from slcli.migration.files.transfer_task import transfer_files_task
from slcli.migration.orchestration import (
    apply_saved_plan,
    finish_plan,
    prefect_server,
    run_discovery,
    run_migration,
)
from slcli.migration.state import create_migration_run
from slcli.migration.testmonitor.discovery_task import discover_test_monitor_task
from slcli.migration.testmonitor.migration_task import (
    migrate_results_task,
    migrate_test_monitor_task,
)
from slcli.migration.testmonitor.models import (
    BatchResult,
    DiscoveredProduct,
    DiscoveredResult,
    MigratedItem,
    TestMonitorDiscovery,
    TestMonitorMigration,
)
from slcli.migration.testmonitor.planning_task import plan_test_monitor_task
from slcli.migration.testmonitor.writer import Record, WriteResponse
from slcli.migration.users.migration_task import migrate_users_task
from slcli.migration.users.models import UserMigrationSelections
from slcli.migration.workspace_client import Workspace
from slcli.migration.workspace_task import (
    discover_workspaces_task,
    find_destination_workspaces_task,
    synchronize_workspaces_task,
)
from slcli.migration.workspaces import (
    DiscoveredWorkspaces,
    MappedWorkspace,
    WorkspaceMapping,
    discover_workspaces,
)
from tests.migration_servers import SERVERS

# Uses a real Prefect server, so too slow for unit tests.
pytestmark = pytest.mark.e2e_migration

DISCOVERY = TestMonitorDiscovery(products=(DiscoveredProduct(id="p", workspace="Lab"),))
FILES_DISCOVERY = FileDiscovery(workspaces=("Lab",))


@dataclass
class FakeSource:
    """Records task executions in place of querying a source server."""

    fail: bool = False
    calls: List[Dict[str, object]] = field(default_factory=list)


def _unchanged_plan(
    migration_id: str, source_profile: str, destination_profile: str, discovery: Any, *args: Any
) -> Any:
    return discovery


@pytest.fixture
def fake_source(monkeypatch: pytest.MonkeyPatch) -> FakeSource:
    """Replace the discovery task bodies; Prefect still persists and caches them."""
    fake = FakeSource()
    monkeypatch.setattr(
        orchestration,
        "resolve_migration_connection",
        lambda profile: MigrationConnection(profile, f"https://{profile}", {}),
    )
    monkeypatch.setattr(
        "slcli.migration.flows.discover.resolve_migration_connection",
        lambda profile: MigrationConnection(profile, f"https://{profile}", {}),
    )
    monkeypatch.setattr(
        "slcli.migration.flows.discover.check_permissions_needed_for_discovery",
        lambda *args: MigrationPermissionReport(might_silently_omit_workspaces=True),
    )
    monkeypatch.setattr(
        orchestration,
        "check_permissions_needed_for_resource_migration",
        lambda *args: MigrationPermissionReport(might_silently_omit_workspaces=True),
    )
    monkeypatch.setattr(
        "slcli.migration.flows.migrate.select_users_task",
        lambda *_args: UserMigrationSelections(users=[]),
    )
    monkeypatch.setattr(migrate_users_task, "fn", lambda *_args: 0)

    def workspaces_discovery(
        migration_id: str, source_profile: str, names: Optional[List[str]]
    ) -> DiscoveredWorkspaces:
        source = [Workspace(id=f"{name}-id", name=name) for name in ("Default", "Lab", "Other")]
        return discover_workspaces(source, names)

    monkeypatch.setattr(discover_workspaces_task, "fn", workspaces_discovery)

    def test_monitor_discovery(
        migration_id: str, source_profile: str, workspaces: DiscoveredWorkspaces
    ) -> TestMonitorDiscovery:
        fake.calls.append(
            {
                "migration_id": migration_id,
                "profile": source_profile,
                "workspaces": list(workspaces.selected),
            }
        )
        if fake.fail:
            raise RuntimeError("source unavailable")
        return DISCOVERY

    monkeypatch.setattr(discover_test_monitor_task, "fn", test_monitor_discovery)

    def files_discovery(
        migration_id: str, source_profile: str, workspaces: DiscoveredWorkspaces
    ) -> FileDiscovery:
        return FILES_DISCOVERY

    monkeypatch.setattr(discover_files_task, "fn", files_discovery)
    monkeypatch.setattr(find_destination_workspaces_task, "fn", lambda *args: {})
    monkeypatch.setattr(plan_files_task, "fn", _unchanged_plan)
    monkeypatch.setattr(plan_test_monitor_task, "fn", _unchanged_plan)
    monkeypatch.setattr(discover_assets_task, "fn", lambda *args: AssetDiscovery())
    monkeypatch.setattr(plan_assets_task, "fn", lambda *args: AssetDiscovery())

    def feeds_discovery(
        migration_id: str,
        source_profile: str,
        workspaces: DiscoveredWorkspaces,
        workspace_mappings: Optional[Dict[str, str]],
    ) -> FeedDiscovery:
        return FeedDiscovery()

    monkeypatch.setattr(discover_feeds_task, "fn", feeds_discovery)
    monkeypatch.setattr(reconcile_feeds_task, "fn", lambda *args: args[-1])

    return fake


def test_discovery_persists_typed_task_result(
    fake_source: FakeSource, test_prefect_server: str, tmp_path: Path
) -> None:
    """The flow returns typed results and persists them in the run's storage."""
    run = create_migration_run("source", "destination", {"Lab": "Lab"}, tmp_path, **SERVERS)

    discovery = run_discovery(run, "source", "destination", {"Lab": "Lab"}, test_prefect_server)

    assert discovery.test_monitor == DISCOVERY
    assert discovery.files == FILES_DISCOVERY
    assert discovery.feeds == FeedDiscovery()
    assert discovery.assets == AssetDiscovery()
    assert fake_source.calls == [
        {"migration_id": run.migration_id, "profile": "source", "workspaces": ["Lab"]}
    ]
    assert len(list(run.results_path.iterdir())) == 12
    assert not run.server_home.exists()


def test_discovery_is_cached_per_input(
    fake_source: FakeSource, test_prefect_server: str, tmp_path: Path
) -> None:
    """Repeating the same inputs reuses the persisted task; new inputs recompute."""
    run = create_migration_run("source", "destination", None, tmp_path, **SERVERS)

    first = run_discovery(run, "source", "destination", {"Lab": "Lab"}, test_prefect_server)
    second = run_discovery(run, "source", "destination", {"Lab": "Lab"}, test_prefect_server)
    run_discovery(run, "source", "destination", {"Other": "Other"}, test_prefect_server)

    assert second == first
    assert [call["workspaces"] for call in fake_source.calls] == [["Lab"], ["Other"]]


def test_failed_run_does_not_affect_later_runs(
    fake_source: FakeSource, test_prefect_server: str, tmp_path: Path
) -> None:
    """A run-level failure surfaces and leaves the shared server usable."""
    fake_source.fail = True
    with pytest.raises(RuntimeError, match="source unavailable"):
        run_discovery(
            create_migration_run("source", "destination", None, tmp_path, **SERVERS),
            "source",
            "destination",
            None,
            test_prefect_server,
        )

    fake_source.fail = False
    run = create_migration_run("source", "destination", None, tmp_path, **SERVERS)

    assert (
        run_discovery(run, "source", "destination", None, test_prefect_server).test_monitor
        == DISCOVERY
    )


# Restarting over the same database exercises OS process and file-lock handling.
@pytest.mark.full_os_client_matrix
def test_managed_server_restart_reuses_persisted_discovery(
    fake_source: FakeSource, tmp_path: Path
) -> None:
    """A new managed server over the same run restores discovery without recomputing."""
    run = create_migration_run("source", "destination", None, tmp_path, **SERVERS)

    with prefect_server(run) as api_url:
        first = run_discovery(run, "source", "destination", None, api_url)
    with prefect_server(run) as api_url:
        second = run_discovery(run, "source", "destination", None, api_url)

    assert second == first
    assert len(fake_source.calls) == 1
    assert (run.server_home / "prefect.db").is_file()


def test_cached_discovery_does_not_depend_on_server_history(
    fake_source: FakeSource, test_prefect_server: str, tmp_path: Path
) -> None:
    """Result storage alone restores a run; any server can serve the next flow."""
    run = create_migration_run("source", "destination", None, tmp_path, **SERVERS)
    first = run_discovery(run, "source", "destination", None, test_prefect_server)

    with prefect_server(run) as fresh_server_url:
        second = run_discovery(run, "source", "destination", None, fresh_server_url)

    assert second == first
    assert len(fake_source.calls) == 1


@pytest.mark.parametrize("failing_task", [None, "users", "files", "test-monitor"])
def test_migrations_run_concurrently(
    fake_source: FakeSource,
    test_prefect_server: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failing_task: Optional[str],
) -> None:
    """All tasks overlap, and failures are propagated."""
    barrier = Barrier(3, timeout=30)
    completed = {name: Event() for name in ("users", "files", "test-monitor")}
    mapping = WorkspaceMapping(
        workspaces=(
            MappedWorkspace(
                source_name="Lab",
                source_id="Lab-id",
                destination_name="Destination",
                destination_id="dest-id",
            ),
        )
    )
    monkeypatch.setattr(synchronize_workspaces_task, "fn", lambda *args: mapping)

    def finish(name: str) -> None:
        barrier.wait()
        if failing_task == name:
            raise RuntimeError(f"{name} failed")
        if failing_task is not None:
            sleep(0.5)
        completed[name].set()

    def migrate_users(*args: Any) -> int:
        finish("users")
        return 0

    def transfer(*args: Any) -> FileTransfer:
        finish("files")
        return FileTransfer(transferred=1)

    def migrate_monitor(*args: Any) -> TestMonitorMigration:
        finish("test-monitor")
        return TestMonitorMigration()

    monkeypatch.setattr(migrate_users_task, "fn", migrate_users)
    monkeypatch.setattr(transfer_files_task, "fn", transfer)
    monkeypatch.setattr(migrate_test_monitor_task, "fn", migrate_monitor)

    run = create_migration_run("source", "destination", {"Lab": "Destination"}, tmp_path, **SERVERS)

    if failing_task is None:
        outcome = run_migration(run, test_prefect_server)
        assert outcome.files == FileTransfer(transferred=1)
        assert outcome.test_monitor == TestMonitorMigration()
        assert all(event.is_set() for event in completed.values())
    else:
        with pytest.raises(RuntimeError, match=f"{failing_task} failed"):
            run_migration(run, test_prefect_server)
    assert all(event.is_set() for name, event in completed.items() if name != failing_task)


def test_saved_plan_reviews_and_migrates_users_on_apply(
    fake_source: FakeSource,
    test_prefect_server: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Planning does not review users; applying the saved plan migrates the selection."""
    events: List[str] = []
    selected = UserMigrationSelections(users=[])

    def review(*args: Any) -> UserMigrationSelections:
        events.append("review")
        return selected

    def synchronize(*args: Any) -> WorkspaceMapping:
        events.append("workspaces")
        return WorkspaceMapping()

    def migrate_users(destination: str, users: UserMigrationSelections) -> int:
        assert destination == "destination"
        assert users == UserMigrationSelections(users=[])
        events.append("users")
        return 0

    monkeypatch.setattr(synchronize_workspaces_task, "fn", synchronize)
    monkeypatch.setattr("slcli.migration.flows.migrate.select_users_task", review)
    monkeypatch.setattr(migrate_users_task, "fn", migrate_users)
    monkeypatch.setattr(transfer_files_task, "fn", lambda *args: FileTransfer())
    monkeypatch.setattr(migrate_test_monitor_task, "fn", lambda *args: TestMonitorMigration())
    run = create_migration_run("source", "destination", None, tmp_path, **SERVERS)

    finish_plan(run, test_prefect_server)
    assert events == []

    apply_saved_plan(run, test_prefect_server)
    assert events == ["workspaces", "review", "users"]


def test_file_transfer_resume_reuses_partial_outcomes(
    fake_source: FakeSource,
    test_prefect_server: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Persist the file map and partial outcome; resume does not retry recorded errors."""
    intended_good, intended_bad = ("ab" * 12, "cd" * 12)
    discovery = FileDiscovery(
        files=(
            DiscoveredFile(id="good", workspace="Lab", name="good.txt"),
            DiscoveredFile(id="bad", workspace="Lab", name="bad.txt"),
        ),
        source_to_destination_id_map={"good": intended_good, "bad": intended_bad},
        workspaces=("Lab",),
    )
    mapping = WorkspaceMapping(
        workspaces=(
            MappedWorkspace(
                source_name="Lab",
                source_id="Lab-id",
                destination_name="Destination",
                destination_id="dest-id",
            ),
        )
    )
    stored: Dict[str, SourceFile] = {}
    uploads: List[str] = []
    downloads: List[str] = []
    fail = True

    class Endpoint:
        """In-memory file API; Prefect flow and task persistence remain real."""

        @contextmanager
        def download_file(self, file_id: str) -> Iterator[FileContent]:
            """Record downloads, failing one source until the run resumes."""
            downloads.append(file_id)
            if fail and file_id == "bad":
                raise RuntimeError("source temporarily unavailable")
            yield FileContent([file_id.encode()], len(file_id))

        def query_files_by_ids(self, ids: Sequence[str]) -> List[SourceFile]:
            """Return destination metadata for the exact planned IDs."""
            return [stored[file_id] for file_id in ids if file_id in stored]

        def upload_file(
            self,
            file_id: str,
            workspace_id: str,
            filename: str,
            properties: Mapping[str, Any],
            content: FileContent,
        ) -> str:
            """Store the metadata under the requested ID, as the server does for new IDs."""
            assert b"".join(content.chunks) == properties[SOURCE_ID].encode()
            uploads.append(file_id)
            stored[file_id] = SourceFile(id=file_id, properties=dict(properties))
            return file_id

    monkeypatch.setattr("slcli.migration.files.transfer._sleep", lambda seconds: None)
    monkeypatch.setattr(discover_files_task, "fn", lambda *args: discovery)
    monkeypatch.setattr(synchronize_workspaces_task, "fn", lambda *args: mapping)
    monkeypatch.setattr(migrate_test_monitor_task, "fn", lambda *args: TestMonitorMigration())
    monkeypatch.setattr(
        "slcli.migration.files.transfer_task.resolve_migration_connection",
        lambda profile: MigrationConnection(profile, f"https://{profile}", {}),
    )
    monkeypatch.setattr(
        "slcli.migration.files.transfer_task.FilesClient", lambda connection: Endpoint()
    )
    run = create_migration_run("source", "destination", {"Lab": "Destination"}, tmp_path, **SERVERS)

    first = run_migration(run, test_prefect_server)
    assert first.files == FileTransfer(
        transferred=1,
        failures=(FileFailure(id="bad", workspace="Lab", error_type="RuntimeError"),),
    )
    assert run.read_plan().discovery.files == discovery
    assert uploads == [intended_good]
    assert downloads == ["good"] + ["bad"] * UPLOAD_ATTEMPTS

    def unexpected_discovery(*args: object) -> None:
        pytest.fail("A saved file map must be reused without running discovery")

    monkeypatch.setattr("slcli.migration.orchestration.run_discovery", unexpected_discovery)
    fail = False
    resumed = run_migration(run, test_prefect_server)
    assert resumed == first
    assert uploads == [intended_good]
    assert downloads == ["good"] + ["bad"] * UPLOAD_ATTEMPTS

    def unexpected_client(connection: MigrationConnection) -> None:
        pytest.fail("A completed transfer must load its persisted result")

    monkeypatch.setattr("slcli.migration.files.transfer_task.FilesClient", unexpected_client)
    cached = apply_saved_plan(run, test_prefect_server)
    assert cached == resumed


@pytest.mark.parametrize("interrupt_stage", [None, "transfer", "completion"])
def test_result_completion_follows_test_monitor_migration(
    fake_source: FakeSource,
    test_prefect_server: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    interrupt_stage: Optional[str],
) -> None:
    """Results turn COMPLETE once Test Monitor migration succeeds; resumed runs do not repeat it."""
    from slcli.migration.annotations import COMPLETE, INCOMPLETE, STATUS

    intended, second = "ab" * 12, "cd" * 12
    discovery = FileDiscovery(
        files=(
            DiscoveredFile(id="source-file", workspace="Lab"),
            DiscoveredFile(id="second-file", workspace="Lab"),
        ),
        source_to_destination_id_map={"source-file": intended, "second-file": second},
    )
    mapping = WorkspaceMapping()
    migration = TestMonitorMigration(
        results=(
            BatchResult(
                resource="results",
                batch=0,
                migrated=(
                    MigratedItem(source_id="source-result", destination_id="dest-result"),
                    MigratedItem(source_id="second-source", destination_id="second-result"),
                ),
            ),
        )
    )
    completions: List[Record] = []
    batch_calls: List[int] = []
    records: Dict[str, Record] = {
        "dest-result": {"id": "dest-result", "properties": {STATUS: INCOMPLETE}},
        "second-result": {"id": "second-result", "properties": {STATUS: INCOMPLETE}},
    }
    interrupted = False

    class Writer:
        """Capture completion updates and optionally lose one response."""

        def __init__(self, connection: MigrationConnection) -> None:
            assert connection.profile_name == "destination"

        def update_results(self, results: List[Record], *, replace: bool = False) -> WriteResponse:
            nonlocal interrupted
            assert not replace
            for result in results:
                records[result["id"]]["properties"].update(result["properties"])
                completions.append(result)
            if interrupt_stage == "completion" and not interrupted:
                interrupted = True
                raise RuntimeError("response lost during completion")
            return WriteResponse(created=results)

    monkeypatch.setattr(discover_files_task, "fn", lambda *args: discovery)
    monkeypatch.setattr(
        discover_test_monitor_task,
        "fn",
        lambda *args: TestMonitorDiscovery(
            results=(
                DiscoveredResult(
                    id="source-result",
                    product_id=None,
                    workspace="Lab",
                    status="PASSED",
                    updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                    started_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                ),
                DiscoveredResult(
                    id="second-source",
                    product_id=None,
                    workspace="Lab",
                    status="PASSED",
                    updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                    started_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                ),
            )
        ),
    )
    monkeypatch.setattr(synchronize_workspaces_task, "fn", lambda *args: mapping)

    def transfer(*args: Any) -> FileTransfer:
        nonlocal interrupted
        if interrupt_stage == "transfer" and not interrupted:
            interrupted = True
            raise RuntimeError("file transfer failed")
        return FileTransfer(transferred=2)

    monkeypatch.setattr(transfer_files_task, "fn", transfer)

    def migrate_result_batch(
        migration_id: str,
        source_profile: str,
        destination_profile: str,
        mapping: WorkspaceMapping,
        batch: int,
        results: List[DiscoveredResult],
        file_id_map: Dict[str, str],
        file_id_map_digest: str,
    ) -> BatchResult:
        assert file_id_map == {"source-file": intended, "second-file": second}
        assert {result.id for result in results} == {"source-result", "second-source"}
        batch_calls.append(batch)
        return migration.results[0]

    monkeypatch.setattr(migrate_results_task, "fn", migrate_result_batch)
    monkeypatch.setattr(
        "slcli.migration.testmonitor.migration_task.resolve_migration_connection",
        lambda profile: MigrationConnection(profile, f"https://{profile}", {}),
    )
    monkeypatch.setattr("slcli.migration.testmonitor.migration_task.TestMonitorWriter", Writer)
    run = create_migration_run("source", "destination", {"Lab": "Destination"}, tmp_path, **SERVERS)

    if interrupt_stage is not None:
        with pytest.raises(RuntimeError, match="response lost|file transfer failed"):
            run_migration(run, test_prefect_server)
        if interrupt_stage == "transfer":
            assert all(record["properties"][STATUS] == COMPLETE for record in records.values())
    outcome = run_migration(run, test_prefect_server)

    assert all(record["properties"][STATUS] == COMPLETE for record in records.values())
    resumed = run_migration(run, test_prefect_server)
    assert resumed == outcome
    assert batch_calls == [0]
