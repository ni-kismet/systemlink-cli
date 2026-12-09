"""Tests for shared CLI utility behavior."""

from string import ascii_letters, digits
from typing import Any, Dict, List
from unittest.mock import Mock

import click
import pytest
from hypothesis import given, strategies as st

from slcli.cli_utils import (
    build_query_params,
    confirm_bulk_operation,
    confirmation_option,
    handle_pagination,
    is_interactive_environment,
    paginate_list_output,
)


@pytest.mark.parametrize("answer", ["y", "n"])
def test_confirmation_option_preserves_interactive_consent(answer: str, monkeypatch: Any) -> None:
    """Interactive users can accept or decline without executing on refusal."""
    from click.testing import CliRunner

    monkeypatch.setattr("slcli.cli_utils.is_interactive_environment", lambda: True)
    invoked = Mock()

    @click.command()
    @confirmation_option("Delete this resource?")
    def command() -> None:
        invoked()

    result = CliRunner().invoke(command, input=f"{answer}\n")
    assert result.exit_code == (0 if answer == "y" else 1)
    assert invoked.call_count == (1 if answer == "y" else 0)


def test_confirmation_option_rejects_piped_consent_in_ci(monkeypatch: Any) -> None:
    """A piped yes cannot bypass the non-interactive guard under pytest."""
    from click.testing import CliRunner

    monkeypatch.setenv("CI", "true")
    invoked = Mock()

    @click.command()
    @confirmation_option("Delete this resource?")
    def command() -> None:
        invoked()

    result = CliRunner().invoke(command, input="y\n")
    assert result.exit_code == 2
    assert "pass --yes" in result.output
    invoked.assert_not_called()


def test_bulk_confirmation_requires_explicit_noninteractive_consent(monkeypatch: Any) -> None:
    """The shared confirmation helper never prompts when automation lacks consent."""
    monkeypatch.setenv("SLCLI_NON_INTERACTIVE", "true")
    prompt = Mock(side_effect=AssertionError("Must not prompt"))
    monkeypatch.setattr("slcli.cli_utils.click.confirm", prompt)
    with pytest.raises(SystemExit) as result:
        confirm_bulk_operation("delete", "record", 2)
    assert result.value.code == 2
    assert confirm_bulk_operation("delete", "record", 2, force=True)
    assert not confirm_bulk_operation("delete", "record", 0, force=True)


def test_noninteractive_table_stops_after_one_page(monkeypatch: Any, capsys: Any) -> None:
    """Captured table output has one page and a remaining-results notice on stderr."""
    monkeypatch.setenv("SLCLI_NON_INTERACTIVE", "true")
    paginate_list_output([{"id": str(i)} for i in range(3)], page_size=1)
    output = capsys.readouterr()
    assert output.out.strip() == "{'id': '0'}"
    assert "Showing 1 of 3" in output.err


@given(
    raw_filters=st.dictionaries(
        keys=st.text(alphabet=ascii_letters + digits + "_", min_size=1, max_size=10),
        values=st.one_of(
            st.none(),
            st.booleans(),
            st.integers(min_value=-100, max_value=100),
            st.text(max_size=20),
        ),
        max_size=10,
    ),
    sort_by=st.one_of(st.none(), st.text(max_size=20)),
    sort_order=st.sampled_from(("asc", "desc")),
    page_size=st.one_of(st.none(), st.integers(min_value=1, max_value=100)),
    page=st.one_of(st.none(), st.integers(min_value=0, max_value=100)),
)
def test_build_query_params_preserves_generated_options(
    raw_filters: Dict[str, Any],
    sort_by: str | None,
    sort_order: str,
    page_size: int | None,
    page: int | None,
) -> None:
    """Query parameters preserve falsy filters and compute zero-based offsets."""
    filters = {f"filter_{key}": value for key, value in raw_filters.items()}

    params = build_query_params(filters, sort_by, sort_order, page_size, page)

    expected_params = {key: value for key, value in filters.items() if value is not None}
    if sort_by:
        expected_params["sortBy"] = sort_by
        expected_params["sortOrder"] = sort_order
    if page_size is not None:
        expected_params["take"] = page_size
    if page is not None:
        expected_params["skip"] = page * (page_size or 100)
    assert params == expected_params


