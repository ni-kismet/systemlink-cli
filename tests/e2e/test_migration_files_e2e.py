"""SLS-to-SLE file migration tests using fixture-owned files only."""

import json
import re
import secrets
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, NamedTuple, Optional, Sequence
from urllib.parse import quote, urlparse

import pytest
from click.testing import CliRunner

from slcli.main import cli
from slcli.migration.annotations import (
    COMPLETE,
    MIGRATION_ID,
    SOURCE_HOSTNAME,
    SOURCE_ID,
    STATUS,
)
from slcli.migration.connection import MigrationConnection
from slcli.migration.files import planning as file_planning
from slcli.migration.files.client import FilesClient, SourceFile
from slcli.migration.files.models import DiscoveredFile, FileTransfer
from slcli.migration.files.reconciliation import FileReconciliation, reconcile_files
from slcli.migration.files.transfer import transfer_batch
from slcli.migration.flows import discover as discovery_flow
from slcli.migration.state import STATE_DIR_ENV, open_migration_run
from slcli.migration.testmonitor.client import TestMonitorClient
from slcli.migration.users.models import UserMigrationSelections
from slcli.migration.workspaces import MappedWorkspace, WorkspaceMapping
from tests.e2e.migration_endpoints import (
    MigrationEndpoints,
    get_or_create_workspace,
    resolve_endpoints,
)
from tests.e2e.owned_resource_helpers import OWNER_PROPERTY
from tests.e2e.testmonitor_fixture import owned_test_monitor_resources
from tests.e2e.workspaces import E2EWorkspace
from tests.replay.server import Deck

pytestmark = [pytest.mark.e2e_migration, pytest.mark.file]

SOURCE_WORKSPACE = E2EWorkspace.FILES_SOURCE.value
DESTINATION_WORKSPACE = E2EWorkspace.DESTINATION.value
FILE_OWNER = "migration-files"


class TestContext(NamedTuple):
    """Test context for file migration."""

    endpoints: MigrationEndpoints
    source: FilesClient
    destination: FilesClient
    source_workspace: str
    owner: str
    properties: dict[str, str]
    file: SourceFile
    file_data: bytes


