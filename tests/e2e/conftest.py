"""E2E test configuration and shared fixtures for testing against dev tier."""

import json
import os
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Generator, List, Literal, Optional
from urllib.parse import quote, urlsplit

import pytest

from tests.replay.pytest_plugin import (  # noqa: F401 - pytest discovers these by name
    SIDES,
    TAPES_DIR,
    FakedSide,
    _upstream,
    recorded_migration_ids,
    replay_decks,
    replay_fakes,
    replay_misses,
)
from tests.replay.server import Deck, FakeServer

_RATE_LIMIT_RETRIES = 3
_SLS_DECK = pytest.StashKey[Deck]()
_SLS_CALL_PASSED = pytest.StashKey[bool]()


def _sls_mode() -> str:
    mode = os.getenv("SLCLI_E2E_SLS_MODE", "live").strip().lower()
    if mode not in {"live", "record", "replay"}:
        raise pytest.UsageError("SLCLI_E2E_SLS_MODE must be one of: live, record, replay")
    return mode


@pytest.fixture(scope="session")
def sls_replay_server(pytestconfig: Any) -> Generator[Optional[FakedSide], None, None]:
    """Provide an SLS recording or replay server when explicitly requested."""
    mode = _sls_mode()
    platform = _get_requested_platform(pytestconfig)
    if mode != "live" and platform == "auto":
        raise pytest.UsageError("SLS record/replay requires --e2e-platform sls")
    if platform != "sls" or mode == "live":
        yield None
        return
    upstream = _upstream(SIDES["source"]) if mode == "record" else None
    server = FakedSide(FakeServer().start(), upstream)
    try:
        yield server
    finally:
        server.fake.stop()


@pytest.fixture(autouse=True)
def sls_replay_deck(
    request: pytest.FixtureRequest, sls_replay_server: Optional[FakedSide]
) -> Generator[None, None, None]:
    """Load a separate tape for each opted-in SLS E2E test."""
    if sls_replay_server is None or request.node.get_closest_marker("e2e_sls_replay") is None:
        yield
        return
    module = request.module.__name__.rsplit(".", 1)[-1]
    directory = TAPES_DIR / "sls" / module
    if request.cls is not None:
        directory /= request.cls.__name__
    path = directory / f"{quote(request.node.name, safe='')}.yaml"
    if _sls_mode() == "replay" and not path.is_file():
        pytest.fail(f"Missing SLS replay tape: {path}", pytrace=False)
    deck = Deck(path, sls_replay_server.upstream)
    sls_replay_server.fake.deck = deck
    request.node.stash[_SLS_DECK] = deck
    try:
        yield
    finally:
        sls_replay_server.fake.deck = None
        if deck.misses:
            pytest.fail("SLS replay misses:\n" + "\n".join(deck.misses), pytrace=False)


@pytest.fixture
def e2e_unique_id(request: pytest.FixtureRequest, sls_replay_deck: None) -> str:
    """Generate a unique test identifier, reusing it when replaying an SLS tape."""
    deck = request.node.stash.get(_SLS_DECK, None)
    if deck is None:
        return uuid.uuid4().hex[:8]
    return deck.generated("uniqueId", lambda: uuid.uuid4().hex[:8])


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: Any, call: Any) -> Generator[None, Any, None]:
    """Save recorded tapes only after their test and teardown both pass."""
    outcome = yield
    report = outcome.get_result()
    if report.when == "call":
        item.stash[_SLS_CALL_PASSED] = report.passed
    elif report.when == "teardown" and report.passed and item.stash.get(_SLS_CALL_PASSED, False):
        deck = item.stash.get(_SLS_DECK, None)
        if deck is not None and deck.recording:
            deck.save()