@given(
    item_ids=st.lists(st.integers(min_value=-100, max_value=100), max_size=40),
    page_size=st.integers(min_value=1, max_value=10),
    max_items=st.one_of(st.none(), st.integers(min_value=1, max_value=50)),
)
def test_handle_pagination_preserves_items_and_respects_limit(
    item_ids: List[int], page_size: int, max_items: int | None
) -> None:
    """Pagination returns records in order, honors limits, and advances offsets."""
    items = [{"id": item_id} for item_id in item_ids]
    request_params: List[Dict[str, int]] = []

    def get_page(url: str, params: Dict[str, int]) -> Mock:
        assert url == "https://example.test/resources"
        request_params.append(dict(params))
        response = Mock()
        start = params["skip"]
        response.json.return_value = {"items": items[start : start + page_size]}
        return response

    session: Any = Mock()
    session.get.side_effect = get_page
    expected_items = items if max_items is None else items[:max_items]

    result = handle_pagination(
        session,
        "https://example.test/resources",
        page_size=page_size,
        max_items=max_items,
    )

    assert result == expected_items
    assert request_params
    assert request_params == [
        {"take": page_size, "skip": index * page_size} for index in range(len(request_params))
    ]


@pytest.mark.parametrize("items", [[], [{"id": "1"}, {"id": "2"}]])
def test_json_output_is_complete_and_prompt_free(
    monkeypatch: Any, capsys: Any, items: list
) -> None:
    """Machine output is a single array even when its size exceeds a display page."""
    import json

    monkeypatch.setenv("SLCLI_NON_INTERACTIVE", "true")
    paginate_list_output(items, page_size=1, format_output="json")
    output = capsys.readouterr()
    assert json.loads(output.out) == items
    assert not output.err


@pytest.mark.parametrize("page_size", [0, -1])
def test_paginate_list_output_rejects_nonpositive_page_size(page_size: int) -> None:
    """Direct helper callers cannot enter a non-advancing pagination loop."""
    with pytest.raises(SystemExit) as result:
        paginate_list_output([{"id": "1"}], page_size=page_size)
    assert result.value.code == 2


def test_is_interactive_environment_honors_explicit_override(monkeypatch: Any) -> None:
    """The explicit non-interactive flag takes precedence over other signals."""
    monkeypatch.setenv("SLCLI_NON_INTERACTIVE", "TRUE")
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "test_is_interactive_environment")

    assert is_interactive_environment() is False


def test_is_interactive_environment_rejects_ci_even_under_pytest(monkeypatch: Any) -> None:
    """Pytest does not override non-interactive CI detection."""
    monkeypatch.delenv("SLCLI_NON_INTERACTIVE", raising=False)
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "test_is_interactive_environment")

    assert is_interactive_environment() is False


def test_is_interactive_environment_rejects_piped_pytest(monkeypatch: Any) -> None:
    """Pytest does not make piped input and output interactive."""
    monkeypatch.delenv("SLCLI_NON_INTERACTIVE", raising=False)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "test_is_interactive_environment")
    monkeypatch.setattr("slcli.cli_utils.sys.stdin", Mock(isatty=lambda: False))
    monkeypatch.setattr("slcli.cli_utils.sys.stdout", Mock(isatty=lambda: True))

    assert is_interactive_environment() is False


def test_paginate_list_output_uses_configured_page_size_in_prompt(monkeypatch: Any) -> None:
    """Pagination prompts should describe the actual page size being fetched."""
    monkeypatch.delenv("SLCLI_NON_INTERACTIVE", raising=False)
    monkeypatch.setattr("slcli.cli_utils.is_interactive_environment", lambda: True)
    prompt_messages: List[str] = []

    class Prompt:
        def ask(self) -> bool:
            return False

    def confirm(message: str, default: bool = True) -> Prompt:
        prompt_messages.append(message)
        return Prompt()

    monkeypatch.setattr("slcli.cli_utils.questionary.confirm", confirm)

    paginate_list_output([{"id": str(index)} for index in range(11)], page_size=10)

    assert prompt_messages == ["Show next 10 results?"]
