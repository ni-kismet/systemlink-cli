"""Prefect-backed file transfer task tests using in-memory file clients."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Mapping, Sequence
from uuid import uuid4

import click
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
from slcli.migration.files.client import FileContent
from slcli.migration.files.models import DiscoveredFile, FileDiscovery, FileTransfer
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

    def query_existing_ids(self, ids: Sequence[str]) -> set[str]:
        """No files have been uploaded before this transfer."""
        return set()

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


def test_task_raises_when_any_file_fails_so_resume_retries(
    task_files: FakeFiles, test_prefect_server: str, tmp_path: Path
) -> None:
    """Failed files fail the task, which leaves its batch uncached for a resumed run."""
    migration_id = uuid4().hex
    with pytest.raises(click.ClickException, match="1 of 2 files failed") as raised:
        _run_transfer(("bad", "good"), migration_id, test_prefect_server, tmp_path)

    assert f"--migration-id {migration_id}" in raised.value.message
    assert task_files.uploads == ["new-good"]


def test_task_returns_transfer_when_every_file_succeeds(
    task_files: FakeFiles, test_prefect_server: str, tmp_path: Path
) -> None:
    """A completed file batch returns its transfer result."""
    transfer = _run_transfer(("good",), uuid4().hex, test_prefect_server, tmp_path)

    assert transfer == FileTransfer(transferred=1)
