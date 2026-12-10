"""Owned Test Monitor resources for migration E2E tests."""

import re
import time
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from typing import Dict, List, Mapping, Optional

import requests

from slcli.migration.connection import MigrationConnection
from slcli.migration.testmonitor.client import (
    TEST_MONITOR_QUERY_PATHS,
    TestMonitorClient,
)
from tests.e2e.migration_endpoints import MigrationEndpoints
from tests.e2e.owned_resource_helpers import OWNER_PROPERTY, owner_properties

_WORKSPACE_PROPAGATION_TIMEOUT_SECONDS = 30.0
WORKSPACE_PROPAGATION_INTERVAL_SECONDS = 0.5


class OwnedTestMonitorResources:
    """Create and clean up owned Test Monitor resources in dedicated workspaces."""

    def __init__(
        self,
        connection: MigrationConnection,
        workspaces: Mapping[str, str],
        session: Optional[requests.Session] = None,
        *,
        owner: str,
        products_in_workspaces: bool = False,
    ) -> None:
        """Initialize the manager for dedicated workspaces, by name to ID.

        Args:
            connection: Server to manage.
            workspaces: Managed workspace IDs by name.
            session: Session override for tests.
            owner: Test-specific ownership marker.
            products_in_workspaces: True for SLE, where products belong to a
                workspace. SLS products are global and cannot be filtered by one.
        """
        if not workspaces:
            raise ValueError("Test Monitor cleanup requires at least one managed workspace")
        if not re.fullmatch(r"[a-z0-9-]+", owner):
            raise ValueError(
                "Test Monitor owner must contain only lowercase letters, digits, or hyphens"
            )
        self._base_url = f"{connection.base_url}/nitestmonitor/v2"
        self._session = session or connection.create_session(TEST_MONITOR_QUERY_PATHS)
        self._client = TestMonitorClient(connection, self._session)
        self._workspaces = dict(workspaces)
        self._owner = owner
        self._products_in_workspaces = products_in_workspaces

    def clean(self) -> None:
        """Delete only resources carrying this fixture's marker in its workspaces."""
        product_ids = self._product_ids_to_delete()
        result_ids = self._result_ids_to_delete()
        if result_ids:
            self._post("delete-results", {"ids": result_ids, "deleteSteps": True})
        if product_ids:
            self._post("delete-products", {"ids": product_ids})

    def assert_source_ownership(self) -> None:
        """Refuse source workspaces containing results owned by another fixture."""
        foreign_ids = [
            result.id
            for workspace_id in self._workspaces.values()
            for result in self._client.query_results("workspace == @0", [workspace_id])
            if result.properties.get(OWNER_PROPERTY) != self._owner
        ]
        if foreign_ids:
            raise RuntimeError(
                "Source workspaces contain Test Monitor results without the expected "
                f"ownership marker: {', '.join(sorted(foreign_ids))}"
            )

    def _product_ids_to_delete(self) -> List[str]:
        if self._products_in_workspaces:
            workspace_filter = f'properties["{OWNER_PROPERTY}"] == @0 && workspace == @1'
            products = [
                product
                for workspace_id in self._workspaces.values()
                for product in self._client.query_products(
                    workspace_filter, [self._owner, workspace_id]
                )
            ]
        else:
            # SLS query-products rejects substitutions and has no workspace field.
            products = list(
                self._client.query_products(f'properties["{OWNER_PROPERTY}"] == "{self._owner}"')
            )
        return [
            product.id
            for product in products
            if product.properties.get(OWNER_PROPERTY) == self._owner
            and (not self._products_in_workspaces or product.workspace in self._workspaces.values())
        ]

    def _result_ids_to_delete(self) -> List[str]:
        workspace_filter = f'properties["{OWNER_PROPERTY}"] == @0 && workspace == @1'
        return [
            result.id
            for workspace_id in self._workspaces.values()
            for result in self._client.query_results(workspace_filter, [self._owner, workspace_id])
            if result.workspace == workspace_id
            and result.properties.get(OWNER_PROPERTY) == self._owner
        ]

    def create_products(self, products: List[Dict[str, object]], workspace: str) -> List[str]:
        """Create owned products in a managed workspace and return their IDs."""
        return self._create("products", products, workspace)

    def create_results(self, results: List[Dict[str, object]], workspace: str) -> List[str]:
        """Create owned results in a managed workspace and return their IDs."""
        return self._create("results", results, workspace)

    def create_steps(self, steps: List[Dict[str, object]]) -> List[str]:
        """Create owned steps on owned results and return their step IDs in order."""
        owned = [{**step, "properties": owner_properties(self._owner)} for step in steps]
        body = self._post("steps", {"steps": owned})
        ids = [item.get("stepId") for item in body.get("steps", [])]
        if len(ids) != len(owned) or not all(isinstance(step_id, str) for step_id in ids):
            raise RuntimeError(
                f"Test Monitor did not create all requested steps: "
                f"failed={body.get('failed')!r}, error={body.get('error')!r}"
            )
        return [str(step_id) for step_id in ids]

    def _create(
        self, collection: str, resources: List[Dict[str, object]], workspace: str
    ) -> List[str]:
        if workspace not in self._workspaces:
            raise ValueError(f"Workspace '{workspace}' is not managed by this fixture")
        owned = [
            {
                **resource,
                "workspace": self._workspaces[workspace],
                "properties": owner_properties(self._owner),
            }
            for resource in resources
        ]
        # A new workspace can reach Test Monitor after the workspace service.
        deadline = time.monotonic() + _WORKSPACE_PROPAGATION_TIMEOUT_SECONDS
        while True:
            body = self._post(collection, {collection: owned})
            ids = [item.get("id") for item in body.get(collection, [])]
            if len(ids) == len(owned) and all(isinstance(item_id, str) for item_id in ids):
                return [str(item_id) for item_id in ids]
            if not _is_unknown_workspace_failure(body) or time.monotonic() >= deadline:
                raise RuntimeError(
                    f"Test Monitor did not create all requested {collection}: "
                    f"failed={body.get('failed')!r}, error={body.get('error')!r}"
                )
            time.sleep(WORKSPACE_PROPAGATION_INTERVAL_SECONDS)

    def _post(
        self, endpoint: str, payload: Dict[str, object]
    ) -> Dict[str, List[Dict[str, object]]]:
        response = self._session.post(f"{self._base_url}/{endpoint}", json=payload, timeout=30)
        response.raise_for_status()
        return response.json() if response.content else {}