class TestFileMigration:
    """Test file transfer and result references against migration endpoints."""

    @pytest.fixture(scope="class", autouse=True)
    @classmethod
    def recorded_destination_file_ids(
        cls, replay_decks: Dict[str, Deck]
    ) -> Generator[None, None, None]:
        """Reuse migration-allocated file IDs only when recording/replaying a destination."""
        deck = replay_decks.get("destination")
        if deck is None:
            yield
            return
        generate = file_planning._new_id

        def recorded_id(taken: set[str]) -> str:
            file_id = deck.generated("migrationFileId", lambda: generate(taken))
            taken.add(file_id)
            return file_id

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(file_planning, "_new_id", recorded_id)
            yield

    @pytest.fixture(scope="class")
    @classmethod
    def unique_id(cls, replay_decks: Dict[str, Deck]) -> str:
        """Return a fresh source fixture identifier, or the recorded one on replay."""
        source_deck = replay_decks.get("source")
        return (
            source_deck.generated("fileUniqueId", lambda: uuid.uuid4().hex)
            if source_deck
            else uuid.uuid4().hex
        )

    @pytest.fixture
    def destination_file_id(self, replay_decks: Dict[str, Deck]) -> str:
        """Return a fresh destination file ID, or the recorded one on replay."""
        destination_deck = replay_decks.get("destination")
        return (
            destination_deck.generated("fileId", lambda: secrets.token_hex(12))
            if destination_deck
            else secrets.token_hex(12)
        )

    @pytest.fixture(scope="class")
    @classmethod
    def file_context(cls, unique_id: str) -> Generator[TestContext, None, None]:
        """Seed one source file for both tests and remove it afterward."""
        context = _setup(unique_id)
        try:
            yield context
        finally:
            _cleanup_files(context.endpoints.source, context.source_workspace, context.owner)

    @pytest.fixture
    def file_mapping(self, file_context: TestContext) -> WorkspaceMapping:
        """Map the fixture's source workspace to the test-owned destination."""
        return WorkspaceMapping(
            workspaces=(
                MappedWorkspace(
                    source_name=SOURCE_WORKSPACE,
                    source_id=file_context.source_workspace,
                    destination_name=DESTINATION_WORKSPACE,
                    destination_id=file_context.endpoints.destination_workspace_id,
                ),
            )
        )

    def test_file_transfer(
        self,
        file_context: TestContext,
        destination_file_id: str,
        file_mapping: WorkspaceMapping,
    ) -> None:
        """Verify upload and resume avoid re-uploading a file."""
        (
            endpoints,
            source,
            destination,
            source_workspace,
            owner,
            properties,
            file,
            file_data,
        ) = file_context
        migration_id = str(uuid.uuid4())
        source_hostname = urlparse(endpoints.source.base_url).hostname or endpoints.source.base_url
        with _owned_destination_files(file_context):
            batch = (
                DiscoveredFile(
                    id=file.id,
                    workspace=SOURCE_WORKSPACE,
                    name=file.name,
                    size_bytes=file.size_bytes,
                    properties=file.properties,
                ),
            )
            id_map = {file.id: destination_file_id}
            destination_workspace = endpoints.destination_workspace_id
            reconciliation = reconcile_files(destination, batch, id_map, migration_id)
            assert reconciliation == FileReconciliation(to_migrate=batch)
            result = transfer_batch(
                source,
                destination,
                reconciliation.to_migrate,
                id_map,
                file_mapping,
                migration_id,
                source_hostname,
            )
            assert result == FileTransfer(transferred=1)
            _validate_upload(
                destination,
                destination_workspace,
                owner,
                destination_file_id,
                file.id,
                file_data,
                properties,
                source_hostname,
                migration_id,
            )

            reconciliation = reconcile_files(destination, batch, id_map, migration_id)
            assert reconciliation == FileReconciliation(to_migrate=(), already_migrated=batch)
            resumed = transfer_batch(
                source,
                destination,
                reconciliation.to_migrate,
                id_map,
                file_mapping,
                migration_id,
                source_hostname,
            )
            assert resumed == FileTransfer()
            assert [
                item.id for item in _query_owned_files(destination, destination_workspace, owner)
            ] == [destination_file_id]

    def test_migration_preserves_result_file_reference(
        self,
        file_context: TestContext,
        unique_id: str,
        test_prefect_server: str,
        tmp_path: Path,
    ) -> None:
        """Migrate a file and verify its result references the uploaded destination file."""
        (
            endpoints,
            source,
            destination,
            source_workspace,
            owner,
            properties,
            file,
            file_data,
        ) = file_context
        part = f"migration-e2e-file-{unique_id}"
        with (
            _owned_destination_files(file_context),
            owned_test_monitor_resources(
                endpoints, {SOURCE_WORKSPACE: source_workspace}, owner=owner
            ) as (source_monitor, _),
        ):
            source_files = list(source.query_files(source_workspace))
            assert [item.id for item in source_files] == [file.id]
            source_monitor.create_products([{"name": part, "partNumber": part}], SOURCE_WORKSPACE)
            [source_result_id] = source_monitor.create_results(
                [
                    {
                        "programName": part,
                        "partNumber": part,
                        "status": {"statusType": "PASSED", "statusName": "Passed"},
                        "fileIds": [file.id],
                    }
                ],
                SOURCE_WORKSPACE,
            )
            source_records = list(
                TestMonitorClient(endpoints.source).query_records(
                    "results", "id == @0", [source_result_id]
                )
            )
            assert [record.get("fileIds") for record in source_records] == [[file.id]]

            # Keep migration state out of the user's saved runs.
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(
                    "slcli.migration.flows.migrate.select_users_task",
                    lambda *_args: UserMigrationSelections(users=[]),
                )
                result = CliRunner().invoke(
                    cli,
                    [
                        "migrate",
                        "run",
                        "--source-profile",
                        endpoints.source.profile_name,
                        "--destination-profile",
                        endpoints.destination.profile_name,
                        "--workspace-mappings",
                        f"{SOURCE_WORKSPACE}:{DESTINATION_WORKSPACE}",
                        "--prefect-api-url",
                        test_prefect_server,
                    ],
                    env={STATE_DIR_ENV: str(tmp_path)},
                )
            assert result.exit_code == 0, result.output
            migration_id = re.search(r"^Migration ID: (\S+)$", result.output, re.MULTILINE)
            assert migration_id, result.output
            discovery = open_migration_run(migration_id.group(1), tmp_path).read_plan().discovery
            [uploaded] = _query_owned_files(destination, endpoints.destination_workspace_id, owner)
            assert uploaded.id != file.id
            _validate_upload(
                destination,
                endpoints.destination_workspace_id,
                owner,
                uploaded.id,
                file.id,
                file_data,
                properties,
                source_hostname=(
                    urlparse(endpoints.source.base_url).hostname or endpoints.source.base_url
                ),
            )
            results = list(
                TestMonitorClient(endpoints.destination).query_records(
                    "results", "workspace == @0", [endpoints.destination_workspace_id]
                )
            )
            matching = [
                item for item in results if item["properties"].get(SOURCE_ID) == source_result_id
            ]
            assert [(item["properties"][STATUS], item.get("fileIds")) for item in matching] == [
                (COMPLETE, [uploaded.id])
            ]
            files_before = _query_owned_files(
                destination, endpoints.destination_workspace_id, owner
            )

            with pytest.MonkeyPatch.context() as patch:
                patch.setenv(STATE_DIR_ENV, str(tmp_path))
                patch.setattr(
                    discovery_flow,
                    "report_missing_permissions_and_prompt_to_continue",
                    lambda *_args: None,
                )
                patch.setattr(
                    discovery_flow, "discover_workspaces_task", lambda *_args: discovery.workspaces
                )
                patch.setattr(
                    discovery_flow.discover_files_task, "fn", lambda *_args: discovery.files
                )
                patch.setattr(
                    discovery_flow.discover_test_monitor_task,
                    "fn",
                    lambda *_args: discovery.test_monitor,
                )
                patch.setattr(
                    discovery_flow.discover_assets_task, "fn", lambda *_args: discovery.assets
                )
                patch.setattr(
                    discovery_flow.discover_feeds_task, "fn", lambda *_args: discovery.feeds
                )
                patch.setattr(
                    "slcli.migration.flows.migrate.select_users_task",
                    lambda *_args: UserMigrationSelections(users=[]),
                )
                # The first run already exercised the authorization preflight.
                for module in ("slcli.migration.orchestration", "slcli.migration.flows.migrate"):
                    patch.setattr(
                        f"{module}.report_missing_permissions_and_prompt_to_continue",
                        lambda *_args, **_kwargs: None,
                    )
                plan = CliRunner().invoke(
                    cli,
                    [
                        "migrate",
                        "plan",
                        "--source-profile",
                        endpoints.source.profile_name,
                        "--destination-profile",
                        endpoints.destination.profile_name,
                        "--workspace-mappings",
                        f"{SOURCE_WORKSPACE}:{DESTINATION_WORKSPACE}",
                        "--prefect-api-url",
                        test_prefect_server,
                    ],
                    env={STATE_DIR_ENV: str(tmp_path)},
                )
                assert plan.exit_code == 0, plan.output
                match = re.search(r"^Migration ID: (\S+)$", plan.output, re.MULTILINE)
                assert match, plan.output
                reapply = CliRunner().invoke(
                    cli,
                    [
                        "migrate",
                        "apply",
                        "--migration-id",
                        match.group(1),
                        "--prefect-api-url",
                        test_prefect_server,
                    ],
                    env={STATE_DIR_ENV: str(tmp_path)},
                )

            assert reapply.exit_code == 0, reapply.output
            assert (
                _query_owned_files(destination, endpoints.destination_workspace_id, owner)
                == files_before
            )
            results_after_reapply = list(
                TestMonitorClient(endpoints.destination).query_records(
                    "results", "workspace == @0", [endpoints.destination_workspace_id]
                )
            )
            assert [
                item
                for item in results_after_reapply
                if item["properties"].get(SOURCE_ID) == source_result_id
            ] == matching