def _get_requested_platform(pytest_config: Optional[Any] = None) -> str:
    """Return the requested E2E platform selection."""
    if pytest_config is not None:
        option_value = pytest_config.getoption("e2e_platform")
        if option_value:
            return str(option_value).lower()

    env_value = os.getenv("SLCLI_E2E_PLATFORM", "auto").strip().lower()
    if env_value not in {"auto", "sle", "sls"}:
        raise pytest.UsageError("SLCLI_E2E_PLATFORM must be one of: auto, sle, sls")
    return env_value


def _resolve_active_platform(e2e_config: Dict[str, Any], requested_platform: str) -> Optional[str]:
    """Resolve the active platform for generic fixtures."""
    if requested_platform == "sle":
        return "sle"
    if requested_platform == "sls":
        return "sls"

    if "sle" in e2e_config or "sls" in e2e_config:
        if e2e_config.get("sle", {}).get("base_url") and e2e_config.get("sle", {}).get("api_key"):
            return "sle"
        if e2e_config.get("sls", {}).get("base_url") and e2e_config.get("sls", {}).get("api_key"):
            return "sls"
        return None

    base_url = e2e_config.get("base_url", "")
    if base_url:
        return "sle" if _is_sle_url(base_url) else "sls"
    return None


def _select_platform_config(
    e2e_config: Dict[str, Any], requested_platform: str
) -> Optional[Dict[str, Any]]:
    """Select the platform config used by generic fixtures."""
    active_platform = _resolve_active_platform(e2e_config, requested_platform)
    if active_platform == "sle":
        if "sle" in e2e_config:
            return {**e2e_config["sle"], "platform": "SLE"}
        return {**e2e_config, "platform": "SLE"}
    if active_platform == "sls":
        if "sls" in e2e_config:
            return {**e2e_config["sls"], "platform": "SLS"}
        return {**e2e_config, "platform": "SLS"}
    return None


def _load_config_file() -> Dict[str, Any]:
    """Load configuration from file if it exists."""
    config_file = Path(__file__).resolve().with_name("e2e_config.json")
    if config_file.exists():
        with open(config_file, encoding="utf-8") as f:
            return json.load(f)
    return {}


def pytest_addoption(parser: Any) -> None:
    """Register E2E-specific pytest options."""
    parser.addoption(
        "--e2e-platform",
        action="store",
        default=None,
        choices=["auto", "sle", "sls"],
        help="Select which E2E platform generic fixtures should target.",
    )


@pytest.fixture(scope="session")
def e2e_config(sls_replay_server: Optional[FakedSide]) -> Dict[str, Any]:
    """Load E2E test configuration from environment or config file.

    Live mode supports flat and multi-platform config; SLS record/replay
    supports only multi-platform config.
    """
    file_config = _load_config_file()
    if sls_replay_server is not None:
        legacy_keys = {
            "base_url",
            "api_key",
            "workspace",
            "platform",
            "test_notebook_id",
            "test_notebook_path",
        }
        legacy_env = ("SLCLI_E2E_BASE_URL", "SLCLI_E2E_API_KEY", "SLCLI_E2E_WORKSPACE")
        if legacy_keys.intersection(file_config) or any(os.getenv(key) for key in legacy_env):
            raise pytest.UsageError(
                "SLS record/replay does not support flat E2E configuration or "
                "SLCLI_E2E_BASE_URL, SLCLI_E2E_API_KEY, or SLCLI_E2E_WORKSPACE. "
                "Use an sls section in e2e_config.json instead."
            )
        sls_config = file_config.get("sls", {})
        file_config = {
            **file_config,
            "sls": {
                **sls_config,
                "base_url": sls_replay_server.fake.base_url,
                "api_key": "replay",
            },
        }

    # Check for new multi-platform config structure
    if "sle" in file_config or "sls" in file_config:
        # New format - return the whole config with platform sections
        timeout = int(os.getenv("SLCLI_E2E_TIMEOUT", str(file_config.get("timeout", 60))))
        cleanup_value = os.getenv("SLCLI_E2E_CLEANUP")
        return {
            "sle": file_config.get("sle", {}),
            "sls": file_config.get("sls", {}),
            "timeout": timeout,
            "cleanup": (
                cleanup_value.lower() == "true"
                if cleanup_value is not None
                else file_config.get("cleanup", True)
            ),
        }

    # Legacy format - convert to new format for compatibility
    config = {
        "base_url": os.getenv("SLCLI_E2E_BASE_URL"),
        "api_key": os.getenv("SLCLI_E2E_API_KEY"),
        "workspace": os.getenv("SLCLI_E2E_WORKSPACE"),
        "timeout": int(os.getenv("SLCLI_E2E_TIMEOUT", "60")),
        "cleanup": os.getenv("SLCLI_E2E_CLEANUP", "true").lower() == "true",
    }

    # Load from config file if environment variables not set
    if not all([config["base_url"], config["api_key"]]):
        for key, value in file_config.items():
            if not config.get(key):
                config[key] = value

    config["workspace"] = config["workspace"] or "Default"
    return config