@contextmanager
def owned_source_test_monitor_resources(
    connection: MigrationConnection,
    workspaces: Mapping[str, str],
    *,
    owner: str,
) -> Generator[OwnedTestMonitorResources, None, None]:
    """Clean owned source resources and reject foreign results before seeding.

    Args:
        connection: Source server to manage.
        workspaces: Managed source workspace IDs by name.
        owner: Test-specific ownership marker.

    Yields:
        Source resource manager after ownership preflight.
    """
    with ExitStack() as cleanup:
        source = OwnedTestMonitorResources(connection, workspaces, owner=owner)
        cleanup.callback(source.clean)
        source.clean()
        source.assert_source_ownership()
        yield source


@contextmanager
def owned_test_monitor_resources(
    endpoints: MigrationEndpoints,
    source_workspaces: Mapping[str, str],
    *,
    owner: str,
) -> Generator[tuple[OwnedTestMonitorResources, OwnedTestMonitorResources], None, None]:
    """Clean owned resources before and after use, tearing down destination first.

    Args:
        endpoints: Source and destination connections and destination workspace.
        source_workspaces: Managed source workspace IDs by name.
        owner: Test-specific ownership marker used on both servers.

    Yields:
        Source and destination resource managers.
    """
    with ExitStack() as cleanup:
        source = cleanup.enter_context(
            owned_source_test_monitor_resources(endpoints.source, source_workspaces, owner=owner)
        )
        destination = OwnedTestMonitorResources(
            endpoints.destination,
            {endpoints.destination_workspace: endpoints.destination_workspace_id},
            owner=owner,
            products_in_workspaces=True,
        )
        cleanup.callback(destination.clean)
        destination.clean()
        yield source, destination


def _is_unknown_workspace_failure(body: Mapping[str, object]) -> bool:
    error = body.get("error")
    inner_errors = error.get("innerErrors", []) if isinstance(error, dict) else []
    return any(inner.get("name") == "Skyline.UnknownWorkspace" for inner in inner_errors)
