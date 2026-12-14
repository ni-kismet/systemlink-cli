"""Tests for the owned Test Monitor E2E fixture."""

from typing import Any, Dict, List, Optional
from unittest.mock import Mock, call

import pytest

from slcli.migration.connection import MigrationConnection
from slcli.migration.testmonitor.client import Product, Result, ResultStatus
from tests.e2e import test_migration_files_e2e, testmonitor_fixture
from tests.e2e.owned_resource_helpers import OWNER_PROPERTY, owner_properties
from tests.e2e.testmonitor_fixture import OwnedTestMonitorResources

OWNER = "migration-e2e-test"
OWNED = owner_properties(OWNER)


class FakeResponse:
    """A successful response with a JSON body."""

    def __init__(self, body: Dict[str, Any]) -> None:
        """Store the body."""
        self._body = body
        self.content = b"{}"

    def raise_for_status(self) -> None:
        """Succeed."""

    def json(self) -> Dict[str, Any]:
        """Return the body."""
        return self._body


class FakeSession:
    """Record POSTs and answer with configured bodies."""

    def __init__(self, *bodies: Dict[str, Any]) -> None:
        """Store pending bodies."""
        self.bodies = list(bodies)
        self.posted: List[tuple[str, Dict[str, Any]]] = []

    def post(self, url: str, json: Dict[str, Any], **kwargs: Any) -> FakeResponse:
        """Record a POST."""
        self.posted.append((url, json))
        return FakeResponse(self.bodies.pop(0))


def _resources(session: FakeSession) -> OwnedTestMonitorResources:
    connection = MigrationConnection("profile", "https://example", {})
    return OwnedTestMonitorResources(
        connection,
        {"primary": "primary-id", "other": "other-id"},
        session,  # type: ignore[arg-type]
        owner=OWNER,
    )


def _product(product_id: str, workspace: str = "", owned: bool = True) -> Product:
    return Product(
        id=product_id,
        part_number="part",
        workspace=workspace or None,
        properties=dict(OWNED) if owned else {},
    )


def _result(result_id: str, workspace: str = "primary-id", owned: bool = True) -> Result:
    return Result(
        id=result_id,
        workspace=workspace,
        status=ResultStatus(status_type="PASSED"),
        updated_at="2026-01-01T00:00:00Z",  # type: ignore[arg-type]
        started_at="2026-01-01T00:00:00Z",  # type: ignore[arg-type]
        properties={**OWNED} if owned else {},
    )


def test_create_marks_ownership_and_targets_named_workspace() -> None:
    """Created resources carry the owner property and the managed workspace ID."""
    session = FakeSession({"results": [{"id": "result-id"}]})

    ids = _resources(session).create_results([{"programName": "Result"}], "other")

    assert ids == ["result-id"]
    assert session.posted == [
        (
            "https://example/nitestmonitor/v2/results",
            {
                "results": [
                    {
                        "programName": "Result",
                        "workspace": "other-id",
                        "properties": {OWNER_PROPERTY: OWNER},
                    }
                ]
            },
        )
    ]


def test_create_rejects_unmanaged_workspace() -> None:
    """Scenarios cannot create resources outside managed workspaces."""
    with pytest.raises(ValueError, match="not managed"):
        _resources(FakeSession()).create_results([], "unknown")