def _is_sle_url(base_url: Optional[str]) -> bool:
    """Check if a URL matches SLE (SystemLink Enterprise) patterns.

    Uses the same patterns as platform.py for consistency.
    Only specific URL patterns are SLE - not all systemlink.io subdomains.
    """
    if not isinstance(base_url, str) or not base_url:
        return False

    url_lower = base_url.lower()
    sle_patterns = [
        "api.systemlink.io",  # SLE production
        "-api.lifecyclesolutions.ni.com",  # SLE dev/demo with -api suffix
        "dev-api.lifecyclesolutions",
        "demo-api.lifecyclesolutions",
    ]
    return any(pattern in url_lower for pattern in sle_patterns)


@pytest.fixture(scope="session")
def sle_config(e2e_config: Dict[str, Any]) -> Dict[str, Any]:
    """Get SLE-specific configuration."""
    if "sle" in e2e_config:
        return e2e_config["sle"]
    # Legacy format - check if it's an SLE URL using consistent patterns
    base_url = e2e_config.get("base_url", "")
    if _is_sle_url(base_url):
        return e2e_config
    return {}


@pytest.fixture(scope="session")
def sls_config(e2e_config: Dict[str, Any]) -> Dict[str, Any]:
    """Get SLS-specific configuration."""
    if "sls" in e2e_config:
        return e2e_config["sls"]
    # Legacy format - check if it's an SLS URL (anything not matching SLE patterns)
    base_url = e2e_config.get("base_url", "")
    if base_url and not _is_sle_url(base_url):
        return e2e_config
    return {}


@pytest.fixture(scope="session")
def sle_available(sle_config: Dict[str, Any]) -> bool:
    """Check if SLE configuration is available for testing."""
    return bool(sle_config.get("base_url") and sle_config.get("api_key"))


@pytest.fixture(scope="session")
def sls_available(sls_config: Dict[str, Any]) -> bool:
    """Check if SLS configuration is available for testing."""
    return bool(sls_config.get("base_url") and sls_config.get("api_key"))


@pytest.fixture(scope="session")
def require_sle(sle_available: bool) -> None:
    """Skip test if SLE is not configured."""
    if not sle_available:
        pytest.skip("SLE configuration not available")


@pytest.fixture(scope="session")
def require_sls(sls_available: bool) -> None:
    """Skip test if SLS is not configured."""
    if not sls_available:
        pytest.skip("SLS configuration not available")


@pytest.fixture(scope="session")
def selected_platform(pytestconfig: Any) -> str:
    """Return the requested E2E platform selection for generic fixtures."""
    return _get_requested_platform(pytestconfig)


@pytest.fixture(scope="session")
def selected_platform_config(
    e2e_config: Dict[str, Any], selected_platform: str
) -> Optional[Dict[str, Any]]:
    """Return the configured server selected for generic E2E workflows."""
    return _select_platform_config(e2e_config, selected_platform)


