"""Tests for webapp E2E synchronization helpers."""

import importlib
import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

test_webapp_e2e: Any = importlib.import_module("tests.e2e.test_webapp_e2e")


class WebappHelper:
    """Minimal helper implementation used by lookup tests."""

    def get_json_output(self, result: subprocess.CompletedProcess[str]) -> Any:
        """Parse a command's JSON output."""
        return json.loads(result.stdout)

    def find_resource_by_name(
        self, resources: List[Dict[str, Any]], name: str
    ) -> Optional[Dict[str, Any]]:
        """Find a resource by exact name."""
        return next((resource for resource in resources if resource.get("name") == name), None)


def test_get_created_webapp_id() -> None:
    """Publish output exposes the ID needed for reliable cleanup."""
    output = "✓ Created webapp metadata: webapp-id\n✓ Published webapp content"

    assert test_webapp_e2e._get_created_webapp_id(output) == "webapp-id"


def test_find_published_webapp_retries_targeted_list(monkeypatch: Any) -> None:
    """Lookup filters by workspace and unique name while waiting for indexing."""
    missing = subprocess.CompletedProcess(args=[], returncode=0, stdout="[]", stderr="")
    found = subprocess.CompletedProcess(
        args=[],
        returncode=0,
        stdout=json.dumps([{"id": "webapp-id", "name": "e2e-webapp-1234"}]),
        stderr="",
    )
    results = iter([missing, found])
    calls: List[List[str]] = []
    sleeps: List[float] = []

    def run(arguments: List[str], check: bool) -> subprocess.CompletedProcess[str]:
        calls.append(arguments)
        assert check is False
        return next(results)

    monkeypatch.setattr(test_webapp_e2e.time, "sleep", sleeps.append)

    result = test_webapp_e2e._find_published_webapp(
        run, WebappHelper(), "e2e-webapp-1234", "Default"
    )

    assert result == {"id": "webapp-id", "name": "e2e-webapp-1234"}
    assert (
        calls
        == [
            [
                "webapp",
                "list",
                "--workspace",
                "Default",
                "--filter",
                "e2e-webapp-1234",
                "--take",
                "10",
                "--format",
                "json",
            ]
        ]
        * 2
    )
    assert sleeps == [0.5]


@pytest.mark.parametrize("failure", ["none", "publish", "browser"])
def test_hosted_webapp_cleanup_after_publish(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: str
) -> None:
    """Clean up created metadata even if upload or browser validation fails."""
    project = tmp_path / "project"
    build = project / "dist" / "test-app"
    build.mkdir(parents=True)
    (project / "package.json").write_text('{"name":"test-app"}', encoding="utf-8")
    (build / "index.html").write_text("<html></html>", encoding="utf-8")
    state = tmp_path / "state.json"
    state.write_text('{"cookies":[],"origins":[]}', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SLCLI_WEBAPP_E2E_PROJECT", str(project))
    monkeypatch.setenv("SLCLI_WEBAPP_E2E_STORAGE_STATE", state.name)
    commands: List[List[str]] = []
    browser_calls: List[List[str]] = []

    def run(arguments: List[str], check: bool) -> subprocess.CompletedProcess[str]:
        commands.append(arguments)
        if arguments[1] == "publish":
            return subprocess.CompletedProcess(
                arguments,
                1 if failure == "publish" else 0,
                stdout="Created webapp metadata: test-id\nPublished URL: https://example.test/app",
                stderr="",
            )
        return subprocess.CompletedProcess(arguments, 0, stdout="", stderr="")

    class Helper(WebappHelper):
        def assert_success(self, result: subprocess.CompletedProcess[str]) -> None:
            assert result.returncode == 0

    def run_browser(command: List[str], **kwargs: Any) -> None:
        browser_calls.append(command)
        assert command[-1] == str(state)
        assert kwargs["cwd"] == project
        if failure == "browser":
            raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(test_webapp_e2e.subprocess, "run", run_browser)
    if failure == "none":
        test_webapp_e2e.test_generated_webapp_in_systemlink_shell(run, Helper(), "Test")
    else:
        error = AssertionError if failure == "publish" else subprocess.CalledProcessError
        with pytest.raises(error):
            test_webapp_e2e.test_generated_webapp_in_systemlink_shell(run, Helper(), "Test")
    assert commands[-1] == ["webapp", "delete", "--id", "test-id", "--yes"]
    assert len(browser_calls) == int(failure != "publish")
