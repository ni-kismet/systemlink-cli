"""Unit tests for the SystemLink notebook helper."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from slcli.notebook_click import PREDEFINED_NOTEBOOK_INTERFACES
from slcli.skills.slcli.scripts.notebook_helper import (
    INTERFACE_INPUTS,
    build_notebook,
    main,
    validate_notebook,
)


def make_notebook(
    papermill: dict[str, Any],
    systemlink: dict[str, Any],
    parameter_source: str,
    output_source: str = 'sb.glue("result", [{"id": "my_output"}])\n',
) -> dict[str, Any]:
    """Build a minimal notebook with a parameters cell and an output cell."""
    return {
        "cells": [
            {
                "cell_type": "code",
                "metadata": {
                    "papermill": {"parameters": papermill},
                    "systemlink": systemlink,
                    "tags": ["parameters"],
                },
                "source": parameter_source,
            },
            {"cell_type": "code", "metadata": {}, "source": output_source},
        ],
        "nbformat": 4,
        "nbformat_minor": 5,
    }


def make_demo_notebook(**papermill_overrides: Any) -> dict[str, Any]:
    """Build a notebook matching the published papermill demo structure."""
    papermill = {"my_input": "", "my_enum": "Day", "my_query": 'startedWithin <= "30.0:0:0"'}
    papermill.update(papermill_overrides)
    systemlink = {
        "namespaces": ["ni-testmanagement"],
        "outputs": [{"display_name": "My Output", "id": "my_output", "type": "data_frame"}],
        "parameters": [
            {"display_name": "My Input", "id": "my_input", "type": "string"},
            {
                "display_name": "My Enum",
                "id": "my_enum",
                "options": ["Day", "System"],
                "type": "string",
            },
            {
                "default_display": {"products_filter": [], "results_filter": []},
                "display_name": "My Query",
                "id": "my_query",
                "type": "test_monitor_result_query",
            },
        ],
        "version": 2,
    }
    source = "".join(f"{name} = {value!r}\n" for name, value in papermill.items())
    return make_notebook(papermill, systemlink, source)


def test_validate_accepts_demo_structure_and_warns_on_default_outside_options() -> None:
    """A demo-shaped notebook is valid; an enum default outside its options warns."""
    assert validate_notebook(make_demo_notebook()) == ([], [])

    errors, warnings = validate_notebook(make_demo_notebook(my_enum="test2"))

    assert errors == []
    assert any("'test2' is not one of the options" in warning for warning in warnings)


def test_validate_reports_misaligned_metadata() -> None:
    """Mismatched papermill, systemlink, and code-cell declarations are errors."""
    notebook = make_notebook(
        papermill={"count": "5"},
        systemlink={
            "outputs": [{"display_name": "Total", "id": "total", "type": "scalar"}],
            "parameters": [
                {"display_name": "Count", "id": "count", "type": "integer"},
                {"display_name": "Missing", "id": "missing", "type": "string"},
                {"display_name": "Bad", "id": "bad", "type": "datetime"},
            ],
            "version": 2,
        },
        parameter_source="count = 5\n",
        output_source='sb.glue("total", 1)\n',
    )

    errors, warnings = validate_notebook(notebook)

    assert "papermill.parameters['count'] default '5' does not match type 'integer'" in errors
    assert "papermill.parameters is missing 'missing'" in errors
    assert "parameters cell does not assign a default to 'missing'" in errors
    assert any(error.startswith("systemlink.parameters[2].type must be one of") for error in errors)
    assert 'outputs are declared but no cell calls sb.glue("result", ...)' in warnings


@pytest.mark.parametrize(
    "parameter_source",
    ["count = 8\n", 'count = "eight"\n', "count = 3.0\n"],
)
def test_validate_rejects_parameter_cell_defaults_that_differ(
    parameter_source: str,
) -> None:
    """Literal parameter defaults must match papermill metadata in value and type."""
    notebook = make_notebook(
        papermill={"count": 3},
        systemlink={
            "parameters": [{"display_name": "Count", "id": "count", "type": "integer"}],
            "version": 2,
        },
        parameter_source=parameter_source,
    )

    errors, _ = validate_notebook(notebook)

    assert any("parameters cell default for 'count'" in error for error in errors)


def test_validate_warns_when_parameter_cell_default_is_not_literal() -> None:
    """Dynamic defaults are not executed and receive an explicit static-check warning."""
    notebook = make_notebook(
        papermill={"count": 3},
        systemlink={
            "parameters": [{"display_name": "Count", "id": "count", "type": "integer"}],
            "version": 2,
        },
        parameter_source='count = int("3")\n',
    )

    errors, warnings = validate_notebook(notebook)

    assert errors == []
    assert warnings == ["parameters cell default for 'count' cannot be checked statically"]


def test_validate_rejects_annotation_without_parameter_default() -> None:
    """A variable annotation alone does not provide a runtime parameter default."""
    notebook = make_notebook(
        papermill={"count": 3},
        systemlink={
            "parameters": [{"display_name": "Count", "id": "count", "type": "integer"}],
            "version": 2,
        },
        parameter_source="count: int\n",
    )

    errors, warnings = validate_notebook(notebook)

    assert "parameters cell does not assign a default to 'count'" in errors
    assert not warnings


def test_validate_detects_result_glue_calls_using_python_syntax() -> None:
    """Whitespace in a valid scrapbook call is accepted, but comments do not count."""
    notebook = make_notebook(
        papermill={},
        systemlink={
            "outputs": [{"display_name": "Output", "id": "my_output", "type": "scalar"}],
            "version": 2,
        },
        parameter_source="# no parameters\n",
        output_source='sb.glue ("result", [{"id": "my_output"}])\n',
    )

    assert validate_notebook(notebook) == ([], [])

    notebook["cells"][1]["source"] = '# sb.glue("result", result)\n'
    errors, warnings = validate_notebook(notebook)
    assert errors == []
    assert 'outputs are declared but no cell calls sb.glue("result", ...)' in warnings


def test_validate_treats_ipython_cell_magic_as_unknown_code() -> None:
    """An unparseable IPython magic cell does not cause a false missing-glue error."""
    notebook = make_notebook(
        papermill={},
        systemlink={
            "outputs": [{"display_name": "Output", "id": "my_output", "type": "scalar"}],
            "version": 2,
        },
        parameter_source="# no parameters\n",
        output_source='%%time\nsb.glue("result", [{"id": "my_output"}])\n',
    )

    errors, warnings = validate_notebook(notebook)

    assert errors == []
    assert warnings == ["code cell could not be parsed; scrapbook calls cannot be checked"]


def test_validate_checks_declared_output_ids_in_glued_result() -> None:
    """Direct literal output-ID mismatches are warnings, not errors."""
    notebook = make_notebook(
        papermill={},
        systemlink={
            "outputs": [{"display_name": "Total", "id": "total", "type": "scalar"}],
            "version": 2,
        },
        parameter_source="# no parameters\n",
        output_source=(
            "total = 5\n" 'sb.glue("result", [{"id": "count", "type": "scalar", "value": total}])\n'
        ),
    )

    errors, warnings = validate_notebook(notebook)

    assert errors == []
    assert "literal glued result is missing declared output id 'total'" in warnings


def test_validate_warns_when_glued_results_are_dynamic() -> None:
    """The validator reports when it cannot inspect dynamically built output IDs."""
    notebook = make_notebook(
        papermill={},
        systemlink={
            "outputs": [{"display_name": "Total", "id": "total", "type": "scalar"}],
            "version": 2,
        },
        parameter_source="# no parameters\n",
        output_source='sb.glue("result", build_results())\n',
    )

    errors, warnings = validate_notebook(notebook)

    assert errors == []
    assert warnings == [
        'the result passed to sb.glue("result", ...) is dynamic; '
        "output IDs cannot be checked statically"
    ]

    notebook["cells"][1]["source"] = 'result = result\nsb.glue("result", result)\n'
    errors, warnings = validate_notebook(notebook)
    assert errors == []
    assert warnings == [
        'the result passed to sb.glue("result", ...) is dynamic; '
        "output IDs cannot be checked statically"
    ]


@pytest.mark.parametrize(
    "output_source",
    [
        'result = []\nresult.append({"id": "total", "type": "scalar", "value": 5})\n'
        'sb.glue("result", result)\n',
        'result = [{"id": "total", "type": "scalar", "value": 5}]\n'
        'result += [{"id": "other", "type": "scalar", "value": 5}]\n'
        'sb.glue("result", result)\n',
        'result = [{"id": "total", "type": "scalar", "value": 5}]\n'
        'result[0] = {"id": "other", "type": "scalar", "value": 5}\n'
        'sb.glue("result", result)\n',
        'result = [{"id": "total", "type": "scalar", "value": 5}]\n'
        "if condition:\n"
        '    result = [{"id": "other", "type": "scalar", "value": 5}]\n'
        'sb.glue("result", result)\n',
        'result = []\nalias = result\nalias.append({"id": "total"})\n'
        'sb.glue("result", result)\n',
        'old = [{"id": "total"}]\nresult = old\nold = []\n' 'sb.glue("result", result)\n',
    ],
)
def test_validate_warns_when_result_literals_are_mutated_or_nested(
    output_source: str,
) -> None:
    """Result variables, including mutated or aliased ones, are advisory only."""
    notebook = make_notebook(
        papermill={},
        systemlink={
            "outputs": [{"display_name": "Total", "id": "total", "type": "scalar"}],
            "version": 2,
        },
        parameter_source="# no parameters\n",
        output_source=output_source,
    )

    errors, warnings = validate_notebook(notebook)

    assert errors == []
    assert warnings == [
        'the result passed to sb.glue("result", ...) is dynamic; '
        "output IDs cannot be checked statically"
    ]


def test_validate_boolean_dropdown_options() -> None:
    """Boolean parameters accept [true, false] options and reject other values."""

    def boolean_notebook(options: Any) -> dict[str, Any]:
        return make_notebook(
            papermill={"enabled": True},
            systemlink={
                "parameters": [
                    {
                        "display_name": "Enabled",
                        "id": "enabled",
                        "options": options,
                        "type": "boolean",
                    }
                ],
                "version": 2,
            },
            parameter_source="enabled = True\n",
        )

    assert validate_notebook(boolean_notebook([True, False])) == ([], [])
    errors, _ = validate_notebook(boolean_notebook(["true", "false"]))
    assert "systemlink.parameters['enabled'].options must be [true, false] for boolean" in errors


def test_validate_requires_parameters_tag() -> None:
    """Papermill cannot inject values without a cell tagged parameters."""
    notebook = make_demo_notebook()
    notebook["cells"][0]["metadata"]["tags"] = []

    assert validate_notebook(notebook) == (['no cell is tagged "parameters"'], [])


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        (None, "cells[0].metadata must be an object"),
        ({"tags": 1}, "cells[0].metadata.tags must be a list"),
        ({"tags": "parameters"}, "cells[0].metadata.tags must be a list"),
        ({"tags": None}, "cells[0].metadata.tags must be a list"),
    ],
)
def test_validate_reports_malformed_cell_metadata(metadata: Any, expected: str) -> None:
    """Malformed cell metadata and tags are reported rather than raising exceptions."""
    notebook = make_demo_notebook()
    notebook["cells"][0]["metadata"] = metadata

    errors, _ = validate_notebook(notebook)

    assert expected in errors
    assert 'no cell is tagged "parameters"' in errors


def test_validate_reports_malformed_metadata_alongside_parameters_cell() -> None:
    """Malformed metadata remains an error when another parameters cell exists."""
    notebook = make_demo_notebook()
    notebook["cells"].insert(0, {"cell_type": "code", "metadata": None})

    errors, _ = validate_notebook(notebook)

    assert errors == ["cells[0].metadata must be an object"]


@pytest.mark.parametrize("version", [[], {}, True, False, 2.0])
def test_validate_rejects_invalid_systemlink_version(version: Any) -> None:
    """Versions must be supported integers, not booleans or unhashable values."""
    notebook = make_demo_notebook()
    notebook["cells"][0]["metadata"]["systemlink"]["version"] = version

    errors, _ = validate_notebook(notebook)

    assert "systemlink.version must be one of [1, 2]" in errors


@pytest.mark.parametrize("output_type", [[], {}])
def test_validate_reports_invalid_output_type(output_type: Any) -> None:
    """Malformed output types produce metadata errors without crashing."""
    notebook = make_demo_notebook()
    notebook["cells"][0]["metadata"]["systemlink"]["outputs"][0]["type"] = output_type

    errors, _ = validate_notebook(notebook)

    assert "systemlink.outputs[0].type must be a non-empty string" in errors


@pytest.mark.parametrize(
    ("name", "output_type", "version", "should_fail"),
    [
        ("sb", "scalar", 2, True),
        ("sb", "scalar", 1, True),
        ("pd", "data_frame", 2, True),
        ("pd", "scalar", 2, False),
        ("pd", "data_frame", 1, False),
    ],
)
def test_scaffold_rejects_parameters_shadowing_required_output_imports(
    name: str, output_type: str, version: int, should_fail: bool
) -> None:
    """Generated code cannot use a parameter name as a required module alias."""
    spec = {
        "version": version,
        "parameters": [{"id": name, "type": "string"}],
        "outputs": [{"id": "total", "type": output_type}],
    }
    if should_fail:
        with pytest.raises(ValueError, match=f"parameter '{name}' conflicts"):
            build_notebook(spec)
    else:
        assert validate_notebook(build_notebook(spec))[0] == []


def test_main_init_reports_hidden_import_collision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Hidden parameters also cannot shadow generated imports during scaffolding."""
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(
        json.dumps({"hidden_parameters": {"sb": ""}, "outputs": [{"id": "total"}]}),
        encoding="utf-8",
    )
    notebook_path = tmp_path / "report.ipynb"
    monkeypatch.setattr(
        sys,
        "argv",
        ["notebook_helper.py", "init", "--spec", str(spec_path), "--output", str(notebook_path)],
    )

    assert main() == 1
    assert "parameter 'sb' conflicts with generated output code" in capsys.readouterr().err
    assert not notebook_path.exists()


