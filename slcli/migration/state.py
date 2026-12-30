"""Migration identity and user-scoped run state."""

import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import cached_property
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Dict, Literal, Optional

from pydantic import ConfigDict, model_validator
from pydantic.alias_generators import to_camel

from slcli._version import __version__
from slcli.migration.assets.models import AssetDiscovery
from slcli.migration.feeds.models import FeedDiscovery
from slcli.migration.files.models import FileDiscovery
from slcli.migration.schema import VersionedModel
from slcli.migration.testmonitor.models import TestMonitorDiscovery
from slcli.migration.trust import ServerEvidence
from slcli.migration.workspaces import DiscoveredWorkspaces
from slcli.paths import get_state_dir

STATE_DIR_ENV = "SLCLI_MIGRATION_STATE_DIR"
DEFAULT_PRODUCT_BATCH_SIZE = 500
DEFAULT_RESULT_BATCH_SIZE = 100
DEFAULT_ASSET_BATCH_SIZE = 500

RunKind = Literal["migration", "diff"]
"""A diff only reads both servers, so its run must never be continued as a migration."""


class MigrationDiscovery(VersionedModel):
    """Discovery results for every supported resource type."""

    model_config = ConfigDict(frozen=True)

    workspaces: DiscoveredWorkspaces
    files: FileDiscovery
    test_monitor: TestMonitorDiscovery
    feeds: FeedDiscovery
    """The planned and destination-reconciled feed discovery result."""
    assets: AssetDiscovery


class MigrationPlan(VersionedModel):
    """The completed discovery snapshot belonging to one logical run."""

    migration_id: str
    discovery: MigrationDiscovery

    @model_validator(mode="after")
    def _require_complete(self) -> "MigrationPlan":
        if self.discovery.files.failures or self.discovery.test_monitor.failures:
            raise ValueError("Discovery is incomplete")
        files = self.discovery.files
        planned_ids = files.source_to_destination_id_map
        if planned_ids.keys() != {file.id for file in (*files.files, *files.previously_migrated)}:
            raise ValueError("The plan does not map every discovered file")
        for asset in self.discovery.assets.assets:
            if asset.decision is None:
                raise ValueError(f"Asset {asset.id} is not planned")
            if asset.decision == "include":
                if asset.destination_workspace is None:
                    raise ValueError(f"Asset {asset.id} has no destination workspace")
                unmapped = {link.file_id for link in asset.unmapped_file_links}
                if not set(asset.file_ids) - unmapped <= planned_ids.keys():
                    raise ValueError(f"Asset {asset.id} links a file that is not in the plan")
        return self


class RunInputs(VersionedModel):
    """Immutable, non-secret identity and inputs of one migration run.

    Profiles are referenced by name to avoid copying credentials to persisted state.
    They must be re-resolved on resume.

    Mutable lifecycle state lives in Prefect flow and task runs, not here.
    """

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, frozen=True)

    migration_id: str
    kind: RunKind = "migration"
    cli_version: str = __version__
    source_profile: str
    destination_profile: str
    source_server: ServerEvidence
    destination_server: ServerEvidence
    """Evidence that resumed runs still target the servers the run started against."""
    workspace_mappings: Optional[Dict[str, str]]
    product_batch_size: int = DEFAULT_PRODUCT_BATCH_SIZE
    result_batch_size: int = DEFAULT_RESULT_BATCH_SIZE
    """Batch sizes define task cache identity, so a run keeps them for its lifetime."""
    asset_batch_size: int = DEFAULT_ASSET_BATCH_SIZE
    created_at: datetime