@pytest.fixture(scope="session", autouse=True)
def setup_e2e_environment(e2e_config: Dict[str, Any]) -> Generator[None, None, None]:
    """Set up environment for E2E tests.

    Note: Individual test classes/functions should use sle_cli_runner or sls_cli_runner
    which configure the environment per-platform.
    """
    # Store original environment
    original_env = {
        "SLCLI_API_URL": os.environ.get("SLCLI_API_URL"),
        "SLCLI_API_KEY": os.environ.get("SLCLI_API_KEY"),
    }

    # For multi-platform config, don't set global env vars
    # Tests should use platform-specific runners
    if "sle" not in e2e_config and "sls" not in e2e_config:
        # Legacy single-platform config
        if e2e_config.get("base_url") and e2e_config.get("api_key"):
            os.environ["SLCLI_API_URL"] = e2e_config["base_url"]
            os.environ["SLCLI_API_KEY"] = e2e_config["api_key"]

    yield

    # Restore original environment
    for key, value in original_env.items():
        if value is not None:
            os.environ[key] = value
        elif key in os.environ:
            del os.environ[key]


def _make_cli_runner(config: Dict[str, Any], timeout: int = 60) -> Any:
    """Create a CLI runner with specific platform configuration."""

    def run_command(
        args: List[str], input_data: Optional[str] = None, check: bool = True
    ) -> subprocess.CompletedProcess:
        """Run slcli command with platform-specific environment."""
        cmd = ["poetry", "run", "slcli"] + args

        # Set up environment with platform-specific config
        env = os.environ.copy()
        if config.get("base_url"):
            env["SLCLI_API_URL"] = config["base_url"]
        if config.get("api_key"):
            env["SLCLI_API_KEY"] = config["api_key"]
        # Use explicit platform if specified in config (most reliable method)
        if config.get("platform"):
            env["SLCLI_PLATFORM"] = config["platform"]
        env["PYTHONIOENCODING"] = "utf-8"
        env["SLCLI_NON_INTERACTIVE"] = "true"

        for attempt in range(_RATE_LIMIT_RETRIES + 1):
            result = subprocess.run(
                cmd,
                input=input_data,
                text=True,
                encoding="utf-8",
                capture_output=True,
                timeout=timeout,
                env=env,
            )
            if "429 Client Error: Too Many Requests" not in result.stderr:
                break
            if attempt < _RATE_LIMIT_RETRIES:
                time.sleep(2**attempt)

        if check and result.returncode != 0:
            pytest.fail(
                f"Command failed: {' '.join(cmd)}\n"
                f"Return code: {result.returncode}\n"
                f"STDOUT: {result.stdout}\n"
                f"STDERR: {result.stderr}"
            )

        return result

    return run_command


@pytest.fixture
def cli_runner(e2e_config: Dict[str, Any], selected_platform: str) -> Any:
    """CLI runner for executing slcli commands.

    Generic tests target the selected platform from `--e2e-platform` or
    `SLCLI_E2E_PLATFORM`. In `auto` mode, SLE remains the default when both
    configs are present.
    """
    timeout = e2e_config.get("timeout", 60)
    selected_config = _select_platform_config(e2e_config, selected_platform)

    if selected_platform in {"sle", "sls"} and (
        not selected_config
        or not selected_config.get("base_url")
        or not selected_config.get("api_key")
    ):
        pytest.fail(f"{selected_platform.upper()} E2E base URL and API key must be configured")

    if selected_config is not None:
        return _make_cli_runner(selected_config, timeout)

    # Legacy / no config: use current environment
    return _make_cli_runner({})


@pytest.fixture
def sle_cli_runner(sle_config: Dict[str, Any], e2e_config: Dict[str, Any]) -> Any:
    """CLI runner configured for SystemLink Enterprise."""
    timeout = e2e_config.get("timeout", 60)
    # Ensure platform is explicitly set for SLE
    config = {**sle_config, "platform": "SLE"}
    return _make_cli_runner(config, timeout)


