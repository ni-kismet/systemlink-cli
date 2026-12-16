"""Tests for Test Monitor discovery and workspace assignment policy."""

import logging
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Union

import pytest

from slcli.migration.testmonitor import discovery as discovery_module
from slcli.migration.testmonitor.client import Product, Result, ResultStatus
from slcli.migration.testmonitor.discovery import (
    DEFAULT_WORKSPACE,
    discover_test_monitor,
    infer_product_workspace,
)
from slcli.migration.testmonitor.models import TestMonitorDiscovery
from slcli.migration.workspace_client import Workspace
from slcli.migration.workspaces import DiscoveredWorkspaces


class FakeTestMonitor:
    """Serve products and per-workspace results; an exception fails that workspace."""

    def __init__(
        self,
        products: List[Product],
        results_by_workspace_id: Dict[str, Union[List[Result], Exception]],
    ) -> None:
        """Store the source data."""
        self._products = products
        self._results = results_by_workspace_id

    def query_products(
        self, filter_expr: Optional[str] = None, substitutions: Optional[Sequence[str]] = None
    ) -> Iterable[Product]:
        """Return every product."""
        return self._products

    def query_results(
        self, filter_expr: Optional[str] = None, substitutions: Optional[Sequence[str]] = None
    ) -> Iterable[Result]:
        """Return results for the workspace ID in the parameterized filter."""
        assert filter_expr == "workspace == @0" and substitutions is not None
        results = self._results[substitutions[0]]
        if isinstance(results, Exception):
            raise results
        return results

    def query_records(
        self, collection: str, filter_expr: str, substitutions: Sequence[object]
    ) -> Iterable[Dict[str, Any]]:
        """Discovery never queries complete records."""
        raise NotImplementedError


def _product(part_number: str) -> Product:
    return Product(id=f"product-{part_number}", part_number=part_number)


def _result(
    result_id: str,
    part_number: str,
    updated_at: str = "2026-01-01T00:00:00Z",
    status: str = "PASSED",
    started_at: str = "2025-01-01T00:00:00Z",
) -> Result:
    return Result(
        id=result_id,
        part_number=part_number,
        status=ResultStatus(status_type=status),
        updated_at=datetime.fromisoformat(updated_at),
        started_at=datetime.fromisoformat(started_at),
    )


def _workspaces(
    *names: str,
    selected: Optional[Sequence[str]] = None,
    disabled: Optional[Sequence[str]] = None,
) -> DiscoveredWorkspaces:
    source = {name: Workspace(id=f"{name}-id", name=name) for name in names}
    selected_names = tuple(sorted(source)) if selected is None else tuple(sorted(selected))
    return DiscoveredWorkspaces(
        source=source, selected=selected_names, disabled=tuple(disabled or ())
    )


def _product_workspaces(discovery: TestMonitorDiscovery) -> Dict[str, str]:
    return {product.id: product.workspace for product in discovery.products}


def test_product_belongs_to_workspace_of_newest_result() -> None:
    """A product spanning workspaces belongs to its most recently updated result."""
    source = FakeTestMonitor(
        [_product("p")],
        {
            "Alpha-id": [_result("old", "p", "2026-01-01T00:00:00Z")],
            "Beta-id": [_result("new", "p", "2026-02-01T00:00:00Z", "FAILED")],
        },
    )

    discovery = discover_test_monitor(source, _workspaces("Alpha", "Beta"))

    assert _product_workspaces(discovery) == {"product-p": "Beta"}
    assert [(r.id, r.workspace, r.product_id) for r in discovery.results] == [
        ("old", "Alpha", "product-p"),
        ("new", "Beta", "product-p"),
    ]


def test_discovery_preserves_execution_dates() -> None:
    """Reconciliation windows use execution times, never the latest update time."""
    source = FakeTestMonitor(
        [], {"Lab-id": [_result("dated", "p", started_at="2024-01-01T00:00:00Z")]}
    )

    discovery = discover_test_monitor(source, _workspaces("Lab"))

    assert [(result.id, result.started_at) for result in discovery.results] == [
        ("dated", datetime.fromisoformat("2024-01-01T00:00:00Z")),
    ]


