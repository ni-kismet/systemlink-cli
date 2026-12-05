"""SLS asset discovery and planning against the SLE destination, using fixture-owned assets.

The source workspace is selected and mapped to the destination workspace. One asset
links a file in that workspace, a file in a workspace that is not selected, and a
file that was deleted from the source. Another asset is located on a system that
does not exist on the destination.
"""

import json
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import quote

import pytest

from slcli.migration.assets.models import DiscoveredAsset
from slcli.migration.connection import MigrationConnection
from slcli.migration.files.client import FilesClient
from slcli.migration.orchestration import run_discovery
from slcli.migration.state import create_migration_run
from tests.e2e.migration_endpoints import (
    MigrationEndpoints,
    get_or_create_workspace,
    resolve_endpoints,
)
from tests.e2e.owned_resource_helpers import OWNER_PROPERTY
from tests.e2e.workspaces import E2EWorkspace
from tests.migration_servers import SERVERS

pytestmark = [pytest.mark.e2e_migration]

SOURCE_WORKSPACE = E2EWorkspace.SOURCE.value
UNSELECTED_WORKSPACE = E2EWorkspace.FILES_SOURCE
DESTINATION_WORKSPACE = E2EWorkspace.DESTINATION.value
OWNER = "migration-assets"
MISSING_MINION = "slcli-e2e-missing-minion"


@dataclass(frozen=True)
class Seeded:
    """IDs of the seeded source assets and files."""

    endpoints: MigrationEndpoints
    file_links_asset: str
    system_asset: str
    selected_file: str
    unselected_file: str
    deleted_file: str


@pytest.fixture(scope="module")
def seeded() -> Generator[Seeded, None, None]:
    """Seed owned source files and assets once and remove them afterward."""
    endpoints = resolve_endpoints()
    if endpoints.source.readonly:
        pytest.skip("Asset planning E2E requires a writable source profile")
    source = endpoints.source
    workspace = get_or_create_workspace(source, E2EWorkspace.SOURCE)
    unselected = get_or_create_workspace(source, UNSELECTED_WORKSPACE)
    _clean(source, (workspace, unselected))
    try:
        selected_file = _upload(source, workspace, "slcli-e2e-asset-selected.txt")
        unselected_file = _upload(source, unselected, "slcli-e2e-asset-unselected.txt")
        deleted_file = _upload(source, unselected, "slcli-e2e-asset-deleted.txt")
        _delete_files(source, [deleted_file])
        file_links_asset, system_asset = _create_assets(
            source,
            [
                {
                    "modelName": "slcli-e2e-asset-file-links",
                    "serialNumber": "slcli-e2e-asset-file-links",
                    "vendorName": "slcli e2e",
                    "assetType": "GENERIC",
                    "workspace": workspace,
                    "location": {"state": {"assetPresence": "UNKNOWN"}},
                    "fileIds": [selected_file, unselected_file, deleted_file],
                    "properties": {OWNER_PROPERTY: OWNER},
                },
                {
                    "modelName": "slcli-e2e-asset-system",
                    "vendorName": "slcli e2e",
                    "assetType": "GENERIC",
                    "workspace": workspace,
                    "location": {
                        "minionId": MISSING_MINION,
                        "slotNumber": 2,
                        "state": {"assetPresence": "PRESENT"},
                    },
                    "properties": {OWNER_PROPERTY: OWNER},
                },
            ],
        )
        yield Seeded(
            endpoints=endpoints,
            file_links_asset=file_links_asset,
            system_asset=system_asset,
            selected_file=selected_file,
            unselected_file=unselected_file,
            deleted_file=deleted_file,
        )
    finally:
        _clean(source, (workspace, unselected))


