"""Tests for migration missing permission reporting."""

from unittest.mock import MagicMock

import click
import pytest

from slcli.migration.auth import report as authorization_report
from slcli.migration.auth.report import (
    MigrationPermissionReport,
    PermissionRequirement,
    _build_missing_permissions_message,
    _group_missing_permissions,
    _report_permission_findings,
    report_missing_permissions_and_prompt_to_continue,
)


def test_group_missing_permissions_empty_report() -> None:
    assert _group_missing_permissions(MigrationPermissionReport()) == {}


def _requirement(profile: str, workspace: str, action: str, resource: str) -> PermissionRequirement:
    return PermissionRequirement(
        profile, f"https://{profile}", workspace, f"{workspace}-id", action, resource
    )


src_global_tmquery_result = PermissionRequirement(
    "source", "https://source", "", "global", "testmonitor:Query", "Result"
)
src_star_tmquery_result = PermissionRequirement(
    "source", "https://source", "*", "*", "testmonitor:Query", "Result"
)
src_a_filequery_product = _requirement("source", "A", "file:Query", "Product")
src_a_filequery_result = _requirement("source", "A", "file:Query", "Result")
src_a_tmquery_product = _requirement("source", "A", "testmonitor:Query", "Product")
src_a_tmquery_result = _requirement("source", "A", "testmonitor:Query", "Result")
src_b_filequery_product = _requirement("source", "B", "file:Query", "Product")
src_b_filequery_result = _requirement("source", "B", "file:Query", "Result")
src_b_tmquery_product = _requirement("source", "B", "testmonitor:Query", "Product")
src_c_filequery_product = _requirement("source", "C", "file:Query", "Product")
src_c_tmquery_product = _requirement("source", "C", "testmonitor:Query", "Product")
dest_a_filequery_star = _requirement("destination", "A", "file:Query", "*")
dest_a_tmquery_star = _requirement("destination", "A", "testmonitor:Query", "*")
dest_a_tmquery_result = _requirement("destination", "A", "testmonitor:Query", "Result")

wildcard = PermissionRequirement("p1", "https://p1", "*", "*", "testmonitor:Query", "Result")
lab = PermissionRequirement("p1", "https://p1", "Lab", "id-1", "testmonitor:Query", "Result")
other_resource = PermissionRequirement(
    "p1", "https://p1", "Lab", "id-1", "testmonitor:Query", "Product"
)
other_action = PermissionRequirement(
    "p1", "https://p1", "Lab", "id-1", "testmonitor:Create", "Result"
)
other_profile = PermissionRequirement(
    "p2", "https://p2", "Lab", "id-1", "testmonitor:Query", "Result"
)


def test_group_missing_permissions_groups_by_profile_then_workspace_then_resource() -> None:
    report = MigrationPermissionReport(
        missing=(
            src_a_filequery_product,
            src_a_filequery_result,
            src_a_tmquery_product,
            src_a_tmquery_result,
            dest_a_filequery_star,
            dest_a_tmquery_star,
        )
    )
    assert _group_missing_permissions(report) == {
        ("source", "https://source"): {
            frozenset({"A-id"}): {
                "Product": [src_a_filequery_product, src_a_tmquery_product],
                "Result": [src_a_filequery_result, src_a_tmquery_result],
            },
        },
        ("destination", "https://destination"): {
            frozenset({"A-id"}): {"*": [dest_a_filequery_star, dest_a_tmquery_star]},
        },
    }


def test_group_missing_permissions_groups_workspaces_with_identical_set_of_missing_requirements() -> (
    None
):
    report = MigrationPermissionReport(
        missing=(
            src_a_filequery_product,
            src_b_filequery_product,
            src_c_filequery_product,
            src_c_tmquery_product,
        )
    )
    assert _group_missing_permissions(report) == {
        ("source", "https://source"): {
            frozenset({"A-id", "B-id"}): {
                "Product": [src_a_filequery_product, src_b_filequery_product],
            },
            frozenset({"C-id"}): {
                "Product": [src_c_filequery_product, src_c_tmquery_product],
            },
        },
    }