@pytest.fixture
def sls_cli_runner(sls_config: Dict[str, Any], e2e_config: Dict[str, Any]) -> Any:
    """CLI runner configured for SystemLink Server."""
    timeout = e2e_config.get("timeout", 60)
    # Ensure platform is explicitly set for SLS
    config = {**sls_config, "platform": "SLS"}
    return _make_cli_runner(config, timeout)


def _configured_workspace_scope(
    fixture_name: str, config: pytest.Config
) -> Literal["function", "session"]:
    if _get_requested_platform(config) == "sls" and _sls_mode() != "live":
        return "function"
    return "session"


@pytest.fixture(scope=_configured_workspace_scope)
def configured_workspace(e2e_config: Dict[str, Any], selected_platform: str) -> str:
    """Return a configured workspace name that exists in the target environment.

    Generic tests use the workspace from the selected active platform. SLE tests
    fall back to the first accessible workspace when the configured one is missing.
    For platform-specific tests, prefer `sle_workspace` or `sls_workspace`.
    """
    selected_config = _select_platform_config(e2e_config, selected_platform)
    configured_name = (
        selected_config.get("workspace", "Default")
        if selected_config is not None
        else e2e_config.get("workspace", "Default")
    )

    runner_config = selected_config if selected_config is not None else e2e_config
    runner = _make_cli_runner(runner_config, e2e_config.get("timeout", 60))
    result = runner(["workspace", "list", "--format", "json"])
    try:
        workspaces = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        pytest.fail(f"Failed to parse workspace list response: {exc}")

    if not isinstance(workspaces, list):
        pytest.fail("Workspace list response was not a JSON array")

    available_workspaces = [
        workspace
        for workspace in workspaces
        if isinstance(workspace, dict) and workspace.get("name")
    ]
    if not available_workspaces:
        if _resolve_active_platform(e2e_config, selected_platform) != "sls":
            pytest.skip("No accessible workspaces available in the target environment")
        pytest.fail("No accessible workspaces available in the target environment")

    if any(workspace.get("name") == configured_name for workspace in available_workspaces):
        return str(configured_name)
    if _resolve_active_platform(e2e_config, selected_platform) != "sls":
        return str(available_workspaces[0]["name"])
    pytest.fail(f"Configured workspace '{configured_name}' is not accessible")


@pytest.fixture
def sle_workspace(sle_config: Dict[str, Any]) -> str:
    """Return the SLE workspace name."""
    return sle_config.get("workspace", "Default")


@pytest.fixture
def sls_workspace(sls_config: Dict[str, Any]) -> str:
    """Return the SLS workspace name."""
    return sls_config.get("workspace", "Default")


@pytest.fixture
def sle_test_notebook_id(sle_config: Dict[str, Any]) -> Optional[str]:
    """Return the SLE test notebook ID."""
    return sle_config.get("test_notebook_id")


@pytest.fixture
def sls_test_notebook_path(sls_config: Dict[str, Any]) -> Optional[str]:
    """Return the SLS test notebook path."""
    return sls_config.get("test_notebook_path")


@pytest.fixture
def temp_file() -> Generator[str, None, None]:
    """Create a temporary file for testing."""
    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".json") as f:
        yield f.name

    # Cleanup
    try:
        os.unlink(f.name)
    except FileNotFoundError:
        pass


@pytest.fixture
def sample_notebook_content() -> str:
    """Sample Jupyter notebook content for testing."""
    return json.dumps(
        {
            "cells": [
                {
                    "cell_type": "markdown",
                    "metadata": {},
                    "source": ["# E2E Test Notebook\n", "This is a test notebook for E2E testing."],
                },
                {
                    "cell_type": "code",
                    "execution_count": None,
                    "metadata": {},
                    "outputs": [],
                    "source": ["print('Hello from E2E test!')"],
                },
            ],
            "metadata": {
                "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
                "language_info": {"name": "python", "version": "3.11.0"},
            },
            "nbformat": 4,
            "nbformat_minor": 4,
        }
    )


