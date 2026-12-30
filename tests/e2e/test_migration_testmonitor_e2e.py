"""E2E tests that migrate Test Monitor products, results, and steps.

Requires a source profile, a destination profile, and an existing non-Default
destination workspace that holds only fixture-owned resources. See
``tests/e2e/README.md``.

Seeded source dataset, in one fixture-owned source workspace:

============  =========================================  ==========================
Product       Results                                    Destination before run
============  =========================================  ==========================
fresh         one with a three-level step tree           absent
conflicting   one with no steps                          same part number exists
============  =========================================  ==========================
"""

import re
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
from click.testing import CliRunner, Result

from slcli.main import cli
from slcli.migration.annotations import COMPLETE, MIGRATION_ID, SOURCE_ID, STATUS
from slcli.migration.flows import discover as discovery_flow
from slcli.migration.state import STATE_DIR_ENV, open_migration_run
from slcli.migration.testmonitor.client import TestMonitorClient
from slcli.migration.users.models import UserMigrationSelections
from tests.e2e.migration_endpoints import (
    MigrationEndpoints,
    get_or_create_workspace,
    resolve_endpoints,
)
from tests.e2e.testmonitor_fixture import owned_test_monitor_resources
from tests.e2e.workspaces import E2EWorkspace

# Shared with the other migration E2E modules: workspaces cannot be deleted on shared
# servers, so tests reuse fixed names. Each module cleans the workspace before and after.
SOURCE_WORKSPACE = E2EWorkspace.SOURCE.value
OWNER = "migration-e2e-testmonitor"

pytestmark = [pytest.mark.e2e_migration, pytest.mark.testmonitor]


@dataclass(frozen=True)
class Seeded:
    """Endpoints and IDs of the seeded source and destination data."""

    endpoints: MigrationEndpoints
    fresh_part: str
    fresh_product: str
    conflicting_part: str
    conflicting_product: str
    existing_destination_product: str
    stepped_result: str
    plain_result: str


def _result(part_number: str) -> Dict[str, object]:
    return {
        "programName": f"{part_number} program",
        "partNumber": part_number,
        "serialNumber": "SN-1",
        "status": {"statusType": "PASSED", "statusName": "Passed"},
    }


def _step(result_id: str, name: str, parent_id: str = "root") -> Dict[str, object]:
    return {
        "resultId": result_id,
        "parentId": parent_id,
        "name": name,
        "stepType": "NumericLimitTest",
        "status": {"statusType": "PASSED", "statusName": "Passed"},
        "totalTimeInSeconds": 1.5,
    }


@pytest.fixture(scope="module")
def seeded() -> Generator[Seeded, None, None]:
    """Seed the source, plant one conflicting destination product, and clean both after."""
    endpoints = resolve_endpoints()
    source_workspace_id = get_or_create_workspace(endpoints.source, E2EWorkspace.SOURCE)
    with owned_test_monitor_resources(
        endpoints, {SOURCE_WORKSPACE: source_workspace_id}, owner=OWNER
    ) as (source, destination):
        fresh, conflicting = (f"migration-e2e-{n}" for n in ("fresh", "conflicting"))
        fresh_id, conflicting_id = source.create_products(
            [{"name": part, "partNumber": part} for part in (fresh, conflicting)],
            SOURCE_WORKSPACE,
        )
        [existing_id] = destination.create_products(
            [{"name": "pre-existing", "partNumber": conflicting}], endpoints.destination_workspace
        )
        stepped, plain = source.create_results(
            [_result(fresh), _result(conflicting)], SOURCE_WORKSPACE
        )
        [parent] = source.create_steps([_step(stepped, "parent")])
        [child] = source.create_steps([_step(stepped, "child", parent)])
        source.create_steps([_step(stepped, "grandchild", child)])
        yield Seeded(
            endpoints=endpoints,
            fresh_part=fresh,
            fresh_product=fresh_id,
            conflicting_part=conflicting,
            conflicting_product=conflicting_id,
            existing_destination_product=existing_id,
            stepped_result=stepped,
            plain_result=plain,
        )


def _invoke(args: List[str], prefect_api_url: str) -> Result:
    return CliRunner().invoke(cli, ["migrate", *args, "--prefect-api-url", prefect_api_url])


def _destination_results(seeded: Seeded) -> List[Dict[str, Any]]:
    client = TestMonitorClient(seeded.endpoints.destination)
    return list(
        client.query_records(
            "results", "workspace == @0", [seeded.endpoints.destination_workspace_id]
        )
    )