def _setup(unique_id: str) -> TestContext:
    endpoints = resolve_endpoints()
    if endpoints.source.readonly or endpoints.destination.readonly:
        pytest.skip("File migration E2E requires writable source and destination profiles")
    source_workspace = get_or_create_workspace(endpoints.source, E2EWorkspace.FILES_SOURCE)
    source = FilesClient(endpoints.source)
    owner = FILE_OWNER
    _cleanup_files(endpoints.source, source_workspace, owner)
    filename = f"slcli-migration-{unique_id}.bin"
    properties = {"Name": filename, OWNER_PROPERTY: owner, "Description": "Migration E2E"}
    payload = bytes(range(256)) * 8193
    return TestContext(
        endpoints=endpoints,
        source=source,
        destination=FilesClient(endpoints.destination),
        source_workspace=source_workspace,
        owner=owner,
        properties=properties,
        file=_seed_source_with_one_file(
            endpoints.source, source_workspace, filename, payload, properties
        ),
        file_data=payload,
    )


def _seed_source_with_one_file(
    source: MigrationConnection,
    source_workspace: str,
    filename: str,
    payload: bytes,
    properties: dict[str, str],
) -> SourceFile:
    owner = properties[OWNER_PROPERTY]
    with source.create_session() as session:
        response = session.post(
            f"{source.base_url}/nifile/v1/service-groups/Default/upload-files",
            params={"workspace": source_workspace},
            data={"metadata": json.dumps(properties)},
            files={"file": (filename, payload, "application/octet-stream")},
            timeout=30,
        )
        response.raise_for_status()
    seeded = [
        file
        for file in FilesClient(source).query_files(source_workspace)
        if file.properties.get(OWNER_PROPERTY) == owner and file.name == filename
    ]
    [file] = seeded
    return file