def test_scaffold_checks_import_collisions_for_interface_outputs() -> None:
    """Interface-generated outputs participate in import collision checks."""
    spec = {"parameters": [{"id": "pd", "type": "string"}]}

    with pytest.raises(ValueError, match="parameter 'pd' conflicts"):
        build_notebook(spec, "Systems Grid")


def test_build_notebook_supports_scalar_parameter_types() -> None:
    """String, integer, float, and boolean parameters round-trip through validation."""
    spec = {
        "parameters": [
            {"id": "label", "display_name": "Label", "type": "string", "default": 'a "b"'},
            {"id": "count", "display_name": "Count", "type": "integer", "default": 3},
            {"id": "limit", "display_name": "Limit", "type": "float", "default": 1.5},
            {"id": "enabled", "display_name": "Enabled", "type": "boolean", "default": True},
            {"id": "query", "display_name": "Query", "type": "test_monitor_result_query"},
        ],
        "outputs": [{"id": "summary", "display_name": "Summary", "type": "data_frame"}],
    }

    notebook = build_notebook(spec)
    parameters_cell = notebook["cells"][3]
    source = "".join(parameters_cell["source"])
    namespace: dict[str, Any] = {}
    exec(source, namespace)  # noqa: S102 - generated literals only

    errors, warnings = validate_notebook(notebook)
    assert errors == []
    assert any("output IDs cannot be checked statically" in warning for warning in warnings)
    assert namespace["label"] == 'a "b"'
    assert namespace["count"] == 3
    assert namespace["limit"] == 1.5
    assert namespace["enabled"] is True
    query_parameter = parameters_cell["metadata"]["systemlink"]["parameters"][4]
    assert query_parameter["default_display"]["results_filter"][0]["queryOperandValue"] == 30


