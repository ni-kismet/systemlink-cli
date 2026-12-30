"""Tests for migration identity and run state."""

import json
import stat
import sys
import uuid
from pathlib import Path
from typing import Any, Dict

import pytest

from slcli.migration.assets.models import AssetDiscovery, DiscoveredAsset, UnmappedFileLink
from slcli.migration.feeds.models import DiscoveredFeed, DiscoveredPackage, FeedDiscovery
from slcli.migration.feeds.planning import plan_feeds
from slcli.migration.files.models import DiscoveredFile, FileDiscovery
from slcli.migration.schema import SCHEMA_VERSION
from slcli.migration.state import (
    STATE_DIR_ENV,
    MigrationDiscovery,
    MigrationPlan,
    create_migration_run,
    get_migration_root,
    open_migration_run,
)
from slcli.migration.testmonitor.models import TestMonitorDiscovery
from slcli.migration.workspaces import DiscoveredWorkspaces
from slcli.paths import get_state_dir
from tests.migration_servers import SERVERS


def test_new_run_persists_non_secret_versioned_metadata(tmp_path: Path) -> None:
    """Metadata holds identity and inputs only, never credentials."""
    run = create_migration_run("source", "destination", {"Lab": "Destination"}, tmp_path, **SERVERS)

    assert run.directory == tmp_path / run.migration_id
    assert run.results_path.is_dir()
    assert run.client_home.is_dir()
    assert not run.server_home.exists()
    metadata = json.loads(run.metadata_path.read_text(encoding="utf-8"))
    assert set(metadata) == {
        "schemaVersion",
        "migrationId",
        "kind",
        "cliVersion",
        "sourceProfile",
        "destinationProfile",
        "sourceServer",
        "destinationServer",
        "workspaceMappings",
        "productBatchSize",
        "resultBatchSize",
        "assetBatchSize",
        "createdAt",
    }
    assert metadata["schemaVersion"] == SCHEMA_VERSION
    assert metadata["migrationId"] == run.migration_id
    assert metadata["sourceProfile"] == "source"
    assert metadata["workspaceMappings"] == {"Lab": "Destination"}
    assert metadata["sourceServer"] == {"url": "https://source", "certificateSha256": None}


@pytest.mark.skipif(sys.platform == "win32", reason="Windows relies on per-user profile ACLs")
def test_run_directory_is_private_to_user(tmp_path: Path) -> None:
    """Only the invoking user can read migration state."""
    run = create_migration_run("source", "destination", None, tmp_path / "root", **SERVERS)

    for directory in (tmp_path / "root", run.directory):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700


def test_opens_existing_run(tmp_path: Path) -> None:
    """An existing run restores its persisted inputs."""
    created = create_migration_run(
        "source", "destination", {"Lab": "Destination"}, tmp_path, **SERVERS
    )

    run = open_migration_run(created.migration_id, tmp_path)

    assert run == created
    assert run.inputs.workspace_mappings == {"Lab": "Destination"}


def test_writing_inputs_updates_the_run_and_disk(tmp_path: Path) -> None:
    """Writing inputs updates the cache as well as their persisted value."""
    run = create_migration_run("source", "destination", None, tmp_path, **SERVERS)
    updated = run.inputs.model_copy(update={"workspace_mappings": {"Lab": "Destination"}})

    run.write_inputs(updated)

    assert run.inputs is updated
    assert open_migration_run(run.migration_id, tmp_path).inputs == updated


def test_failed_write_preserves_cached_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed atomic replacement must not make the run report an unpersisted update."""
    run = create_migration_run("source", "destination", None, tmp_path, **SERVERS)
    previous = run.inputs

    def fail_replace(path: Path, target: Path) -> Path:
        raise OSError("replacement failed")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(OSError, match="replacement failed"):
        run.write_inputs(previous.model_copy(update={"workspace_mappings": {"Lab": "Dest"}}))

    assert run.inputs is previous
    assert open_migration_run(run.migration_id, tmp_path).inputs == previous


def test_cannot_write_another_runs_inputs(tmp_path: Path) -> None:
    """Mismatched inputs cannot replace the run's cached or persisted state."""
    run = create_migration_run("source", "destination", None, tmp_path, **SERVERS)
    other = create_migration_run("source", "destination", None, tmp_path, **SERVERS)
    previous = run.inputs

    with pytest.raises(ValueError, match="different identity"):
        run.write_inputs(other.inputs)

    assert run.inputs is previous
    assert open_migration_run(run.migration_id, tmp_path).inputs == previous


