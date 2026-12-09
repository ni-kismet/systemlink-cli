"""Subprocess fixture for exercising interruption of real Prefect migration batches."""

import json
import os
import subprocess
import sys
import time
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from prefect.task_runners import ThreadPoolTaskRunner

from slcli.main import cli
from slcli.migration import command, orchestration
from slcli.migration.annotations import SOURCE_ID
from slcli.migration.assets.discovery_task import discover_assets_task
from slcli.migration.assets.models import AssetDiscovery
from slcli.migration.assets.planning_task import plan_assets_task
from slcli.migration.auth.models import MigrationPermissionReport
from slcli.migration.connection import MigrationConnection
from slcli.migration.feeds.discovery_task import discover_feeds_task
from slcli.migration.feeds.models import FeedDiscovery
from slcli.migration.files import transfer_task
from slcli.migration.files.discovery_task import discover_files_task
from slcli.migration.files.models import FileDiscovery
from slcli.migration.files.planning_task import plan_files_task
from slcli.migration.flows import discover
from slcli.migration.flows.service import migration_task_runner
from slcli.migration.prefect_server import ManagedPrefectServer
from slcli.migration.state import (
    STATE_DIR_ENV,
    MigrationDiscovery,
    MigrationPlan,
    create_migration_run,
)
from slcli.migration.testmonitor import migration_task
from slcli.migration.testmonitor.client import MigratedResultQuery
from slcli.migration.testmonitor.client import Product as DestinationProduct
from slcli.migration.testmonitor.client import Result as DestinationResult
from slcli.migration.testmonitor.discovery_task import discover_test_monitor_task
from slcli.migration.testmonitor.models import (
    BatchResult,
    DiscoveredProduct,
    DiscoveredResult,
    MigratedItem,
    TestMonitorDiscovery,
)
from slcli.migration.testmonitor.planning_task import plan_test_monitor_task
from slcli.migration.testmonitor.writer import WriteResponse
from slcli.migration.trust import ServerEvidence
from slcli.migration.users import select_task
from slcli.migration.users.models import UserMigrationSelections
from slcli.migration.workspace_task import (
    discover_workspaces_task,
    find_destination_workspaces_task,
    synchronize_workspaces_task,
)
from slcli.migration.workspaces import DiscoveredWorkspaces, MappedWorkspace, WorkspaceMapping


@dataclass
class ReconciliationClient:
    """Source records and destination products persisted across CLI processes."""

    connection: MigrationConnection
    root: Path

    def query_migrated_products(
        self, migration_id: str, source_hostname: str, source_ids: Sequence[str]
    ) -> list[DestinationProduct]:
        """Read destination writes left by an earlier CLI process."""
        state = self.root / "destination-products.json"
        if self.connection.profile_name != "destination" or not state.exists():
            return []
        products = [
            DestinationProduct.model_validate(record)
            for record in json.loads(state.read_text("utf-8"))
        ]
        return [product for product in products if product.properties[SOURCE_ID] in source_ids]

    def query_migrated_results(self, query: MigratedResultQuery) -> list[DestinationResult]:
        """Read destination results left by an earlier CLI process."""
        if self.connection.profile_name != "destination":
            return []
        return [
            DestinationResult.model_validate(record)
            for record in _read_records(self.root / "destination-results.json")
            if record["properties"][SOURCE_ID] in query.source_ids
        ]

    def query_records(
        self, collection: str, filter_expr: str, substitutions: Any
    ) -> List[Dict[str, Any]]:
        """Return the single source product and result used by crash-recovery scenarios."""
        if collection == "products":
            return [
                {
                    "id": "product-0",
                    "partNumber": "PN-0",
                    "workspace": "source-ws",
                    "properties": {},
                }
            ]
        if collection == "results":
            return [_SOURCE_RESULT]
        if collection == "steps":
            return []
        raise ValueError(f"Unexpected collection in recovery test: {collection}")


_RESULT_STARTED_AT = "2026-01-01T00:00:00Z"
_SOURCE_RESULT = {
    "id": "result-0",
    "partNumber": "PN-0",
    "workspace": "source-ws",
    "status": {"statusType": "PASSED"},
    "startedAt": _RESULT_STARTED_AT,
    "updatedAt": _RESULT_STARTED_AT,
    "properties": {},
}


def _read_records(state: Path) -> List[Dict[str, Any]]:
    return json.loads(state.read_text("utf-8")) if state.exists() else []