def test_build_notebook_does_not_apply_default_query_display_to_custom_query() -> None:
    """A custom query default does not get the unrelated 30-day query-builder display."""
    notebook = build_notebook(
        {
            "parameters": [
                {
                    "id": "query",
                    "display_name": "Query",
                    "type": "test_monitor_result_query",
                    "default": 'status.statusType == "PASSED"',
                }
            ]
        }
    )
    parameter = notebook["cells"][3]["metadata"]["systemlink"]["parameters"][0]

    assert "default_display" not in parameter
    errors, warnings = validate_notebook(notebook)
    assert errors == []
    assert any("default_display is missing" in warning for warning in warnings)


@pytest.mark.parametrize(
    ("interface", "expected_version", "expected_parameter"),
    [
        ("Work Item Automations", 1, ("work_item_ids", "string[]", [])),
        ("Specification Analysis", 2, ("spec_ids", "string[]", [])),
    ],
)
def test_build_notebook_adds_interface_inputs(
    interface: str, expected_version: int, expected_parameter: tuple[str, str, Any]
) -> None:
    """Interface presets add required inputs with matching papermill defaults."""
    notebook = build_notebook({}, interface)
    metadata = notebook["cells"][3]["metadata"]
    parameter_id, parameter_type, default = expected_parameter

    assert validate_notebook(notebook, interface) == ([], [])
    assert metadata["systemlink"]["version"] == expected_version
    parameter = metadata["systemlink"]["parameters"][0]
    assert (parameter["id"], parameter["type"]) == (parameter_id, parameter_type)
    assert metadata["papermill"]["parameters"][parameter_id] == default