@dataclass(frozen=True)
class MigrationRun:
    """Paths and validated inputs for one migration run."""

    migration_id: str
    directory: Path

    @property
    def metadata_path(self) -> Path:
        """Return the run metadata path."""
        return self.directory / "metadata.json"

    @property
    def results_path(self) -> Path:
        """Return the Prefect result storage, the source of truth for completed tasks."""
        return self.directory / "results"

    @property
    def plan_path(self) -> Path:
        """Return the path to the completed migration plan."""
        return self.directory / "plan.json"

    @property
    def plan_complete(self) -> bool:
        """Return whether the completed migration plan exists."""
        return self.plan_path.exists()

    @property
    def diff_path(self) -> Path:
        """Return the path to the detailed diff of a diff run."""
        return self.directory / "diff.json"

    @property
    def client_home(self) -> Path:
        """Return the Prefect home for the slcli process running the flow."""
        return self.directory / "prefect-client"

    @property
    def server_home(self) -> Path:
        """Return the home of a Prefect server managed by slcli for this run."""
        return self.directory / "prefect-server"

    @cached_property
    def inputs(self) -> RunInputs:
        """Load and validate this run's inputs on first access."""
        inputs = RunInputs.model_validate_json(self.metadata_path.read_text(encoding="utf-8"))
        if inputs.migration_id != self.migration_id:
            raise ValueError(f"Migration '{self.migration_id}' metadata has a different identity")
        return inputs

    def write_inputs(self, inputs: RunInputs) -> None:
        """Atomically write this run's inputs and update their cached value."""
        if inputs.migration_id != self.migration_id:
            raise ValueError(f"Migration '{self.migration_id}' metadata has a different identity")
        temporary_path = self.metadata_path.with_suffix(".json.tmp")
        temporary_path.write_text(inputs.model_dump_json(by_alias=True, indent=2), "utf-8")
        temporary_path.replace(self.metadata_path)
        # Keep the cached property in sync only after the write succeeds.
        self.__dict__["inputs"] = inputs

    def read_plan(self) -> MigrationPlan:
        """Read and validate the saved plan; raise FileNotFoundError if absent."""
        plan = MigrationPlan.model_validate_json(self.plan_path.read_bytes())
        self._validate_plan_identity(plan)
        return plan

    def write_plan(self, plan: MigrationPlan) -> None:
        """Atomically save a completed plan for this run."""
        self._validate_plan_identity(plan)
        payload = plan.model_dump_json().encode("utf-8")
        with NamedTemporaryFile(dir=self.directory, delete=False) as temporary:
            path = Path(temporary.name)
            try:
                temporary.write(payload)
                temporary.close()
                path.replace(self.plan_path)
            finally:
                temporary.close()
                path.unlink(missing_ok=True)

    def _validate_plan_identity(self, plan: MigrationPlan) -> None:
        if plan.migration_id != self.migration_id:
            raise ValueError("The saved plan belongs to a different migration.")


def get_migration_root() -> Path:
    """Return the per-user directory that contains migration runs."""
    override = os.environ.get(STATE_DIR_ENV)
    return Path(override) if override else get_state_dir() / "migrations"


def _validate_created_migration_id(migration_id: str) -> None:
    """Require the canonical UUIDv4 text emitted by :func:`create_migration_run`."""
    try:
        parsed_id = uuid.UUID(migration_id)
    except ValueError as exc:
        raise ValueError(f"Migration ID '{migration_id}' is invalid") from exc
    if parsed_id.version != 4 or str(parsed_id) != migration_id:
        raise ValueError(f"Migration ID '{migration_id}' is invalid")


def new_migration_id() -> str:
    """Return a new random migration ID; tests replace this for reproducible runs."""
    return str(uuid.uuid4())


def create_migration_run(
    source_profile: str,
    destination_profile: str,
    workspace_mappings: Optional[Dict[str, str]],
    root: Optional[Path] = None,
    product_batch_size: int = DEFAULT_PRODUCT_BATCH_SIZE,
    result_batch_size: int = DEFAULT_RESULT_BATCH_SIZE,
    *,
    source_server: ServerEvidence,
    destination_server: ServerEvidence,
    kind: RunKind = "migration",
) -> MigrationRun:
    """Create a new run directory, readable only by the current user, and its inputs."""
    root = root or get_migration_root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    migration_id = new_migration_id()
    run = MigrationRun(migration_id, root / migration_id)
    run.directory.mkdir(mode=0o700)
    run.results_path.mkdir()
    run.client_home.mkdir()
    inputs = RunInputs(
        migration_id=migration_id,
        kind=kind,
        source_profile=source_profile,
        destination_profile=destination_profile,
        source_server=source_server,
        destination_server=destination_server,
        workspace_mappings=workspace_mappings,
        product_batch_size=product_batch_size,
        result_batch_size=result_batch_size,
        created_at=datetime.now(timezone.utc),
    )
    run.write_inputs(inputs)
    return run


def open_migration_run(migration_id: str, root: Optional[Path] = None) -> MigrationRun:
    """Open an existing migration, validating its inputs and rejecting diffs."""
    _validate_created_migration_id(migration_id)
    run = MigrationRun(migration_id, (root or get_migration_root()) / migration_id)
    if not run.metadata_path.is_file():
        raise ValueError(f"Migration '{migration_id}' was not found")
    if run.inputs.kind == "diff":
        raise ValueError(
            f"'{migration_id}' is a diff, not a migration. "
            "Start a migration with 'slcli migrate run' or 'slcli migrate plan'."
        )
    return run