@dataclass
class ReconciliationWriter:
    """Persist destination writes before pausing for a simulated client crash."""

    root: Path

    def create_products(self, products: Sequence[Dict[str, Any]]) -> WriteResponse:
        """Append writes so an accidental duplicate remains visible after resume."""
        return self._create("products", products)

    def create_results(self, results: Sequence[Dict[str, Any]]) -> WriteResponse:
        """Append INCOMPLETE results; each attempt gets a distinct destination ID."""
        return self._create("results", results)

    def create_steps(self, steps: Sequence[Dict[str, Any]]) -> WriteResponse:
        """Accept the empty step set of the source result."""
        return WriteResponse(created=list(steps))

    def update_results(
        self, results: Sequence[Dict[str, Any]], *, replace: bool = False
    ) -> WriteResponse:
        """Merge completion properties into persisted results."""
        state = self.root / "destination-results.json"
        updates = {update["id"]: update["properties"] for update in results}
        current = _read_records(state)
        for record in current:
            record["properties"].update(updates.get(record["id"], {}))
        state.write_text(json.dumps(current), encoding="utf-8")
        return WriteResponse(created=[{"id": record_id} for record_id in updates])

    def delete_results(self, ids: Sequence[str]) -> None:
        """Remove results and record what reconciliation deleted."""
        state = self.root / "destination-results.json"
        current = _read_records(state)
        state.write_text(
            json.dumps([record for record in current if record["id"] not in ids]),
            encoding="utf-8",
        )
        deleted = self.root / "deleted-results.json"
        deleted.write_text(json.dumps(_read_records(deleted) + list(ids)), encoding="utf-8")

    def _create(self, collection: str, records: Sequence[Dict[str, Any]]) -> WriteResponse:
        if not records:
            return WriteResponse()
        state = self.root / f"destination-{collection}.json"
        current = _read_records(state)
        created = [
            {
                **({"updatedAt": _RESULT_STARTED_AT} if collection == "results" else {}),
                **record,
                "id": (
                    f"destination-{record['properties'][SOURCE_ID]}"
                    if collection == "products"
                    else f"destination-{record['properties'][SOURCE_ID]}-{len(current)}"
                ),
            }
            for record in records
        ]
        state.write_text(json.dumps(current + created), encoding="utf-8")
        if (
            collection == _paused_collection(self.root)
            and not (self.root / "resume-reconciliation").exists()
        ):
            (self.root / "destination-write").touch()
            while not (self.root / "release-write").exists():
                time.sleep(0.1)
        return WriteResponse(created=created)


def _paused_collection(root: Path) -> Optional[str]:
    """Return the destination collection whose first write precedes a simulated crash."""
    if (root / "partial-write-test").exists():
        return "products"
    if (root / "partial-result-test").exists():
        return "results"
    return None
def _reconciliation_mapping(
    migration_id: str,
    destination_profile: str,
    source_workspaces: DiscoveredWorkspaces,
    workspace_mappings: Optional[Dict[str, str]],
) -> WorkspaceMapping:
    return WorkspaceMapping(
        workspaces=(
            MappedWorkspace(
                source_name="Lab",
                source_id="source-ws",
                destination_name="Dest",
                destination_id="destination-ws",
            ),
        )
    )


def _connection(profile: str) -> MigrationConnection:
    return MigrationConnection(profile, f"https://{profile}", {})


def _connections(source: str, destination: str) -> tuple[MigrationConnection, MigrationConnection]:
    return _connection(source), _connection(destination)


def _migration_id(root: Path) -> str:
    os.environ[STATE_DIR_ENV] = str(root / "state")
    id_path = root / "migration-id"
    if not id_path.exists():
        run = create_migration_run(
            "source",
            "destination",
            None,
            product_batch_size=1,
            source_server=ServerEvidence(url="https://source"),
            destination_server=ServerEvidence(url="https://destination"),
        )
        if not (root / "plan").exists():
            run.write_plan(
                MigrationPlan(
                    migration_id=run.migration_id,
                    discovery=MigrationDiscovery(
                        workspaces=DiscoveredWorkspaces(),
                        files=FileDiscovery(),
                        assets=AssetDiscovery(),
                        feeds=FeedDiscovery(),
                        test_monitor=TestMonitorDiscovery(
                            products=tuple(
                                DiscoveredProduct(id=f"product-{index}", workspace="Lab")
                                for index in range(
                                    1 if _paused_collection(root)
                                    else 8 if (root / "queue").exists() else 2
                                )
                            ),
                            results=(
                                (
                                    DiscoveredResult(
                                        id="result-0",
                                        product_id="product-0",
                                        workspace="Lab",
                                        status="PASSED",
                                        updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                                        started_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                                    ),
                                )
                                if (root / "partial-result-test").exists()
                                else ()
                            ),
                        ),
                    ),
                )
            )
        id_path.write_text(run.migration_id, encoding="utf-8")
    return id_path.read_text(encoding="utf-8")


