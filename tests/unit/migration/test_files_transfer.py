"""Tests for transferring discovered files to destination workspaces."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

import pytest
from prefect import flow
from prefect.settings import temporary_settings
from prefect.testing.utilities import prefect_test_harness

from slcli.migration.annotations import MIGRATION_ID, SOURCE_HOSTNAME, SOURCE_ID
from slcli.migration.connection import MigrationConnection
from slcli.migration.files.client import FileContent, SourceFile
from slcli.migration.files.models import DiscoveredFile, FileDiscovery, FileFailure, FileTransfer
from slcli.migration.files.reconciliation import FileReconciliation, reconcile_files
from slcli.migration.files.transfer import (
    MIGRATED_SOURCE_ID,
    split_into_batches,
    transfer_batch,
)
from slcli.migration.files.transfer_task import (
    transfer_file_batch_task,
    transfer_files_task,
)
from slcli.migration.workspaces import MappedWorkspace, WorkspaceMapping

MAPPING = WorkspaceMapping(
    workspaces=(
        MappedWorkspace(
            source_name="Default", source_id="s-d", destination_name="D", destination_id="d-id"
        ),
        MappedWorkspace(
            source_name="Lab", source_id="s-l", destination_name="Shared", destination_id="sh-id"
        ),
        MappedWorkspace(
            source_name="Other", source_id="s-o", destination_name="Shared", destination_id="sh-id"
        ),
    )
)
MIGRATION = "00000000-0000-4000-8000-000000000001"
SOURCE = "source.example"


def _transfer(
    files: "FakeFiles", batch: List[DiscoveredFile], id_map: Mapping[str, str]
) -> FileTransfer:
    return transfer_batch(
        files,
        files,
        batch,
        id_map,
        MAPPING,
        MIGRATION,
        SOURCE,
    )


def _discovery(*files: DiscoveredFile) -> FileDiscovery:
    return FileDiscovery(
        workspaces=("Default", "Lab", "Other"),
        files=files,
        source_to_destination_id_map={file.id: f"new-{file.id}" for file in files},
    )


class FakeFiles:
    """Source downloads and destination queries/uploads, recorded in memory."""

    def __init__(
        self,
        existing: Optional[Dict[str, Dict[str, Dict[str, Any]]]] = None,
        download_failures: Optional[Dict[str, int]] = None,
        assigned_ids: Optional[Dict[str, str]] = None,
        upload_failures: int = 0,
        lose_upload_response: bool = False,
    ) -> None:
        """Arrange the destination and the faults to inject.

        Args:
            existing: Destination file properties by file ID, per destination workspace.
            download_failures: Number of times each source file fails to download.
            assigned_ids: IDs the destination assigns instead of the requested ones.
            upload_failures: Upload attempts to reject before writing.
            lose_upload_response: Whether to raise after persisting an upload.
        """
        self.existing = existing or {}
        self.download_failures = download_failures or {}
        self.assigned_ids = assigned_ids or {}
        self.upload_failures = upload_failures
        self.lose_upload_response = lose_upload_response
        self.downloads: List[str] = []
        self.uploads: List[Dict[str, Any]] = []

    @contextmanager
    def download_file(self, file_id: str) -> Iterator[FileContent]:
        self.downloads.append(file_id)
        if self.download_failures.get(file_id, 0) > 0:
            self.download_failures[file_id] -= 1
            raise RuntimeError("download failed")
        yield FileContent(chunks=[file_id.encode()], length=len(file_id))

    def query_files_by_ids(self, ids: Sequence[str]) -> List[SourceFile]:
        return [
            SourceFile(id=file_id, workspace=workspace, properties=properties)
            for workspace, files in self.existing.items()
            for file_id, properties in files.items()
            if file_id in ids
        ]

    def upload_file(
        self,
        file_id: str,
        workspace_id: str,
        filename: str,
        properties: Mapping[str, Any],
        content: FileContent,
    ) -> str:
        self.uploads.append(
            {
                "id": file_id,
                "workspace": workspace_id,
                "filename": filename,
                "properties": dict(properties),
                "data": b"".join(content.chunks),
            }
        )
        if self.upload_failures:
            self.upload_failures -= 1
            raise RuntimeError("upload failed")
        actual_id = self.assigned_ids.get(file_id, file_id)
        self.existing.setdefault(workspace_id, {})[actual_id] = dict(properties)
        if self.lose_upload_response:
            raise RuntimeError("response lost")
        return actual_id


def test_batch_uploads_files_under_intended_ids() -> None:
    """Each file keeps its bytes and properties under its pre-allocated destination ID."""
    files = FakeFiles()
    batch = [DiscoveredFile(id="f1", workspace="Lab", name="a.txt", properties={"Name": "a.txt"})]

    transfer = _transfer(files, batch, {"f1": "new-f1"})

    assert transfer == FileTransfer(transferred=1)
    assert files.uploads == [
        {
            "id": "new-f1",
            "workspace": "sh-id",
            "filename": "a.txt",
            "properties": {
                "Name": "a.txt",
                MIGRATED_SOURCE_ID: "f1",
                SOURCE_ID: "f1",
                SOURCE_HOSTNAME: SOURCE,
                MIGRATION_ID: MIGRATION,
            },
            "data": b"f1",
        }
    ]


def test_unowned_intended_id_is_reported_as_a_conflict() -> None:
    """A pre-allocated ID owned by another resource is not silently accepted."""
    files = FakeFiles(existing={"sh-id": {"new-f1": {"Name": "renamed.txt"}}})
    batch = [DiscoveredFile(id="f1", workspace="Lab"), DiscoveredFile(id="f2", workspace="Lab")]

    id_map = {"f1": "new-f1", "f2": "new-f2"}
    reconciliation = reconcile_files(files, batch, id_map, MAPPING, MIGRATION, SOURCE)

    assert reconciliation == FileReconciliation(
        pending=(DiscoveredFile(id="f2", workspace="Lab"),),
        accepted=0,
        failures=(FileFailure(id="f1", workspace="Lab", error_type="DestinationIdConflict"),),
    )


def test_reconciliation_accepts_same_migration_file() -> None:
    properties = {
        SOURCE_ID: "f1",
        SOURCE_HOSTNAME: SOURCE,
        MIGRATION_ID: MIGRATION,
    }
    files = FakeFiles(existing={"sh-id": {"new-f1": properties}})
    batch = [DiscoveredFile(id="f1", workspace="Lab")]

    reconciliation = reconcile_files(files, batch, {"f1": "new-f1"}, MAPPING, MIGRATION, SOURCE)

    assert reconciliation == FileReconciliation(pending=(), accepted=1, failures=())


def test_batch_routes_each_file_to_its_own_destination_workspace() -> None:
    """A batch may mix source workspaces, and each file uploads to its own mapped destination."""
    files = FakeFiles()
    batch = [DiscoveredFile(id="f1", workspace="Lab"), DiscoveredFile(id="f2", workspace="Default")]

    transfer = _transfer(files, batch, {"f1": "new-f1", "f2": "new-f2"})

    assert transfer == FileTransfer(transferred=2)
    assert {upload["id"]: upload["workspace"] for upload in files.uploads} == {
        "new-f1": "sh-id",
        "new-f2": "d-id",
    }


def test_batches_split_by_bytes_regardless_of_workspace() -> None:
    """Batches stay under the byte limit, and a batch may hold files from several workspaces."""
    discovery = _discovery(
        DiscoveredFile(id="a", workspace="Lab", size_bytes=60),
        DiscoveredFile(id="b", workspace="Lab", size_bytes=30),
        DiscoveredFile(id="c", workspace="Default", size_bytes=30),
        DiscoveredFile(id="d", workspace="Lab", size_bytes=30),
    )

    batches = split_into_batches(discovery, max_bytes=100)

    assert [[file.id for file in batch] for batch in batches] == [["a", "b"], ["c", "d"]]


def test_oversized_file_forms_its_own_batch() -> None:
    discovery = _discovery(
        DiscoveredFile(id="big", workspace="Lab", size_bytes=500),
        DiscoveredFile(id="small", workspace="Lab", size_bytes=10),
    )

    batches = split_into_batches(discovery, max_bytes=100)

    assert [[file.id for file in batch] for batch in batches] == [["big"], ["small"]]


def test_failed_transfer_is_retried_once() -> None:
    """A transient download failure is retried and the file still transfers."""
    files = FakeFiles(download_failures={"f1": 1})
    batch = [DiscoveredFile(id="f1", workspace="Lab")]

    transfer = _transfer(files, batch, {"f1": "new-f1"})

    assert transfer == FileTransfer(transferred=1)
    assert files.downloads == ["f1", "f1"]


def test_retry_recovers_successful_upload_with_lost_response() -> None:
    """A lost response is reconciled by checking the intended ID, without a second upload."""
    files = FakeFiles(lose_upload_response=True)
    batch = [DiscoveredFile(id="f1", workspace="Lab")]

    transfer = _transfer(files, batch, {"f1": "new-f1"})

    assert transfer == FileTransfer(transferred=1)
    assert [upload["id"] for upload in files.uploads] == ["new-f1"]
    assert files.downloads == ["f1"]


def test_failed_upload_reopens_download_for_retry() -> None:
    """A failed streamed upload gets fresh bytes on its second attempt."""
    files = FakeFiles(upload_failures=1)
    batch = [DiscoveredFile(id="f1", workspace="Lab")]

    transfer = _transfer(files, batch, {"f1": "new-f1"})

    assert transfer == FileTransfer(transferred=1)
    assert files.downloads == ["f1", "f1"]
    assert [upload["data"] for upload in files.uploads] == [b"f1", b"f1"]


def test_server_assigned_different_id_fails_the_file() -> None:
    """A destination that ignores the requested ID cannot be matched later, so it is a failure."""
    files = FakeFiles(assigned_ids={"new-f1": "server-id"})
    batch = [DiscoveredFile(id="f1", workspace="Lab")]

    transfer = _transfer(files, batch, {"f1": "new-f1"})

    assert transfer == FileTransfer(
        failures=(FileFailure(id="f1", workspace="Lab", error_type="ValueError"),)
    )
    assert [upload["id"] for upload in files.uploads] == ["new-f1"]


def test_failed_file_is_isolated_from_the_others() -> None:
    """A file failing both attempts is recorded while the remaining files still transfer."""
    files = FakeFiles(download_failures={"f1": 2})
    batch = [DiscoveredFile(id="f1", workspace="Lab"), DiscoveredFile(id="f2", workspace="Lab")]

    transfer = _transfer(files, batch, {"f1": "new-f1", "f2": "new-f2"})

    assert transfer == FileTransfer(
        transferred=1,
        failures=(FileFailure(id="f1", workspace="Lab", error_type="RuntimeError"),),
    )
    assert files.downloads == ["f1", "f1", "f2"]
    assert [upload["id"] for upload in files.uploads] == ["new-f2"]


@pytest.fixture
def task_files(monkeypatch: pytest.MonkeyPatch) -> FakeFiles:
    files = FakeFiles()
    monkeypatch.setattr(
        "slcli.migration.files.transfer_task.resolve_migration_connection",
        lambda profile: MigrationConnection(
            profile,
            f"https://{SOURCE if profile == 'source' else profile}",
            {},
            readonly=profile == "readonly",
        ),
    )
    monkeypatch.setattr(
        "slcli.migration.files.transfer_task.FilesClient", lambda _connection: files
    )
    return files


def test_batch_task_merges_accepted_files_with_transfers(task_files: FakeFiles) -> None:
    """Reconcile first, then transfer only pending files and return both outcomes."""
    task_files.existing = {
        "sh-id": {"new-f1": {SOURCE_ID: "f1", SOURCE_HOSTNAME: SOURCE, MIGRATION_ID: MIGRATION}}
    }
    result = transfer_file_batch_task.fn(
        MIGRATION,
        "source",
        "destination",
        MAPPING,
        0,
        [DiscoveredFile(id="f1", workspace="Lab"), DiscoveredFile(id="f2", workspace="Lab")],
        {"f1": "new-f1", "f2": "new-f2"},
    )

    assert result == FileTransfer(transferred=1, already_present=1)
    assert task_files.downloads == ["f2"]


def test_batch_task_preserves_reconciliation_and_transfer_failures(task_files: FakeFiles) -> None:
    """A conflicting ID is never uploaded, and does not hide a pending upload failure."""
    task_files.existing = {"sh-id": {"new-f1": {}}}
    task_files.download_failures = {"bad": 2}
    result = transfer_file_batch_task.fn(
        MIGRATION,
        "source",
        "destination",
        MAPPING,
        0,
        [DiscoveredFile(id="f1", workspace="Lab"), DiscoveredFile(id="bad", workspace="Lab")],
        {"f1": "new-f1", "bad": "new-bad"},
    )

    assert result == FileTransfer(
        failures=(
            FileFailure(id="f1", workspace="Lab", error_type="DestinationIdConflict"),
            FileFailure(id="bad", workspace="Lab", error_type="RuntimeError"),
        )
    )
    assert task_files.downloads == ["bad", "bad"]
    assert task_files.uploads == []


@pytest.fixture
def file_batch_cache(tmp_path: Path) -> Iterator[None]:
    """Keep actual Prefect cache behavior isolated from other tests and saved runs."""
    with (
        prefect_test_harness(),
        temporary_settings(updates={"results.local_storage_path": str(tmp_path / "results")}),
    ):
        yield


@flow
def _run_file_transfer(discovery: FileDiscovery) -> FileTransfer:
    """Run the real service and its mapped batches under a flow's task runner."""
    return transfer_files_task(MIGRATION, "source", "destination", discovery, MAPPING)


