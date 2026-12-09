"""Unit tests for workspace_utils.py — including profile default workspace fallback."""

from string import ascii_letters, digits
from typing import Any, Dict, List
from unittest.mock import patch

from hypothesis import given, strategies as st

from slcli.workspace_utils import (
    WORKSPACE_ALL,
    filter_by_workspace,
    get_effective_workspace,
    resolve_workspace_filter,
    resolve_workspace_id,
)

WORKSPACE_MAP: Dict[str, str] = {
    "ws-1": "Production",
    "ws-2": "Development",
}

ITEMS: List[Dict[str, Any]] = [
    {"id": "a", "name": "Item A", "workspace": "ws-1"},
    {"id": "b", "name": "Item B", "workspace": "ws-2"},
]


# ---------------------------------------------------------------------------
# filter_by_workspace
# ---------------------------------------------------------------------------


def test_filter_by_workspace_explicit_name() -> None:
    """Explicit workspace name filters to that workspace."""
    result = filter_by_workspace(ITEMS, "Production", WORKSPACE_MAP)
    assert len(result) == 1
    assert result[0]["id"] == "a"


def test_filter_by_workspace_explicit_id() -> None:
    """Explicit workspace ID filters to that workspace."""
    result = filter_by_workspace(ITEMS, "ws-2", WORKSPACE_MAP)
    assert len(result) == 1
    assert result[0]["id"] == "b"


@given(
    suffix=st.text(alphabet=ascii_letters + digits + "-_", max_size=20),
    by_name=st.booleans(),
    item_types=st.lists(
        st.sampled_from(("target_id", "other_id", "target_name", "other_name", "unknown")),
        max_size=30,
    ),
)
def test_filter_by_workspace_returns_matching_records_in_order(
    suffix: str, by_name: bool, item_types: List[str]
) -> None:
    """Filtering by ID or name preserves order and excludes other workspaces."""
    target_name = f"Target-{suffix}"
    other_name = f"Other-{suffix}"
    workspace_map = {"ws-target": target_name, "ws-other": other_name}
    item_workspaces = {
        "target_id": "ws-target",
        "other_id": "ws-other",
        "target_name": target_name,
        "other_name": other_name,
        "unknown": "ws-unmapped",
    }
    items = [
        {"id": index, "workspace": item_workspaces[item_type]}
        for index, item_type in enumerate(item_types)
    ]
    selected_workspace = target_name.swapcase() if by_name else "ws-target"
    expected_types = {"target_id", "target_name"} if by_name else {"target_id"}

    result = filter_by_workspace(items, selected_workspace, workspace_map)

    assert result == [
        item for item, item_type in zip(items, item_types) if item_type in expected_types
    ]


@given(suffix=st.text(alphabet=ascii_letters + digits + "-_", max_size=20))
def test_resolve_workspace_filter_matches_names_case_insensitively(suffix: str) -> None:
    """Workspace names resolve case-insensitively while IDs pass through."""
    workspace_map = {"ws-target": f"Target-{suffix}"}

    assert resolve_workspace_filter(f"target-{suffix}".swapcase(), workspace_map) == "ws-target"
    assert resolve_workspace_filter("ws-target", workspace_map) == "ws-target"


def test_filter_by_workspace_no_match_returns_empty() -> None:
    """Non-matching workspace name returns empty list."""
    result = filter_by_workspace(ITEMS, "Nonexistent", WORKSPACE_MAP)
    assert result == []


def test_filter_by_workspace_empty_no_profile_default_returns_all() -> None:
    """When no workspace is given and profile has no default, all items are returned."""
    with patch("slcli.workspace_utils.get_default_workspace", return_value=None):
        result = filter_by_workspace(ITEMS, "", WORKSPACE_MAP)
    assert result == ITEMS


def test_filter_by_workspace_empty_falls_back_to_profile_default() -> None:
    """When no workspace is given but profile has a default, it is applied."""
    with patch("slcli.workspace_utils.get_default_workspace", return_value="Development"):
        result = filter_by_workspace(ITEMS, "", WORKSPACE_MAP)
    assert len(result) == 1
    assert result[0]["id"] == "b"


def test_filter_by_workspace_none_falls_back_to_profile_default() -> None:
    """None workspace also triggers profile default fallback."""
    with patch("slcli.workspace_utils.get_default_workspace", return_value="Production"):
        result = filter_by_workspace(ITEMS, "", WORKSPACE_MAP)
    assert len(result) == 1
    assert result[0]["id"] == "a"