def _configure_driver(root: Path) -> None:
    def migrate_product_batch(
        migration_id: str,
        source_profile: str,
        destination_profile: str,
        mapping: WorkspaceMapping,
        batch: int,
        products: List[DiscoveredProduct],
    ) -> BatchResult:
        count = root / f"batch-{batch}-count"
        count.write_text(str(int(count.read_text()) + 1 if count.exists() else 1))
        if batch != 0:
            (root / "active").touch()
            while not (root / "release").exists():
                time.sleep(0.1)
        return BatchResult(
            resource="products",
            batch=batch,
            migrated=(
                MigratedItem(source_id=products[0].id, destination_id=f"destination-{batch}"),
            ),
        )

    def discover_workspaces(
        migration_id: str, source_profile: str, explicit_workspace_selection: Optional[List[str]]
    ) -> DiscoveredWorkspaces:
        (root / "active").touch()
        while not (root / "release").exists():
            time.sleep(0.1)
        return DiscoveredWorkspaces()

    original_stop = ManagedPrefectServer.stop
    original_popen = subprocess.Popen
    original_submit = ThreadPoolTaskRunner.submit

    def record_cancelled_batch(future: Future[Any]) -> None:
        if future.cancelled():
            (root / "queued-cancelled").touch()

    def submit(runner: Any, task: Any, *args: Any, **kwargs: Any) -> Any:
        future = original_submit(runner, task, *args, **kwargs)
        if task.name == "migrate-test-monitor-products":
            future.wrapped_future.add_done_callback(record_cancelled_batch)
        return future

    def popen(*args: Any, **kwargs: Any) -> subprocess.Popen[str]:
        process: subprocess.Popen[str] = original_popen(*args, **kwargs)
        pid_file = root / "server-pid.tmp"
        pid_file.write_text(str(process.pid), encoding="utf-8")
        pid_file.replace(root / "server-pid")
        if (root / "slow-start").exists():
            (root / "starting").touch()
            while not (root / "release-start").exists():
                time.sleep(0.1)
        return process

    def stop(server: ManagedPrefectServer) -> None:
        if (root / "slow-stop").exists():
            (root / "stopping").touch()
            while not (root / "release-stop").exists():
                time.sleep(0.1)
        original_stop(server)

    if _paused_collection(root):
        setattr(migration_task, "TestMonitorClient", partial(ReconciliationClient, root=root))
        setattr(migration_task, "TestMonitorWriter", lambda _connection: ReconciliationWriter(root))
        synchronize_workspaces_task.fn = _reconciliation_mapping
    else:
        migration_task.migrate_products_task.fn = migrate_product_batch
        synchronize_workspaces_task.fn = lambda *args: WorkspaceMapping()

    setattr(command, "_connections", _connections)
    setattr(command, "migration_base_url", lambda profile: f"https://{profile}")
    setattr(command, "certificate_sha256", lambda url: None)
    setattr(orchestration, "resolve_migration_connection", _connection)
    setattr(discover, "resolve_migration_connection", _connection)
    setattr(
        orchestration,
        "check_permissions_needed_for_resource_migration",
        lambda *args: MigrationPermissionReport(),
    )
    setattr(
        discover,
        "check_permissions_needed_for_discovery",
        lambda *args: MigrationPermissionReport(),
    )
    setattr(migration_task, "resolve_migration_connection", _connection)
    setattr(transfer_task, "resolve_migration_connection", _connection)
    discover_workspaces_task.fn = discover_workspaces
    find_destination_workspaces_task.fn = lambda *args: {}
    discover_files_task.fn = lambda *args: FileDiscovery()
    plan_files_task.fn = lambda *args: FileDiscovery()
    discover_test_monitor_task.fn = lambda *args: TestMonitorDiscovery()
    plan_test_monitor_task.fn = lambda *args: TestMonitorDiscovery()
    discover_assets_task.fn = lambda *args: AssetDiscovery()
    plan_assets_task.fn = lambda *args: AssetDiscovery()
    discover_feeds_task.fn = lambda *args: FeedDiscovery()
    select_task.select_users_task.fn = lambda *_args: UserMigrationSelections(users=[])
    setattr(ManagedPrefectServer, "stop", stop)
    setattr(subprocess, "Popen", popen)
    if (root / "queue").exists():
        orchestration.migrate_flow = orchestration.migrate_flow.with_options(
            task_runner=migration_task_runner(batch_workers=1)
        )
        setattr(ThreadPoolTaskRunner, "submit", submit)


def main() -> None:
    """Run the CLI with process-local fakes and file-based test checkpoints."""
    root = Path(sys.argv[1])
    migration_id = _migration_id(root)
    _configure_driver(root)
    arguments = [
        "migrate",
        "plan" if (root / "plan").exists() else "run",
        "--migration-id",
        migration_id,
    ]
    if len(sys.argv) > 2:
        arguments += ["--prefect-api-url", sys.argv[2]]
    cli(arguments)


if __name__ == "__main__":
    main()