def test_newest_result_compares_instants_across_offsets() -> None:
    """08:00:01-05:00 is newer than 12:00Z even though its wall-clock time is earlier."""
    source = FakeTestMonitor(
        [_product("p")],
        {
            "Alpha-id": [_result("utc", "p", "2026-01-01T12:00:00Z")],
            "Beta-id": [_result("offset", "p", "2026-01-01T08:00:01-05:00")],
        },
    )

    discovery = discover_test_monitor(source, _workspaces("Alpha", "Beta"))

    assert _product_workspaces(discovery) == {"product-p": "Beta"}


def test_only_api_terminal_states_are_discovered() -> None:
    """Both TIMEDOUT forms are terminal; running and custom states are not."""
    states = ["DONE", "PASSED", "FAILED", "SKIPPED", "TERMINATED", "ERRORED"]
    states += ["TIMEDOUT", "TIMED_OUT", "RUNNING", "WAITING", "MY_CUSTOM_STATE"]
    source = FakeTestMonitor(
        [_product("p")],
        {"Alpha-id": [_result(state, "p", status=state) for state in states]},
    )

    discovery = discover_test_monitor(source, _workspaces("Alpha"))

    assert {result.id for result in discovery.results} == set(states[:8])


def test_non_terminal_results_still_assign_product_workspace() -> None:
    """Ownership comes from any associated result, not only migrated ones."""
    source = FakeTestMonitor(
        [_product("p")], {"Alpha-id": [_result("running", "p", status="RUNNING")]}
    )

    discovery = discover_test_monitor(source, _workspaces("Alpha"))

    assert discovery.results == ()
    assert _product_workspaces(discovery) == {"product-p": "Alpha"}


def test_no_result_products_require_all_workspaces() -> None:
    """Products without results are included only when no workspaces are mapped."""
    source = FakeTestMonitor([_product("orphan")], {"Alpha-id": [], "Default-id": []})

    mapped_default = discover_test_monitor(
        source, _workspaces("Alpha", DEFAULT_WORKSPACE, selected=[DEFAULT_WORKSPACE])
    )
    all_workspaces = discover_test_monitor(source, _workspaces("Alpha", DEFAULT_WORKSPACE))

    assert mapped_default.products == ()
    assert _product_workspaces(all_workspaces) == {"product-orphan": DEFAULT_WORKSPACE}


def test_no_result_products_follow_all_workspaces_when_selected_explicitly() -> None:
    """Selecting every workspace by name is the same as selecting all."""
    source = FakeTestMonitor([_product("orphan")], {"Alpha-id": [], "Default-id": []})

    discovery = discover_test_monitor(source, _workspaces("Alpha", DEFAULT_WORKSPACE))

    assert _product_workspaces(discovery) == {"product-orphan": DEFAULT_WORKSPACE}


def test_no_result_products_require_a_default_workspace() -> None:
    """Products are never placed in a Default workspace that is not in scope."""
    source = FakeTestMonitor([_product("orphan")], {"Alpha-id": []})

    discovery = discover_test_monitor(source, _workspaces("Alpha"))

    assert discovery.products == ()


def test_selection_excludes_products_owned_by_unselected_workspace() -> None:
    """A product with results only in an unselected workspace is skipped."""
    source = FakeTestMonitor(
        [_product("outside"), _product("inside")],
        {"Lab-id": [_result("r1", "inside")], "Other-id": [_result("r2", "outside")]},
    )

    discovery = discover_test_monitor(source, _workspaces("Lab", "Other", selected=["Lab"]))

    assert _product_workspaces(discovery) == {"product-inside": "Lab"}
    assert [result.id for result in discovery.results] == ["r1"]
    assert discovery.workspaces == ("Lab",)


def test_selection_excludes_products_with_results_only_in_disabled_workspace() -> None:
    """Default-only mapping with disabled Lab: a Lab-only product is not migrated to Default.

    Lab is never scanned, so the scan is incomplete and the no-results fallback is off.
    """
    source = FakeTestMonitor(
        [_product("lab-only")],
        {"Default-id": [], "Lab-id": RuntimeError("disabled workspace must not be queried")},
    )

    discovery = discover_test_monitor(source, _workspaces(DEFAULT_WORKSPACE, disabled=["Lab"]))

    assert discovery.products == ()
    assert discovery.results == ()
    assert discovery.failures == ()