def test_partial_file_batches_are_reported_and_reused_on_resume(
    task_files: FakeFiles, file_batch_cache: None
) -> None:
    """An exhausted file error permits other transfers and is not retried on resume."""
    task_files.download_failures = {"bad": 2}
    discovery = _discovery(
        DiscoveredFile(id="bad", workspace="Lab"), DiscoveredFile(id="good", workspace="Lab")
    )

    first = _run_file_transfer(discovery)
    resumed = _run_file_transfer(discovery)

    expected = FileTransfer(
        transferred=1,
        failures=(FileFailure(id="bad", workspace="Lab", error_type="RuntimeError"),),
    )
    assert [first, resumed] == [expected, expected]
    assert task_files.downloads == ["bad", "bad", "good"]
    assert [upload["id"] for upload in task_files.uploads] == ["new-good"]


def test_task_rejects_readonly_destination_before_transferring(task_files: FakeFiles) -> None:
    discovery = _discovery(DiscoveredFile(id="good", workspace="Lab"))

    with pytest.raises(ValueError, match="profile 'readonly' is in readonly mode"):
        transfer_files_task.fn("run-id", "source", "readonly", discovery, MAPPING)

    assert task_files.downloads == []
    assert task_files.uploads == []


def test_task_allows_readonly_destination_without_files(task_files: FakeFiles) -> None:
    """A readonly destination is only a problem when there is something to upload."""
    assert transfer_files_task.fn("run-id", "source", "readonly", _discovery(), MAPPING) == (
        FileTransfer()
    )