def test_validate_interface_requirements() -> None:
    """Interface checks catch missing inputs, wrong types, versions, and outputs."""
    notebook = make_notebook(
        papermill={"work_item_ids": ""},
        systemlink={
            "parameters": [{"display_name": "Work items", "id": "work_item_ids", "type": "string"}],
            "version": 2,
        },
        parameter_source='work_item_ids = ""\n',
    )

    errors, _ = validate_notebook(notebook, "Work Item Automations")
    grid_errors, _ = validate_notebook(notebook, "Systems Grid")

    assert (
        "Work Item Automations requires parameter 'work_item_ids' to have type 'string[]'" in errors
    )
    assert "Work Item Automations requires systemlink.version 1" in errors
    assert "Systems Grid requires a data_frame output" in grid_errors
    assert validate_notebook(build_notebook({}, "Systems Grid"), "Systems Grid")[0] == []


def test_interfaces_match_cli_choices() -> None:
    """Helper interface names stay in sync with notebook manage --interface choices."""
    assert set(INTERFACE_INPUTS) == set(PREDEFINED_NOTEBOOK_INTERFACES)


def test_build_action_notebook_glues_encodable_placeholders() -> None:
    """Version 1 scaffolds glue labeled values that scrapbook can encode."""
    spec = {
        "outputs": [
            {"id": "total", "display_name": "Total", "type": "scalar"},
            {"id": "updated", "display_name": "Updated", "type": "string[]"},
        ]
    }

    notebook = build_notebook(spec, "Work Item Automations")
    output_source = "".join(notebook["cells"][-1]["source"])

    assert 'sb.glue("Total", 0)' in output_source
    assert 'sb.glue("Updated", [])' in output_source
    assert "None" not in output_source