def test_create_retries_only_unknown_workspace_propagation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A new workspace may reach Test Monitor after the workspace service."""
    monkeypatch.setattr(testmonitor_fixture.time, "sleep", lambda seconds: None)
    pending = {"results": [], "error": {"innerErrors": [{"name": "Skyline.UnknownWorkspace"}]}}
    session = FakeSession(pending, {"results": [{"id": "result-id"}]})

    assert _resources(session).create_results([{}], "primary") == ["result-id"]
    expected = (
        "https://example/nitestmonitor/v2/results",
        {"results": [{"workspace": "primary-id", "properties": OWNED}]},
    )
    assert session.posted == [expected, expected]


def test_create_fails_on_other_errors() -> None:
    """Errors other than workspace propagation are not retried."""
    session = FakeSession({"results": [], "error": {"innerErrors": [{"name": "Other"}]}})

    with pytest.raises(RuntimeError, match="did not create all requested results"):
        _resources(session).create_results([{}], "primary")


# Note: products_in_workspaces=False is the SLS case.
@pytest.mark.parametrize("products_in_workspaces", [False, True])
def test_cleanup_queries_and_deletes_only_owned_resources(products_in_workspaces: bool) -> None:
    """Recheck marker and workspace even if a server returns unrelated records."""
    products = [
        _product("owned-product", "primary-id" if products_in_workspaces else ""),
        _product("unowned-product", "primary-id", owned=False),
    ]
    other_fixture_product = _product("other-fixture-product", "primary-id")
    other_fixture_product.properties[OWNER_PROPERTY] = "another-fixture"
    products.append(other_fixture_product)
    other_fixture_result = _result("other-fixture-result")
    other_fixture_result.properties[OWNER_PROPERTY] = "another-fixture"
    if products_in_workspaces:
        products.append(_product("other-workspace-product", "other-id"))
    session = FakeSession(
        {"products": [product.model_dump(by_alias=True) for product in products]},
        {
            "results": [
                _result("owned-result").model_dump(by_alias=True),
                _result("unowned-result", owned=False).model_dump(by_alias=True),
                other_fixture_result.model_dump(by_alias=True),
                _result("other-workspace-result", "other-id").model_dump(by_alias=True),
            ]
        },
        {},
        {},
    )
    connection = MigrationConnection("profile", "https://example", {})
    OwnedTestMonitorResources(
        connection,
        {"primary": "primary-id"},
        session,  # type: ignore[arg-type]
        owner=OWNER,
        products_in_workspaces=products_in_workspaces,
    ).clean()

    workspace_filter = 'properties["slcli.e2e.owner"] == @0 && workspace == @1'
    product_filter = (
        workspace_filter
        if products_in_workspaces
        else f'properties["slcli.e2e.owner"] == "{OWNER}"'
    )
    assert session.posted == [
        (
            "https://example/nitestmonitor/v2/query-products",
            {
                "filter": product_filter,
                "substitutions": [OWNER, "primary-id"] if products_in_workspaces else [],
                "take": 1000,
                "descending": False,
            },
        ),
        (
            "https://example/nitestmonitor/v2/query-results",
            {
                "filter": workspace_filter,
                "substitutions": [OWNER, "primary-id"],
                "take": 1000,
                "descending": False,
            },
        ),
        (
            "https://example/nitestmonitor/v2/delete-results",
            {"ids": ["owned-result"], "deleteSteps": True},
        ),
        ("https://example/nitestmonitor/v2/delete-products", {"ids": ["owned-product"]}),
    ]


@pytest.mark.parametrize("owner", ["", 'test" || true', "test space"])
def test_rejects_invalid_owner(owner: str) -> None:
    """SLS product filters inline the marker, so it must be a safe literal."""
    connection = MigrationConnection("profile", "https://example", {})
    with pytest.raises(ValueError, match="owner must contain"):
        OwnedTestMonitorResources(connection, {"primary": "primary-id"}, owner=owner)


def test_rejects_missing_workspaces() -> None:
    """Source product cleanup must not run without a managed workspace."""
    connection = MigrationConnection("profile", "https://example", {})
    with pytest.raises(ValueError, match="at least one managed workspace"):
        OwnedTestMonitorResources(connection, {}, owner=OWNER)


@pytest.mark.parametrize(
    "failure", ["test", "source preflight", "destination setup", "destination cleanup"]
)
def test_file_test_contexts_attempt_all_cleanup(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """Source and file cleanup still run after setup, test, or cleanup failures."""
    context = Mock()
    source = Mock(spec=OwnedTestMonitorResources)
    destination = Mock(spec=OwnedTestMonitorResources)
    cleanup_order = Mock()
    cleanup_order.attach_mock(source.clean, "source")
    cleanup_order.attach_mock(source.assert_source_ownership, "preflight")
    cleanup_order.attach_mock(destination.clean, "destination")
    if failure == "source preflight":
        source.assert_source_ownership.side_effect = RuntimeError(failure)
    elif failure == "destination setup":
        destination.clean.side_effect = [RuntimeError(failure), None]
    elif failure == "destination cleanup":
        destination.clean.side_effect = [None, RuntimeError(failure)]
    monkeypatch.setattr(
        testmonitor_fixture,
        "OwnedTestMonitorResources",
        Mock(side_effect=[source, destination]),
    )
    cleanup_files = Mock()
    cleanup_order.attach_mock(cleanup_files, "files")
    monkeypatch.setattr(test_migration_files_e2e, "_cleanup_files", cleanup_files)

    with pytest.raises(RuntimeError, match=failure):
        with (
            test_migration_files_e2e._owned_destination_files(context),
            testmonitor_fixture.owned_test_monitor_resources(
                context.endpoints, {"source": "source-id"}, owner=OWNER
            ) as (source_monitor, destination_monitor),
        ):
            assert source_monitor is source
            assert destination_monitor is destination
            if failure == "test":
                raise RuntimeError(failure)

    expected_calls = [
        call.files(
            context.endpoints.destination, context.endpoints.destination_workspace_id, context.owner
        ),
        call.source(),
        call.preflight(),
    ]
    if failure != "source preflight":
        expected_calls += [
            call.destination(),
            call.destination(),
        ]
    assert cleanup_order.mock_calls == expected_calls + [
        call.source(),
        call.files(
            context.endpoints.destination, context.endpoints.destination_workspace_id, context.owner
        ),
    ]


@pytest.mark.parametrize("foreign_owner", [None, "another-fixture"])
def test_source_preflight_rejects_foreign_results(foreign_owner: Optional[str]) -> None:
    """Unmarked and other-fixture results cannot be copied to the destination."""
    foreign = _result("foreign-result")
    foreign.properties.clear()
    if foreign_owner is not None:
        foreign.properties[OWNER_PROPERTY] = foreign_owner
    session = FakeSession(
        {
            "results": [
                _result("owned-result").model_dump(by_alias=True),
                foreign.model_dump(by_alias=True),
            ]
        },
        {"results": []},
    )

    with pytest.raises(RuntimeError, match="ownership marker: foreign-result"):
        _resources(session).assert_source_ownership()

    assert session.posted == [
        (
            "https://example/nitestmonitor/v2/query-results",
            {
                "filter": "workspace == @0",
                "substitutions": [workspace],
                "take": 1000,
                "descending": False,
            },
        )
        for workspace in ("primary-id", "other-id")
    ]


def test_source_preflight_accepts_owned_results() -> None:
    """Owned results and empty workspaces pass without changing any resources."""
    session = FakeSession(
        {"results": [_result("owned-result").model_dump(by_alias=True)]},
        {"results": []},
    )

    _resources(session).assert_source_ownership()

    assert session.posted == [
        (
            "https://example/nitestmonitor/v2/query-results",
            {
                "filter": "workspace == @0",
                "substitutions": [workspace],
                "take": 1000,
                "descending": False,
            },
        )
        for workspace in ("primary-id", "other-id")
    ]