def test_disabled_workspace_still_allows_products_with_enabled_results() -> None:
    """Products with results in the selected enabled workspace keep their ownership."""
    source = FakeTestMonitor(
        [_product("p")],
        {"Default-id": [_result("r1", "p")], "Lab-id": RuntimeError("must not be queried")},
    )

    discovery = discover_test_monitor(source, _workspaces(DEFAULT_WORKSPACE, disabled=["Lab"]))

    assert _product_workspaces(discovery) == {"product-p": DEFAULT_WORKSPACE}
    assert [result.id for result in discovery.results] == ["r1"]


def test_ownership_is_inferred_only_from_selected_workspaces() -> None:
    """Newer results in unselected workspaces neither move a product nor are queried."""
    source = FakeTestMonitor(
        [_product("p")],
        {
            "Lab-id": [_result("old", "p", "2026-01-01T00:00:00Z")],
            "Other-id": RuntimeError("must not be queried"),
        },
    )

    discovery = discover_test_monitor(source, _workspaces("Lab", "Other", selected=["Lab"]))

    assert _product_workspaces(discovery) == {"product-p": "Lab"}
    assert discovery.failures == ()


def test_workspace_failure_preserves_partial_results(caplog: pytest.LogCaptureFixture) -> None:
    """A failed workspace is summarized by type, logged with detail, and others proceed."""
    source = FakeTestMonitor(
        [_product("p")],
        {"Broken-id": RuntimeError("sensitive response"), "Working-id": [_result("r", "p")]},
    )

    with caplog.at_level(logging.WARNING):
        discovery = discover_test_monitor(source, _workspaces("Broken", "Working"))

    assert [result.id for result in discovery.results] == ["r"]
    assert [(f.workspace, f.error_type) for f in discovery.failures] == [("Broken", "RuntimeError")]
    assert "Workspace Broken discovery failed: RuntimeError: sensitive response" in caplog.text


def test_failed_workspace_contributes_no_partial_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """Results yielded before a mid-pagination failure are discarded."""

    def failing_pages() -> Iterable[Result]:
        yield _result("partial", "p")
        raise ConnectionError("page 2 failed")

    class PartiallyFailing(FakeTestMonitor):
        def query_results(
            self, filter_expr: Optional[str] = None, substitutions: Optional[Sequence[str]] = None
        ) -> Iterable[Result]:
            return failing_pages()

    reported: List[Dict[str, int]] = []
    monkeypatch.setattr(
        discovery_module, "progress_counts", lambda **counts: reported.append(counts)
    )
    discovery = discover_test_monitor(PartiallyFailing([], {}), _workspaces("Alpha"))

    assert discovery.results == ()
    assert [f.workspace for f in discovery.failures] == ["Alpha"]
    assert reported == []


def test_failure_skips_products_with_no_results() -> None:
    """A failed workspace could hide a product's results, so it is not migrated."""
    # Products with no results are rare and easy to manually migrate. Skipping is
    # relatively harmless. Workspace-specific results query failures may-or-may-not
    # be rare (or transient, or user specific), but incorrectly migrating their products
    # Default could cause problems on future migrations.
    source = FakeTestMonitor(
        [_product("p")], {"Default-id": [], "Broken-id": RuntimeError("unavailable")}
    )

    discovery = discover_test_monitor(source, _workspaces(DEFAULT_WORKSPACE, "Broken"))

    assert discovery.products == ()


@pytest.mark.parametrize(
    ("newest_workspace", "migrate_no_results", "expected"),
    [
        ("Other", False, "Other"),
        ("Other", True, "Other"),
        (None, True, DEFAULT_WORKSPACE),
        (None, False, None),
    ],
)
def test_infer_product_workspace(
    newest_workspace: Optional[str],
    migrate_no_results: bool,
    expected: Optional[str],
) -> None:
    """Ownership follows the newest result; products with no results go to Default."""
    newest = {"p": (newest_workspace, _result("r", "p"))} if newest_workspace else {}

    assert infer_product_workspace("p", newest, migrate_no_results) == expected