def test_plan_maps_owned_assets_and_records_their_warnings(
    seeded: Seeded, test_prefect_server: str, tmp_path: Path
) -> None:
    """Planning places assets in the mapped workspace and records each warning's cause."""
    endpoints = seeded.endpoints
    source_profile = endpoints.source.profile_name
    destination_profile = endpoints.destination.profile_name
    mappings = {SOURCE_WORKSPACE: DESTINATION_WORKSPACE}
    run = create_migration_run(source_profile, destination_profile, mappings, tmp_path, **SERVERS)

    discovery = run_discovery(
        run, source_profile, destination_profile, mappings, test_prefect_server
    )

    assert seeded.selected_file in discovery.files.source_to_destination_id_map
    owned = {
        asset.id: asset
        for asset in discovery.assets.assets
        if asset.properties.get(OWNER_PROPERTY) == OWNER
    }
    assert sorted(owned) == sorted([seeded.file_links_asset, seeded.system_asset])
    for asset in owned.values():
        assert (asset.workspace, asset.destination_workspace, asset.decision) == (
            SOURCE_WORKSPACE,
            DESTINATION_WORKSPACE,
            "include",
        )

    file_links = owned[seeded.file_links_asset]
    assert file_links.missing_destination_system is False
    assert _links(file_links) == {
        seeded.unselected_file: "workspace-not-selected",
        seeded.deleted_file: "source-file-missing",
    }

    system = owned[seeded.system_asset]
    assert (system.location.minion_id, system.location.slot_number) == (MISSING_MINION, 2)
    assert system.missing_destination_system is True
    assert system.unmapped_file_links == ()


def _links(asset: DiscoveredAsset) -> Dict[str, Any]:
    return {link.file_id: link.cause for link in asset.unmapped_file_links}


def _upload(connection: MigrationConnection, workspace: str, filename: str) -> str:
    with connection.create_session() as session:
        response = session.post(
            f"{connection.base_url}/nifile/v1/service-groups/Default/upload-files",
            params={"workspace": workspace},
            data={"metadata": json.dumps({"Name": filename, OWNER_PROPERTY: OWNER})},
            files={"file": (filename, filename.encode(), "text/plain")},
            timeout=30,
        )
        response.raise_for_status()
        return str(response.json()["uri"]).rstrip("/").rsplit("/", 1)[-1]


def _create_assets(connection: MigrationConnection, assets: List[Dict[str, Any]]) -> List[str]:
    with connection.create_session() as session:
        response = session.post(
            f"{connection.base_url}/niapm/v1/assets", json={"assets": assets}, timeout=30
        )
        response.raise_for_status()
        body = response.json()
    assert body.get("failed") == [], body.get("error")
    return [str(asset["id"]) for asset in body["assets"]]


def _clean(connection: MigrationConnection, workspaces: tuple[str, ...]) -> None:
    """Delete owned assets in the source workspace and owned files in both workspaces."""
    with connection.create_session() as session:
        response = session.post(
            f"{connection.base_url}/niapm/v1/query-assets",
            json={"skip": 0, "take": 1000, "filter": f'Workspace = "{workspaces[0]}"'},
            timeout=30,
        )
        response.raise_for_status()
        owned = [
            asset["id"]
            for asset in response.json()["assets"]
            if (asset.get("properties") or {}).get(OWNER_PROPERTY) == OWNER
        ]
        if owned:
            deleted = session.post(
                f"{connection.base_url}/niapm/v1/delete-assets", json={"ids": owned}, timeout=30
            )
            deleted.raise_for_status()
    files = FilesClient(connection)
    _delete_files(
        connection,
        [
            file.id
            for workspace in workspaces
            for file in files.query_files(workspace)
            if file.properties.get(OWNER_PROPERTY) == OWNER
        ],
    )


def _delete_files(connection: MigrationConnection, file_ids: List[str]) -> None:
    with connection.create_session() as session:
        for file_id in file_ids:
            response = session.delete(
                f"{connection.base_url}/nifile/v1/service-groups/Default/files/"
                f"{quote(file_id, safe='')}",
                timeout=30,
            )
            response.raise_for_status()