def _step_parents(seeded: Seeded, destination_result_id: str) -> Dict[str, Optional[str]]:
    """Return each destination step name mapped to its parent step name."""
    client = TestMonitorClient(seeded.endpoints.destination)
    steps = list(client.query_records("steps", "resultId == @0", [destination_result_id]))
    by_id = {step["stepId"]: step for step in steps}
    return {step["name"]: by_id.get(step.get("parentId"), {}).get("name") for step in steps}


@dataclass(frozen=True)
class PlannedRun:
    """Output of ``migrate plan``, destination results it left, and ``migrate apply``."""

    state: Path
    plan: Result
    results_after_plan: int
    apply: Result


@pytest.fixture(scope="module")
def planned_run(
    seeded: Seeded, test_prefect_server: str, tmp_path_factory: pytest.TempPathFactory
) -> Generator[PlannedRun, None, None]:
    """Plan a migration, then apply it, sharing both outputs across this module.

    Each live migration takes about a minute, so the tests below check different
    parts of one run instead of migrating separately. As a consequence:

    - The tests share destination state and must not change anything another
      test checks; ``test_resume_does_not_duplicate`` only adds a no-op resume.
    - A failed migration fails every test that uses this fixture, each
      reporting the same command output.
    """
    state = tmp_path_factory.mktemp("migration-state")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(STATE_DIR_ENV, str(state))
        patch.setattr(
            "slcli.migration.flows.migrate.select_users_task",
            lambda *_args: UserMigrationSelections(users=[]),
        )
        plan = _plan(seeded, test_prefect_server)
        results_after_plan = len(_destination_results(seeded))
        apply = _invoke(["apply", "--migration-id", _migration_id(plan)], test_prefect_server)
        yield PlannedRun(state, plan, results_after_plan, apply)


def _connection_args(seeded: Seeded) -> List[str]:
    return [
        "--source-profile",
        seeded.endpoints.source.profile_name,
        "--destination-profile",
        seeded.endpoints.destination.profile_name,
        "--workspace-mappings",
        f"{SOURCE_WORKSPACE}:{seeded.endpoints.destination_workspace}",
    ]


def _plan(seeded: Seeded, prefect_api_url: str) -> Result:
    plan = _invoke(["plan", *_connection_args(seeded)], prefect_api_url)
    assert plan.exit_code == 0, plan.output
    return plan


@pytest.fixture(scope="module")
def one_completed_migration_run(planned_run: PlannedRun) -> Result:
    """The ``migrate apply`` output of the module's planned run."""
    return planned_run.apply


def test_plan_writes_nothing_and_apply_uses_it(planned_run: PlannedRun) -> None:
    """Planning leaves the destination untouched; apply migrates the planned run."""
    assert "Apply the plan with: slcli migrate apply --migration-id" in planned_run.plan.output
    assert planned_run.results_after_plan == 0
    assert _migration_id(planned_run.apply) == _migration_id(planned_run.plan)


def _migration_id(result: Result) -> str:
    match = re.search(r"^Migration ID: (\S+)$", result.output, re.MULTILINE)
    assert match, result.output
    return match.group(1)


def test_summary_reports_migration_and_conflict(
    seeded: Seeded, one_completed_migration_run: Result
) -> None:
    """The run succeeds, reporting the conflicting product without failing."""
    assert one_completed_migration_run.exit_code == 0, one_completed_migration_run.output
    assert (
        "Products migrated: 1\n  Product conflicts: 1\n  Products failed: 0"
        in one_completed_migration_run.output
    )
    assert "Results migrated: 2\n  Results failed: 0" in one_completed_migration_run.output
    assert f"Conflict: product {seeded.conflicting_product}" in one_completed_migration_run.output


def test_products_migrate_except_conflicts(
    seeded: Seeded, one_completed_migration_run: Result
) -> None:
    """The fresh product is annotated; the existing destination product is unchanged."""
    client = TestMonitorClient(seeded.endpoints.destination)
    products = {
        p["partNumber"]: p
        for p in client.query_records(
            "products",
            "partNumber == @0 || partNumber == @1",
            [seeded.fresh_part, seeded.conflicting_part],
        )
    }

    fresh = products[seeded.fresh_part]
    assert fresh["workspace"] == seeded.endpoints.destination_workspace_id
    assert fresh["properties"][SOURCE_ID] == seeded.fresh_product
    assert fresh["properties"][MIGRATION_ID] == _migration_id(one_completed_migration_run)
    existing = products[seeded.conflicting_part]
    assert existing["id"] == seeded.existing_destination_product
    assert existing["name"] == "pre-existing"
    assert MIGRATION_ID not in existing["properties"]


