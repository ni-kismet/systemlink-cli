"""Tests for E2E configuration loading behavior."""

import importlib
import json
import subprocess
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

e2e_conftest: Any = importlib.import_module("tests.e2e.conftest")


def _load_fixture_config() -> Dict[str, Any]:
    """Call the underlying E2E config fixture function."""
    fixture_function = getattr(e2e_conftest.e2e_config, "__wrapped__")
    return fixture_function(None)


def test_e2e_config_env_overrides_multi_platform_values(monkeypatch: Any) -> None:
    """Environment overrides apply when the config contains platform sections."""
    monkeypatch.setattr(
        e2e_conftest,
        "_load_config_file",
        lambda: {"sle": {"base_url": "https://example.invalid"}, "timeout": 30, "cleanup": True},
    )
    monkeypatch.setenv("SLCLI_E2E_TIMEOUT", "120")
    monkeypatch.setenv("SLCLI_E2E_CLEANUP", "false")

    config = _load_fixture_config()

    assert config["timeout"] == 120
    assert config["cleanup"] is False


def test_e2e_config_uses_flat_file_workspace(monkeypatch: Any) -> None:
    """A workspace specified in the local config is not replaced by the default."""
    monkeypatch.delenv("SLCLI_E2E_BASE_URL", raising=False)
    monkeypatch.delenv("SLCLI_E2E_API_KEY", raising=False)
    monkeypatch.delenv("SLCLI_E2E_WORKSPACE", raising=False)
    monkeypatch.setattr(
        e2e_conftest,
        "_load_config_file",
        lambda: {
            "base_url": "https://example.invalid",
            "api_key": "test",
            "workspace": "SLCLI-Test",
        },
    )

    assert _load_fixture_config()["workspace"] == "SLCLI-Test"


def test_sls_replay_config_does_not_use_live_credentials(monkeypatch: Any) -> None:
    """Replay redirects the SLS runner while leaving SLE configuration intact."""
    monkeypatch.setattr(
        e2e_conftest,
        "_load_config_file",
        lambda: {
            "sls": {"base_url": "https://example.invalid", "api_key": "live", "workspace": "Lab"},
            "sle": {"base_url": "https://sle.invalid", "api_key": "sle-key"},
        },
    )
    fake = SimpleNamespace(fake=SimpleNamespace(base_url="http://127.0.0.1:1234"))
    fixture_function = getattr(e2e_conftest.e2e_config, "__wrapped__")

    config = fixture_function(fake)

    assert config["sls"] == {
        "base_url": "http://127.0.0.1:1234",
        "api_key": "replay",
        "workspace": "Lab",
    }
    assert config["sle"]["api_key"] == "sle-key"