def test_saved_plan_preserves_file_ids_and_cannot_be_used_by_another_run(tmp_path: Path) -> None:
    """Reopening a run keeps the planned file IDs and validates the run identity."""
    created = create_migration_run("source", "destination", None, tmp_path, **SERVERS)
    other = create_migration_run("source", "destination", None, tmp_path, **SERVERS)
    with pytest.raises(FileNotFoundError):
        created.read_plan()

    plan = MigrationPlan(
        migration_id=created.migration_id,
        discovery=MigrationDiscovery(
            workspaces=DiscoveredWorkspaces(),
            files=FileDiscovery(
                files=(DiscoveredFile(id="source-file", workspace="Lab"),),
                previously_migrated=(DiscoveredFile(id="migrated-file", workspace="Lab"),),
                source_to_destination_id_map={
                    "source-file": "ef" * 12,
                    "migrated-file": "ab" * 12,
                },
            ),
            test_monitor=TestMonitorDiscovery(),
            feeds=plan_feeds(
                FeedDiscovery(
                    feeds=(
                        DiscoveredFeed(
                            id="feed",
                            name=".NET packages",
                            platform="windows",
                            source_workspace="Lab",
                            destination_workspace="Lab",
                            packages=(
                                DiscoveredPackage(id="pkg", file_name="a.nipkg", size_bytes=3),
                            ),
                            decision="include",
                        ),
                    ),
                    out_of_scope_count=2,
                )
            ),
            assets=AssetDiscovery(),
        ),
    )
    created.write_plan(plan)
    reopened = open_migration_run(created.migration_id, tmp_path)
    assert reopened.read_plan() == plan
    assert reopened.read_plan().discovery.feeds.feeds[0].destination_name == "NET packages"

    with pytest.raises(ValueError, match="different migration"):
        other.write_plan(plan)
    assert not other.plan_path.exists()
    other.plan_path.write_bytes(created.plan_path.read_bytes())
    with pytest.raises(ValueError, match="different migration"):
        other.read_plan()


def _plan_with(asset: DiscoveredAsset) -> MigrationPlan:
    return MigrationPlan(
        migration_id=str(uuid.uuid4()),
        discovery=MigrationDiscovery(
            workspaces=DiscoveredWorkspaces(),
            files=FileDiscovery(
                files=(DiscoveredFile(id="mapped", workspace="Lab"),),
                source_to_destination_id_map={"mapped": "ef" * 12},
            ),
            test_monitor=TestMonitorDiscovery(),
            feeds=FeedDiscovery(),
            assets=AssetDiscovery(assets=(asset,)),
        ),
    )


def _included(**changes: Any) -> DiscoveredAsset:
    fields: Dict[str, Any] = {
        "id": "asset",
        "workspace": "Lab",
        "decision": "include",
        "destination_workspace": "Lab",
    }
    return DiscoveredAsset(**{**fields, **changes})


def test_plan_accepts_planned_assets() -> None:
    """Excluded assets, and included assets with mapped or unmapped file links, are valid."""
    unmapped = UnmappedFileLink(file_id="other", cause="workspace-not-selected")
    _plan_with(DiscoveredAsset(id="asset", workspace="Lab", decision="exclude"))
    _plan_with(_included(file_ids=("mapped", "other"), unmapped_file_links=(unmapped,)))


@pytest.mark.parametrize(
    ("asset", "message"),
    [
        (DiscoveredAsset(id="asset", workspace="Lab"), "Asset asset is not planned"),
        (_included(destination_workspace=None), "has no destination workspace"),
        (_included(file_ids=("other",)), "links a file that is not in the plan"),
    ],
)
def test_plan_rejects_inconsistent_assets(asset: DiscoveredAsset, message: str) -> None:
    """A plan cannot be loaded when an asset's decision does not match the rest of the plan."""
    with pytest.raises(ValueError, match=message):
        _plan_with(asset)


def test_rejects_unknown_migration_id(tmp_path: Path) -> None:
    """An ID without a run directory is reported as not found."""
    with pytest.raises(ValueError, match="was not found"):
        open_migration_run(str(uuid.uuid4()), tmp_path)


@pytest.mark.parametrize(
    "migration_id",
    [
        "../outside",
        "/absolute/path",
        "no-such-run",
        str(uuid.uuid4()).upper(),
        str(uuid.uuid1()),
    ],
)
def test_rejects_ids_not_created_by_create_migration_run(migration_id: str, tmp_path: Path) -> None:
    """Only canonical UUIDv4 IDs emitted for migration runs can become paths."""
    with pytest.raises(ValueError, match="Migration ID .* is invalid"):
        open_migration_run(migration_id, tmp_path)


def test_rejects_metadata_for_another_run(tmp_path: Path) -> None:
    """A run directory cannot impersonate another migration."""
    created = create_migration_run("source", "destination", None, tmp_path, **SERVERS)
    metadata = json.loads(created.metadata_path.read_text(encoding="utf-8"))
    metadata["migrationId"] = str(uuid.uuid4())
    created.metadata_path.write_text(json.dumps(metadata), encoding="utf-8")

    with pytest.raises(ValueError, match="different identity"):
        open_migration_run(created.migration_id, tmp_path)


def test_rejects_metadata_from_another_schema_version(tmp_path: Path) -> None:
    """Runs written by an incompatible CLI fail clearly instead of loading partially."""
    created = create_migration_run("source", "destination", None, tmp_path, **SERVERS)
    metadata = json.loads(created.metadata_path.read_text(encoding="utf-8"))
    metadata["schemaVersion"] = SCHEMA_VERSION + 1
    created.metadata_path.write_text(json.dumps(metadata), encoding="utf-8")

    with pytest.raises(ValueError, match="unsupported schema version"):
        open_migration_run(created.migration_id, tmp_path)


def test_migration_root_defaults_to_user_state_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    """Runs live under the OS-standard slcli state directory unless overridden."""
    monkeypatch.delenv(STATE_DIR_ENV, raising=False)
    assert get_migration_root() == get_state_dir() / "migrations"

    monkeypatch.setenv(STATE_DIR_ENV, "/custom/root")
    assert get_migration_root() == Path("/custom/root")