def _validate_upload(
    destination: FilesClient,
    workspace: str,
    owner: str,
    file_id: str,
    source_file_id: str,
    expected_content: bytes,
    properties: dict[str, str],
    source_hostname: str,
    migration_id: Optional[str] = None,
) -> None:
    expected_properties = {
        **properties,
        SOURCE_ID: source_file_id,
        SOURCE_HOSTNAME: source_hostname,
    }
    if migration_id is not None:
        expected_properties[MIGRATION_ID] = migration_id
    uploaded = _query_owned_files(destination, workspace, owner)
    assert [
        (item.id, {key: item.properties.get(key) for key in expected_properties})
        for item in uploaded
    ] == [(file_id, expected_properties)]
    with destination.download_file(file_id) as file_content:
        assert b"".join(file_content.chunks) == expected_content


def _query_owned_files(client: FilesClient, workspace_id: str, owner: str) -> list[SourceFile]:
    return [
        item
        for item in client.query_files(workspace_id)
        if item.properties.get(OWNER_PROPERTY) == owner
    ]


@contextmanager
def _owned_destination_files(context: TestContext) -> Generator[None, None, None]:
    connection = context.endpoints.destination
    workspace = context.endpoints.destination_workspace_id
    try:
        _cleanup_files(connection, workspace, context.owner)
        yield
    finally:
        _cleanup_files(connection, workspace, context.owner)


def _cleanup_files(connection: MigrationConnection, workspace: str, owner: str) -> None:
    files = _query_owned_files(FilesClient(connection), workspace, owner)
    _delete_files(connection, [file.id for file in files])


def _delete_files(connection: MigrationConnection, file_ids: Sequence[str]) -> None:
    with connection.create_session() as session:
        for file_id in file_ids:
            response = session.delete(
                f"{connection.base_url}/nifile/v1/service-groups/Default/files/"
                f"{quote(file_id, safe='')}",
                timeout=30,
            )
            response.raise_for_status()