def test_filter_by_workspace_explicit_overrides_profile_default() -> None:
    """Explicit workspace takes precedence over profile default."""
    with patch("slcli.workspace_utils.get_default_workspace", return_value="Production"):
        result = filter_by_workspace(ITEMS, "Development", WORKSPACE_MAP)
    assert len(result) == 1
    assert result[0]["id"] == "b"


# ---------------------------------------------------------------------------
# resolve_workspace_id
# ---------------------------------------------------------------------------


def test_resolve_workspace_id_explicit_name() -> None:
    """Explicit workspace name resolves to ID."""
    with patch("slcli.workspace_utils.get_workspace_map", return_value=WORKSPACE_MAP):
        result = resolve_workspace_id("Production")
    assert result == "ws-1"


def test_resolve_workspace_id_explicit_id_passthrough() -> None:
    """Explicit workspace ID is returned as-is."""
    with patch("slcli.workspace_utils.get_workspace_map", return_value=WORKSPACE_MAP):
        result = resolve_workspace_id("ws-2")
    assert result == "ws-2"


def test_resolve_workspace_id_none_no_profile_returns_empty() -> None:
    """No workspace and no profile default returns empty string."""
    with patch("slcli.workspace_utils.get_default_workspace", return_value=None):
        result = resolve_workspace_id(None)
    assert result == ""


def test_resolve_workspace_id_none_falls_back_to_profile_default() -> None:
    """None workspace resolves via profile default."""
    with patch("slcli.workspace_utils.get_default_workspace", return_value="Development"):
        with patch("slcli.workspace_utils.get_workspace_map", return_value=WORKSPACE_MAP):
            result = resolve_workspace_id(None)
    assert result == "ws-2"


def test_resolve_workspace_id_empty_string_falls_back_to_profile_default() -> None:
    """Empty string workspace also triggers profile default fallback."""
    with patch("slcli.workspace_utils.get_default_workspace", return_value="Production"):
        with patch("slcli.workspace_utils.get_workspace_map", return_value=WORKSPACE_MAP):
            result = resolve_workspace_id("")
    assert result == "ws-1"


def test_resolve_workspace_id_explicit_overrides_profile_default() -> None:
    """Explicit workspace is used, profile default is not consulted."""
    with patch("slcli.workspace_utils.get_default_workspace") as mock_default:
        with patch("slcli.workspace_utils.get_workspace_map", return_value=WORKSPACE_MAP):
            result = resolve_workspace_id("Production")
    mock_default.assert_not_called()
    assert result == "ws-1"


# ---------------------------------------------------------------------------
# get_effective_workspace — sentinel "all"
# ---------------------------------------------------------------------------


def test_get_effective_workspace_explicit_value_returned() -> None:
    """Explicit workspace is returned unchanged."""
    with patch("slcli.workspace_utils.get_default_workspace", return_value="Production"):
        result = get_effective_workspace("Development")
    assert result == "Development"


def test_get_effective_workspace_none_falls_back_to_profile() -> None:
    """None falls back to the profile default."""
    with patch("slcli.workspace_utils.get_default_workspace", return_value="Production"):
        result = get_effective_workspace(None)
    assert result == "Production"


def test_get_effective_workspace_none_no_profile_returns_none() -> None:
    """None with no profile default returns None (no filter)."""
    with patch("slcli.workspace_utils.get_default_workspace", return_value=None):
        result = get_effective_workspace(None)
    assert result is None


def test_get_effective_workspace_all_sentinel_returns_none() -> None:
    """'all' sentinel bypasses profile default and returns None (no filter)."""
    with patch("slcli.workspace_utils.get_default_workspace", return_value="Production"):
        result = get_effective_workspace("all")
    assert result is None


def test_get_effective_workspace_all_sentinel_case_insensitive() -> None:
    """Sentinel is matched case-insensitively (ALL, All, all)."""
    with patch("slcli.workspace_utils.get_default_workspace", return_value="Production"):
        assert get_effective_workspace("ALL") is None
        assert get_effective_workspace("All") is None
        assert get_effective_workspace("aLl") is None


def test_get_effective_workspace_workspace_all_constant() -> None:
    """WORKSPACE_ALL constant equals the expected sentinel string."""
    assert WORKSPACE_ALL == "all"