def test_sls_replay_config_without_platform_settings(monkeypatch: Any) -> None:
    """Replay works without a config file or legacy environment variables."""
    for key in ("SLCLI_E2E_BASE_URL", "SLCLI_E2E_API_KEY", "SLCLI_E2E_WORKSPACE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(e2e_conftest, "_load_config_file", lambda: {"timeout": 30})
    fake = SimpleNamespace(fake=SimpleNamespace(base_url="http://127.0.0.1:1234"))
    fixture_function = getattr(e2e_conftest.e2e_config, "__wrapped__")

    config = fixture_function(fake)

    assert config["sls"] == {"base_url": "http://127.0.0.1:1234", "api_key": "replay"}
    assert config["timeout"] == 30


@pytest.mark.parametrize(
    ("file_config", "env_var"),
    [
        ({"workspace": "Lab"}, None),
        ({"base_url": "https://example.invalid"}, None),
        ({"sls": {"workspace": "Lab"}, "workspace": "Other"}, None),
        ({}, "SLCLI_E2E_WORKSPACE"),
        ({}, "SLCLI_E2E_BASE_URL"),
        ({}, "SLCLI_E2E_API_KEY"),
        ({"sls": {"workspace": "Lab"}}, "SLCLI_E2E_WORKSPACE"),
    ],
)
def test_sls_record_replay_rejects_flat_config(
    monkeypatch: Any, file_config: Dict[str, Any], env_var: Optional[str]
) -> None:
    """Record/replay fails instead of silently ignoring flat configuration."""
    for key in ("SLCLI_E2E_BASE_URL", "SLCLI_E2E_API_KEY", "SLCLI_E2E_WORKSPACE"):
        monkeypatch.delenv(key, raising=False)
    if env_var is not None:
        monkeypatch.setenv(env_var, "legacy-value")
    monkeypatch.setattr(e2e_conftest, "_load_config_file", lambda: file_config)
    fake = SimpleNamespace(fake=SimpleNamespace(base_url="http://127.0.0.1:1234"))
    fixture_function = getattr(e2e_conftest.e2e_config, "__wrapped__")

    with pytest.raises(pytest.UsageError, match="does not support flat E2E configuration"):
        fixture_function(fake)


def test_sls_replay_requires_explicit_platform(monkeypatch: Any) -> None:
    """Replay cannot accidentally use a live server through auto selection."""
    monkeypatch.setenv("SLCLI_E2E_SLS_MODE", "replay")
    monkeypatch.setattr(e2e_conftest, "_get_requested_platform", lambda _: "auto")
    fixture_function = getattr(e2e_conftest.sls_replay_server, "__wrapped__")

    with pytest.raises(pytest.UsageError, match="requires --e2e-platform sls"):
        next(fixture_function(None))


def test_sls_replay_fails_when_a_marked_tape_is_missing(monkeypatch: Any, tmp_path: Any) -> None:
    """A marked replay test cannot silently pass without its recording."""
    monkeypatch.setenv("SLCLI_E2E_SLS_MODE", "replay")
    monkeypatch.setattr(e2e_conftest, "TAPES_DIR", tmp_path)
    node = SimpleNamespace(name="test_missing", get_closest_marker=lambda name: True)
    request = SimpleNamespace(node=node, module=SimpleNamespace(__name__="test_example"), cls=None)
    fixture_function = getattr(e2e_conftest.sls_replay_deck, "__wrapped__")

    with pytest.raises(pytest.fail.Exception, match="Missing SLS replay tape"):
        next(fixture_function(request, SimpleNamespace()))


@pytest.mark.parametrize(
    ("call_passed", "teardown_passed", "expected_saves"),
    [(True, True, 1), (False, True, 0), (True, False, 0)],
)
def test_sls_recording_is_saved_only_after_success(
    call_passed: bool, teardown_passed: bool, expected_saves: int
) -> None:
    """Failed or incomplete tests must not replace an existing tape."""
    saves: List[str] = []
    item = SimpleNamespace(stash=pytest.Stash())
    item.stash[e2e_conftest._SLS_DECK] = SimpleNamespace(
        recording=True, save=lambda: saves.append("saved")
    )
    for when, passed in (("call", call_passed), ("teardown", teardown_passed)):
        report = SimpleNamespace(when=when, passed=passed)
        outcome = SimpleNamespace(get_result=lambda: report)
        hook = e2e_conftest.pytest_runtest_makereport(item, None)
        next(hook)
        with pytest.raises(StopIteration):
            hook.send(outcome)

    assert len(saves) == expected_saves


def test_cli_runner_retries_rate_limited_command(monkeypatch: Any) -> None:
    """The E2E runner retries transient HTTP 429 responses."""
    rate_limited = subprocess.CompletedProcess(
        args=[], returncode=1, stdout="", stderr="429 Client Error: Too Many Requests"
    )
    success = subprocess.CompletedProcess(args=[], returncode=0, stdout="[]", stderr="")
    run_results = iter([rate_limited, success])
    sleeps: List[int] = []
    monkeypatch.setattr(e2e_conftest.subprocess, "run", lambda *args, **kwargs: next(run_results))
    monkeypatch.setattr(e2e_conftest.time, "sleep", sleeps.append)

    result = e2e_conftest._make_cli_runner({})(["user", "list"])

    assert result is success
    assert sleeps == [1]


def test_explicit_platform_requires_e2e_credentials() -> None:
    """An explicitly selected platform cannot use an unrelated active profile."""
    fixture_function = getattr(e2e_conftest.cli_runner, "__wrapped__")
    with pytest.raises(pytest.fail.Exception, match="SLS E2E base URL and API key"):
        fixture_function({}, "sls")


@pytest.mark.parametrize("names", [[], ["Other"], ["SLCLI-Test"]])
def test_configured_workspace_does_not_fall_back(monkeypatch: Any, names: List[str]) -> None:
    """A missing test workspace never redirects mutations to another workspace."""
    result = subprocess.CompletedProcess(
        args=[], returncode=0, stdout=json.dumps([{"name": n} for n in names]), stderr=""
    )
    monkeypatch.setattr(e2e_conftest, "_make_cli_runner", lambda *args: lambda _: result)
    fixture_function = getattr(e2e_conftest.configured_workspace, "__wrapped__")
    config = {"sls": {"workspace": "SLCLI-Test"}}

    if names == ["SLCLI-Test"]:
        assert fixture_function(config, "sls") == "SLCLI-Test"
    else:
        with pytest.raises(pytest.fail.Exception):
            fixture_function(config, "sls")


def test_sle_workspace_fallback_is_preserved(monkeypatch: Any) -> None:
    """SLE tests continue to use an accessible workspace if the default is missing."""
    result = subprocess.CompletedProcess(
        args=[], returncode=0, stdout='[{"name":"Other"}]', stderr=""
    )
    monkeypatch.setattr(e2e_conftest, "_make_cli_runner", lambda *args: lambda _: result)
    fixture_function = getattr(e2e_conftest.configured_workspace, "__wrapped__")

    assert fixture_function({"sle": {"workspace": "Default"}}, "sle") == "Other"


@pytest.mark.parametrize(
    ("platform", "mode", "expected"),
    [
        ("sls", "replay", "function"),
        ("sls", "record", "function"),
        ("sls", "live", "session"),
        ("sle", "replay", "session"),
    ],
)
def test_workspace_fixture_scope_isolated_for_sls_replay(
    monkeypatch: Any, platform: str, mode: str, expected: str
) -> None:
    """Workspace discovery is recorded per test without changing live SLE behavior."""
    monkeypatch.setattr(e2e_conftest, "_get_requested_platform", lambda _: platform)
    monkeypatch.setenv("SLCLI_E2E_SLS_MODE", mode)
    assert (
        e2e_conftest._configured_workspace_scope(fixture_name="configured_workspace", config=None)
        == expected
    )


@pytest.mark.parametrize(
    ("base_url", "should_skip"),
    [
        ("https://demo.systemlink.io", True),
        ("https://demo.systemlink.io.example.com", False),
    ],
)
@pytest.mark.parametrize("multi_platform_config", [True, False])
@pytest.mark.parametrize("mode", ["live", "replay"])
def test_decommissioned_demo_sls_skips_server_e2e_only(
    monkeypatch: Any, base_url: str, should_skip: bool, multi_platform_config: bool, mode: str
) -> None:
    """Only recorded or local tests run in replay mode; live demo tests still skip."""
    e2e_config: Dict[str, Any] = (
        {"sls": {"base_url": base_url}} if multi_platform_config else {"base_url": base_url}
    )
    monkeypatch.setattr(e2e_conftest, "_load_config_file", lambda: e2e_config)
    monkeypatch.delenv("SLCLI_E2E_BASE_URL", raising=False)
    monkeypatch.delenv("SLCLI_E2E_API_KEY", raising=False)
    monkeypatch.setenv("SLCLI_E2E_SLS_MODE", mode)
    monkeypatch.setattr(e2e_conftest, "_get_requested_platform", lambda _: "sls")

    class Item:
        def __init__(self, *markers: str) -> None:
            self.markers = markers
            self.added_markers: List[Any] = []

        def get_closest_marker(self, name: str) -> object:
            return object() if name in self.markers else None

        def add_marker(self, marker: Any) -> None:
            self.added_markers.append(marker)

    server_e2e = Item("e2e")
    local_e2e = Item("e2e", "e2e_no_server")
    recorded_e2e = Item("e2e", "e2e_sls_replay")
    migration_e2e = Item("e2e_migration")

    e2e_conftest.pytest_collection_modifyitems(
        None, [server_e2e, local_e2e, recorded_e2e, migration_e2e]
    )

    reason = (
        "Test not yet enabled for offline SLS runs"
        if mode == "replay"
        else "demo.systemlink.io has been decommissioned"
    )
    assert [marker.mark.kwargs["reason"] for marker in server_e2e.added_markers] == (
        [reason] if mode == "replay" or should_skip else []
    )
    assert local_e2e.added_markers == []
    assert [marker.mark.kwargs["reason"] for marker in recorded_e2e.added_markers] == (
        ["demo.systemlink.io has been decommissioned"] if should_skip and mode == "live" else []
    )
    assert migration_e2e.added_markers == []