def test_results_complete_with_step_tree(
    seeded: Seeded, one_completed_migration_run: Result
) -> None:
    """Both results migrate complete, keep part numbers, and drop file references."""
    results = {r["properties"][SOURCE_ID]: r for r in _destination_results(seeded)}

    assert set(results) == {seeded.stepped_result, seeded.plain_result}
    assert results[seeded.stepped_result]["partNumber"] == seeded.fresh_part
    assert results[seeded.plain_result]["partNumber"] == seeded.conflicting_part
    for result in results.values():
        assert result["properties"][STATUS] == COMPLETE
        assert not result.get("fileIds")
    assert _step_parents(seeded, results[seeded.stepped_result]["id"]) == {
        "parent": None,
        "child": "parent",
        "grandchild": "child",
    }


def test_resume_does_not_duplicate(
    seeded: Seeded, planned_run: PlannedRun, test_prefect_server: str
) -> None:
    """Resuming a finished run reuses completed batches instead of writing again."""
    before = len(_destination_results(seeded))
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(STATE_DIR_ENV, str(planned_run.state))
        rerun = _invoke(
            ["run", "--migration-id", _migration_id(planned_run.apply)], test_prefect_server
        )

    assert rerun.exit_code == 0, rerun.output
    assert "Results migrated: 2" in rerun.output
    assert len(_destination_results(seeded)) == before


def test_new_plan_leaves_out_what_earlier_migrations_created(
    seeded: Seeded, planned_run: PlannedRun, test_prefect_server: str
) -> None:
    """A second migration from the same source plans only what is not yet migrated."""
    before = _destination_results(seeded)
    discovery = (
        open_migration_run(_migration_id(planned_run.plan), planned_run.state).read_plan().discovery
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(STATE_DIR_ENV, str(planned_run.state))
        patch.setattr(
            discovery_flow, "report_missing_permissions_and_prompt_to_continue", lambda *_args: None
        )
        patch.setattr(
            discovery_flow, "discover_workspaces_task", lambda *_args: discovery.workspaces
        )
        patch.setattr(discovery_flow.discover_files_task, "fn", lambda *_args: discovery.files)
        patch.setattr(
            discovery_flow.discover_test_monitor_task, "fn", lambda *_args: discovery.test_monitor
        )
        patch.setattr(discovery_flow.discover_assets_task, "fn", lambda *_args: discovery.assets)
        patch.setattr(discovery_flow.discover_feeds_task, "fn", lambda *_args: discovery.feeds)
        patch.setattr(
            "slcli.migration.flows.migrate.select_users_task",
            lambda *_args: UserMigrationSelections(users=[]),
        )
        replan = _plan(seeded, test_prefect_server)
        apply = _invoke(["apply", "--migration-id", _migration_id(replan)], test_prefect_server)

    assert apply.exit_code == 0, apply.output
    assert (
        "Products: 1\n  Previously migrated products: 1\n"
        "  Terminal results: 0\n  Previously migrated results: 2"
    ) in replan.output
    assert _destination_results(seeded) == before


def test_diff_finds_only_the_product_that_conflicted(
    seeded: Seeded, planned_run: PlannedRun, test_prefect_server: str
) -> None:
    """Migrated results and their steps match; the conflicting product was never migrated."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(STATE_DIR_ENV, str(planned_run.state))
        diff = _invoke(["diff", *_connection_args(seeded)], test_prefect_server)

    # Other modules may leave files in the shared destination workspace, so only
    # Test Monitor findings are checked: the pre-existing product and nothing about results.
    lines = diff.output.splitlines()
    assert (diff.exit_code, "  Test Monitor results:" in lines) == (1, False), diff.output
    assert {
        "  Test Monitor products:",
        f"    {seeded.conflicting_part} ({SOURCE_WORKSPACE}): only in source",
    } <= set(lines), diff.output
    assert any(
        line.startswith("Compared ")
        and f"2 products, 2 results) from {seeded.endpoints.source.hostname}." in line
        for line in lines
    ), diff.output