@pytest.fixture
def sample_dff_config() -> Dict[str, Any]:
    """Sample DFF configuration for testing."""
    unique_id = uuid.uuid4().hex[:8]
    return {
        "configurations": [
            {
                "name": f"E2E Test Config {unique_id}",
                "key": f"e2e-test-config-{unique_id}",
                "workspace": "",  # Will be set by test
                "resourceType": "workorder:workorder",
                "views": [
                    {
                        "key": f"view-{unique_id}",
                        "displayText": "Test View",
                        "groups": [f"group-{unique_id}"],
                    }
                ],
            }
        ],
        "groups": [
            {
                "key": f"group-{unique_id}",
                "workspace": "",  # Will be set by test
                "displayText": "Test Group",
                "fields": [f"field-{unique_id}"],
            }
        ],
        "fields": [
            {
                "key": f"field-{unique_id}",
                "workspace": "",  # Will be set by test
                "displayText": "Test Field",
                "type": "Text",
                "mandatory": False,
            }
        ],
    }


class CLITestHelper:
    """Helper class for common CLI test operations."""

    def __init__(self, cli_runner: Any) -> None:
        """Initialize CLI test helper with runner."""
        self.cli_runner = cli_runner

    def assert_success(
        self, result: subprocess.CompletedProcess, expected_output: Optional[str] = None
    ) -> None:
        """Assert command succeeded and optionally check output."""
        assert (
            result.returncode == 0
        ), f"Command failed:\nSTDOUT: {result.stdout}\nSTDERR: {result.stderr}"
        if expected_output:
            assert expected_output in result.stdout

    def assert_failure(
        self, result: subprocess.CompletedProcess, expected_error: Optional[str] = None
    ) -> None:
        """Assert command failed and optionally check error message."""
        assert (
            result.returncode != 0
        ), f"Expected command to fail but it succeeded:\nSTDOUT: {result.stdout}"
        if expected_error:
            assert expected_error in result.stderr or expected_error in result.stdout

    def get_json_output(self, result: subprocess.CompletedProcess) -> Any:
        """Parse JSON output from command result."""
        self.assert_success(result)
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError as e:
            pytest.fail(f"Failed to parse JSON output: {e}\nOutput: {result.stdout}")

    def find_resource_by_name(self, resources: List[Dict], name: str) -> Optional[Dict]:
        """Find a resource by name in a list of resources."""
        return next((r for r in resources if r.get("name") == name), None)


@pytest.fixture
def cli_helper(cli_runner: Any) -> CLITestHelper:
    """Helper for common CLI test operations."""
    return CLITestHelper(cli_runner)


@pytest.fixture
def sle_cli_helper(sle_cli_runner: Any) -> CLITestHelper:
    """Helper for SLE-specific CLI test operations."""
    return CLITestHelper(sle_cli_runner)


@pytest.fixture
def sls_cli_helper(sls_cli_runner: Any) -> CLITestHelper:
    """Helper for SLS-specific CLI test operations."""
    return CLITestHelper(sls_cli_runner)