def test_group_missing_permissions_does_not_group_global_scope_with_other_workspaces() -> None:
    report = MigrationPermissionReport(missing=(src_global_tmquery_result, src_a_tmquery_result))

    assert _group_missing_permissions(report) == {
        ("source", "https://source"): {
            frozenset({"global"}): {"Result": [src_global_tmquery_result]},
            frozenset({"A-id"}): {"Result": [src_a_tmquery_result]},
        }
    }


def test_group_missing_permissions_omits_duplicates() -> None:
    report = MigrationPermissionReport(
        missing=(
            src_a_tmquery_result,
            src_a_filequery_result,
            _requirement(
                "source", "A", "testmonitor:Query", "Result"
            ),  # duplicate of src_a_tmquery_result
        )
    )

    assert _group_missing_permissions(report) == {
        ("source", "https://source"): {
            frozenset({"A-id"}): {
                "Result": [src_a_tmquery_result, src_a_filequery_result],
            },
        }
    }


def test_group_missing_permissions_omits_reqs_covered_by_other_wildcard_workspace_req() -> None:
    report = MigrationPermissionReport(
        missing=(
            src_star_tmquery_result,
            src_a_tmquery_result,  # only this one gets omitted
            src_a_filequery_result,
            src_a_tmquery_product,
            dest_a_tmquery_result,
        )
    )

    assert _group_missing_permissions(report) == {
        ("source", "https://source"): {
            frozenset({"*"}): {"Result": [src_star_tmquery_result]},
            frozenset({"A-id"}): {
                "Product": [src_a_tmquery_product],
                "Result": [src_a_filequery_result],
            },
        },
        ("destination", "https://destination"): {
            frozenset({"A-id"}): {"Result": [dest_a_tmquery_result]},
        },
    }


def test_build_missing_permission_message_formats_table_correctly() -> None:
    source_url = "https://source.example.systemlink.company.com"
    destination_url = "https://destination.example.systemlink.company.com"
    report = MigrationPermissionReport(
        missing=(
            PermissionRequirement("source", source_url, "Lab", "Lab-id", "file:Query"),
            PermissionRequirement("source", source_url, "QA", "QA-id", "file:Query"),
            PermissionRequirement("source", source_url, "Prod", "prod-id", "file:Download"),
            PermissionRequirement("source", source_url, "Prod", "prod-id", "file:Query"),
            PermissionRequirement(
                "source",
                source_url,
                "Prod",
                "prod-id",
                "testmonitor:Query",
                "Result",
            ),
            PermissionRequirement(
                "source", source_url, "Prod", "prod-id", "testmonitor:Query", "Product"
            ),
            PermissionRequirement("destination", destination_url, "*", "*", "file:Upload"),
            PermissionRequirement("destination", destination_url, "Lab", "Lab-id", "file:Upload"),
            PermissionRequirement("destination", destination_url, "QA", "QA-id", "file:Query"),
        )
    )

    message = _build_missing_permissions_message(report)
    assert message == (
        "The following permissions are required but missing:\n"
        "\n"
        "    WORKSPACE SCOPES  RESOURCE  ACTIONS\n"
        "    ----------------  --------  -------\n"
        'On "source" (https://source.example.systemlink.company.com)\n'
        "    Lab, QA           *         file:Query\n"
        "    Prod              *         file:Download, file:Query\n"
        "    Prod              Product   testmonitor:Query\n"
        "    Prod              Result    testmonitor:Query\n"
        "\n"
        'On "destination" (https://destination.example.systemlink.company.com)\n'
        "    *                 *         file:Upload\n"
        "    QA                *         file:Query"
    )