def test_main_init_then_validate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The init command writes a notebook that the validate command accepts."""
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(
        json.dumps({"parameters": [{"id": "count", "display_name": "Count", "type": "integer"}]}),
        encoding="utf-8",
    )
    notebook_path = tmp_path / "nested" / "report.ipynb"

    monkeypatch.setattr(
        sys,
        "argv",
        ["notebook_helper.py", "init", "--spec", str(spec_path), "--output", str(notebook_path)],
    )
    assert main() == 0
    monkeypatch.setattr(sys, "argv", ["notebook_helper.py", "validate", str(notebook_path)])
    assert main() == 0

    notebook_path.write_text("{}", encoding="utf-8")
    assert main() == 1


def test_main_output_checks_warn_without_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Alternative glue-call spellings remain publishable, with an advisory warning."""
    notebook = make_notebook(
        papermill={},
        systemlink={
            "outputs": [{"display_name": "Total", "id": "total", "type": "scalar"}],
            "version": 2,
        },
        parameter_source="# no parameters\n",
        output_source='scrapbook.glue("result", [{"id": "total", "value": 5}])\n',
    )
    notebook_path = tmp_path / "report.ipynb"
    notebook_path.write_text(json.dumps(notebook), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["notebook_helper.py", "validate", str(notebook_path)])

    assert main() == 0
    assert "warning: outputs are declared but no cell calls" in capsys.readouterr().err
