"""Prefect-backed file transfer task tests using in-memory file clients."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Mapping, Sequence
from uuid import uuid4

import pytest
from prefect import flow
from prefect.events.worker import EventsWorker
from prefect.settings import (
    PREFECT_API_URL,
    PREFECT_HOME,
    PREFECT_LOGGING_TO_API_ENABLED,
    temporary_settings,
)

from slcli.migration.connection import MigrationConnection
from slcli.migration.files.client import FileContent, SourceFile
from slcli.migration.files.models import DiscoveredFile, FileDiscovery, FileFailure, FileTransfer
from slcli.migration.files.transfer_task import transfer_files_task
from slcli.migration.flows.service import migration_task_runner
from slcli.migration.workspaces import MappedWorkspace, WorkspaceMapping

pytestmark = pytest.mark.e2e_migration

MAPPING = WorkspaceMapping(
    workspaces=(
        MappedWorkspace(
            source_name="Lab", source_id="s-l", destination_name="Shared", destination_id="sh-id"
        ),
    )
)


class FakeFiles:
    """Record uploads and fail downloads for the bad file."""

    def __init__(self) -> None:
        """Start with no uploads."""
        self.uploads: list[str] = []

    @contextmanager
    def download_file(self, file_id: str) -> Iterator[FileContent]:
        """Provide file contents, except for the failing source file."""
        if file_id == "bad":
            raise RuntimeError("download failed")
        yield FileContent(chunks=[file_id.encode()], length=len(file_id))

    def query_files_by_ids(self, ids: Sequence[str]) -> list[SourceFile]:
        """No files have been uploaded before this transfer."""
        return []

    def upload_file(
        self,
        file_id: str,
        workspace_id: str,
        filename: str,
        properties: Mapping[str, Any],
        content: FileContent,
    ) -> str:
        """Record the intended ID and simulate a successful upload."""
        self.uploads.append(file_id)
        return file_id


@pytest.fixture
def task_files(monkeypatch: pytest.MonkeyPatch) -> FakeFiles:
    """Replace source and destination connections with in-memory clients."""
    files = FakeFiles()
    monkeypatch.setattr(
        "slcli.migration.files.transfer_task.resolve_migration_connection",
        lambda profile: MigrationConnection(profile, f"https://{profile}", {}),
    )
    monkeypatch.setattr(
        "slcli.migration.files.transfer_task.FilesClient", lambda _connection: files
    )
    return files


def _run_transfer(
    files: tuple[str, ...], migration_id: str, api_url: str, tmp_path: Path
) -> FileTransfer:
    discovery = FileDiscovery(
        workspaces=("Lab",),
        files=tuple(DiscoveredFile(id=file_id, workspace="Lab") for file_id in files),
        source_to_destination_id_map={file_id: f"new-{file_id}" for file_id in files},
    )

    @flow(task_runner=migration_task_runner())
    def transfer_flow() -> FileTransfer:
        return transfer_files_task.fn(migration_id, "source", "destination", discovery, MAPPING)

    with temporary_settings(
        updates={
            PREFECT_API_URL: api_url,
            PREFECT_HOME: tmp_path,
            PREFECT_LOGGING_TO_API_ENABLED: False,
            "results.local_storage_path": tmp_path / "results",
        }
    ):
        try:
            return transfer_flow()
        finally:
            EventsWorker.drain_all()


def test_task_returns_failed_files_with_transferred_ones(
    task_files: FakeFiles, test_prefect_server: str, tmp_path: Path
) -> None:
    """A file that fails is recorded without stopping the rest of its batch."""
    transfer = _run_transfer(("bad", "good"), uuid4().hex, test_prefect_server, tmp_path)

    assert (transfer, task_files.uploads) == (
        FileTransfer(
            transferred=1,
            failures=(FileFailure(id="bad", workspace="Lab", error_type="RuntimeError"),),
        ),
        ["new-good"],
    )