def test_build_missing_permission_message_strips_system_url_credentials() -> None:
    report = MigrationPermissionReport(
        missing=(
            PermissionRequirement(
                "source",
                "https://username:password@example.com",
                "Lab",
                "lab-id",
                "file:Query",
            ),
        )
    )

    message = _build_missing_permissions_message(report)

    assert 'On "source" (https://example.com)' in message
    assert "username" not in message
    assert "password" not in message


def test_build_missing_permissions_message_wraps_scopes_and_actions_columns() -> None:
    source_url = "https://source.example.systemlink.company.com"
    scopes = (
        "Lab",
        "Production",
        "Quality Assurance Workspace",
        "Research",
    )
    actions = ("file:Download", "file:Query", "file:Upload", "file:Delete")
    report = MigrationPermissionReport(
        missing=tuple(
            PermissionRequirement("source", source_url, scope, f"id-{index}", action, "Result")
            for index, scope in enumerate(scopes)
            for action in actions
        )
        + tuple(
            PermissionRequirement("source", source_url, scope, f"id-{index}", "testmonitor:Query")
            for index, scope in enumerate(scopes)
        )
    )

    assert _build_missing_permissions_message(report) == (
        "The following permissions are required but missing:\n"
        "\n"
        "    WORKSPACE SCOPES                    RESOURCE  ACTIONS\n"
        "    ----------------------------------  --------  -------\n"
        'On "source" (https://source.example.systemlink.company.com)\n'
        "    Lab, Production, Quality Assurance  *         testmonitor:Query\n"
        "    Workspace, Research\n"
        "    Lab, Production, Quality Assurance  Result    file:Download, file:Query, file:Upload,\n"
        "    Workspace, Research                           file:Delete"
    )


def test_build_missing_permissions_message_sorts_global_scope_first_and_formats_it_correctly() -> (
    None
):
    report = MigrationPermissionReport(
        missing=(
            PermissionRequirement("p", "https://p", "Alpha", "id-1", "file:Read"),
            PermissionRequirement("p", "https://p", "*", "*", "file:Query"),
            PermissionRequirement("p", "https://p", "", "global", "user:Read"),
        )
    )

    assert _build_missing_permissions_message(report) == (
        "The following permissions are required but missing:\n"
        "\n"
        "    WORKSPACE SCOPES  RESOURCE  ACTIONS\n"
        "    ----------------  --------  -------\n"
        'On "p" (https://p)\n'
        "    N/A (global)      *         user:Read\n"
        "    *                 *         file:Query\n"
        "    Alpha             *         file:Read"
    )