# Test markers
def pytest_configure(config: Any) -> None:
    """Configure pytest with custom markers."""
    config.addinivalue_line("markers", "e2e: mark test as end-to-end test")
    config.addinivalue_line("markers", "e2e_no_server: mark test as independent of SystemLink")
    config.addinivalue_line("markers", "e2e_sls_replay: mark test as having an SLS replay tape")
    config.addinivalue_line(
        "markers",
        "e2e_migration: mark migration end-to-end tests",
    )
    config.addinivalue_line(
        "markers",
        "full_os_client_matrix: mark tests requiring full supported-OS client coverage",
    )
    config.addinivalue_line("markers", "slow: mark test as slow running")
    config.addinivalue_line("markers", "notebook: mark test as notebook-related")
    config.addinivalue_line("markers", "dff: mark test as dynamic form fields related")
    config.addinivalue_line("markers", "workspace: mark test as workspace-related")
    config.addinivalue_line("markers", "user: mark test as user management related")
    config.addinivalue_line("markers", "sls: mark test as SystemLink Server specific")
    config.addinivalue_line("markers", "sle: mark test as SystemLink Enterprise specific")
    config.addinivalue_line("markers", "file: mark test as file service related")
    config.addinivalue_line("markers", "tag: mark test as tag service related")
    config.addinivalue_line("markers", "system: mark test as system management related")
    config.addinivalue_line("markers", "asset: mark test as asset management related")
    config.addinivalue_line("markers", "alarm: mark test as alarm management related")
    config.addinivalue_line("markers", "testmonitor: mark test as test monitor related")
    config.addinivalue_line("markers", "comment: mark test as comment management related")
    config.addinivalue_line("markers", "routine: mark test as routine management related")
    config.addinivalue_line("markers", "workitem: mark test as work item management related")
    config.addinivalue_line("markers", "dataframe: mark test as dataframe related")
    config.addinivalue_line("markers", "state: mark test as systems state related")


def pytest_collection_modifyitems(config: Any, items: List[Any]) -> None:
    """Skip platform-specific tests that do not match the selected target."""
    file_config = _load_config_file()
    requested_platform = _get_requested_platform(config)

    if "sle" in file_config or "sls" in file_config:
        resolved_config: Dict[str, Any] = {
            "sle": file_config.get("sle", {}),
            "sls": file_config.get("sls", {}),
        }
    else:
        resolved_config = {
            "base_url": os.getenv("SLCLI_E2E_BASE_URL") or file_config.get("base_url", ""),
            "api_key": os.getenv("SLCLI_E2E_API_KEY") or file_config.get("api_key", ""),
        }

    active_platform = _resolve_active_platform(resolved_config, requested_platform)
    if active_platform is None:
        return

    skip_sle = pytest.mark.skip(reason="requires SystemLink Enterprise")
    skip_sls = pytest.mark.skip(reason="requires SystemLink Server")
    sls_config = resolved_config.get("sls")
    sls_base_url = (
        sls_config.get("base_url", "")
        if isinstance(sls_config, dict)
        else resolved_config.get("base_url", "")
    )
    skip_decommissioned_sls = (
        active_platform == "sls"
        and isinstance(sls_base_url, str)
        and urlsplit(sls_base_url).hostname == "demo.systemlink.io"
    )
    skip_demo_sls = pytest.mark.skip(reason="demo.systemlink.io has been decommissioned")
    use_sls_replay = active_platform == "sls" and _sls_mode() != "live"
    skip_unrecorded_sls = pytest.mark.skip(reason="Test not yet enabled for offline SLS runs")

    for item in items:
        if item.get_closest_marker("e2e") and not item.get_closest_marker("e2e_no_server"):
            if use_sls_replay and not item.get_closest_marker("e2e_sls_replay"):
                item.add_marker(skip_unrecorded_sls)
            elif skip_decommissioned_sls and not use_sls_replay:
                item.add_marker(skip_demo_sls)
        if active_platform == "sle" and item.get_closest_marker("sls"):
            item.add_marker(skip_sls)
        if active_platform == "sls" and item.get_closest_marker("sle"):
            item.add_marker(skip_sle)


PREFECT_API_URL_ENV = "SLCLI_TEST_PREFECT_API_URL"


@pytest.fixture(scope="session")
def test_prefect_server(tmp_path_factory: pytest.TempPathFactory) -> Generator[str, None, None]:
    """Provide one Prefect server for the test session.

    Set ``SLCLI_TEST_PREFECT_API_URL`` to reuse an externally managed server
    across pytest invocations.
    """
    existing_api_url = os.getenv(PREFECT_API_URL_ENV)
    if existing_api_url:
        yield existing_api_url
        return

    from slcli.migration.prefect_server import ManagedPrefectServer

    with ManagedPrefectServer(Path(tmp_path_factory.mktemp("prefect-home"))) as api_url:
        yield api_url