def test_report_permission_findings_throws_and_prints_to_console(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = MigrationPermissionReport(
        missing=(PermissionRequirement("source", "https://one", "Lab", "id-1", "file:Query"),)
    )
    message = _build_missing_permissions_message(report)
    echo = MagicMock()
    monkeypatch.setattr(click, "echo", echo)

    with pytest.raises(click.ClickException, match="required permissions are missing"):
        _report_permission_findings(report)

    echo.assert_called_once_with(message, err=True)


@pytest.mark.parametrize("continue_anyway", [True, False])
def test_missing_permissions_prompt_before_continuing(
    monkeypatch: pytest.MonkeyPatch, continue_anyway: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    report = MigrationPermissionReport(
        missing=(PermissionRequirement("source", "https://one", "Lab", "id-1", "file:Query"),)
    )
    monkeypatch.setattr(authorization_report, "is_interactive_environment", lambda: True)
    confirm = MagicMock(return_value=continue_anyway)
    monkeypatch.setattr(click, "confirm", confirm)

    if continue_anyway:
        _report_permission_findings(report)
    else:
        with pytest.raises(click.ClickException, match="required permissions are missing"):
            _report_permission_findings(report)

    assert "file:Query" in capsys.readouterr().err
    confirm.assert_called_once_with("Continue migration anyway?", default=False)


@pytest.mark.parametrize("continue_anyway", [True, False])
def test_failed_permission_check_prompts_before_continuing(
    monkeypatch: pytest.MonkeyPatch,
    continue_anyway: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    error = RuntimeError("authorization service unavailable")
    check = MagicMock(side_effect=error)
    monkeypatch.setattr(authorization_report, "is_interactive_environment", lambda: True)
    confirm = MagicMock(return_value=continue_anyway)
    monkeypatch.setattr(click, "confirm", confirm)

    if continue_anyway:
        report_missing_permissions_and_prompt_to_continue(check)
    else:
        with pytest.raises(RuntimeError, match="authorization service unavailable") as raised:
            report_missing_permissions_and_prompt_to_continue(check)
        assert raised.value is error

    assert f"An error occurred while checking permissions: {error}" in capsys.readouterr().err
    confirm.assert_called_once_with("Continue migration anyway?", default=False)


def test_failed_permission_check_without_terminal_does_not_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = RuntimeError("authorization service unavailable")
    monkeypatch.setattr(authorization_report, "is_interactive_environment", lambda: False)
    confirm = MagicMock()
    monkeypatch.setattr(click, "confirm", confirm)

    with pytest.raises(RuntimeError, match="authorization service unavailable") as raised:
        report_missing_permissions_and_prompt_to_continue(MagicMock(side_effect=error))

    assert raised.value is error
    confirm.assert_not_called()


def test_missing_permissions_without_terminal_does_not_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = MigrationPermissionReport(
        missing=(PermissionRequirement("source", "https://one", "Lab", "id-1", "file:Query"),)
    )
    monkeypatch.setattr(authorization_report, "is_interactive_environment", lambda: False)
    confirm = MagicMock()
    monkeypatch.setattr(click, "confirm", confirm)

    with pytest.raises(click.ClickException, match="required permissions are missing"):
        report_missing_permissions_and_prompt_to_continue(lambda: report)

    confirm.assert_not_called()


def test_cancelled_permission_check_is_not_bypassed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(authorization_report, "is_interactive_environment", lambda: True)
    confirm = MagicMock(return_value=True)
    monkeypatch.setattr(click, "confirm", confirm)

    with pytest.raises(click.Abort):
        report_missing_permissions_and_prompt_to_continue(MagicMock(side_effect=click.Abort()))

    confirm.assert_not_called()


def test_successful_permission_check_does_not_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(authorization_report, "is_interactive_environment", lambda: True)
    confirm = MagicMock()
    monkeypatch.setattr(click, "confirm", confirm)

    report_missing_permissions_and_prompt_to_continue(lambda: MigrationPermissionReport())

    confirm.assert_not_called()


def test_report_permission_findings_prints_warning_if_none_missing_but_flag_set_in_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = MigrationPermissionReport(might_silently_omit_workspaces=True)
    echo = MagicMock()
    monkeypatch.setattr(click, "echo", echo)

    _report_permission_findings(report)

    echo.assert_called_once_with(
        'Warning: the source profile lacks generic ("*") workspace read access, '
        "and explicit workspace mappings were not provided; inaccessible workspaces "
        "will be silently omitted from migration."
    )


@pytest.mark.parametrize("continue_anyway", [True, False])
def test_workspace_omission_warning_after_missing_permissions(
    monkeypatch: pytest.MonkeyPatch, continue_anyway: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    report = MigrationPermissionReport(
        missing=(PermissionRequirement("source", "https://one", "Lab", "id-1", "file:Query"),),
        might_silently_omit_workspaces=True,
    )
    monkeypatch.setattr(authorization_report, "is_interactive_environment", lambda: True)
    monkeypatch.setattr(click, "confirm", lambda *args, **kwargs: continue_anyway)

    if continue_anyway:
        _report_permission_findings(report)
    else:
        with pytest.raises(click.ClickException, match="required permissions are missing"):
            _report_permission_findings(report)

    captured = capsys.readouterr()
    assert "file:Query" in captured.err
    assert ("inaccessible workspaces" in captured.out) == continue_anyway
