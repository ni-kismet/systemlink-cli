"""E2E tests for webapp commands against a live SystemLink instance."""

import json
import os
import re
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

import pytest


def _get_created_webapp_id(output: str) -> Optional[str]:
    """Extract the created webapp ID from publish output."""
    match = re.search(r"Created webapp metadata:\s*(\S+)", output)
    return match.group(1) if match else None


def _get_published_webapp_url(output: str) -> Optional[str]:
    """Extract the shell URL printed after publishing."""
    match = re.search(r"Published URL:\s*(\S+)", output)
    return match.group(1) if match else None


def _find_published_webapp(
    cli_runner: Any,
    cli_helper: Any,
    webapp_name: str,
    workspace: str,
    max_attempts: int = 4,
) -> Optional[Dict[str, Any]]:
    """Find a published webapp with a short retry window for indexing."""
    for attempt in range(max_attempts):
        result = cli_runner(
            [
                "webapp",
                "list",
                "--workspace",
                workspace,
                "--filter",
                webapp_name,
                "--take",
                "10",
                "--format",
                "json",
            ],
            check=False,
        )
        if result.returncode == 0:
            webapps = cli_helper.get_json_output(result)
            found = cli_helper.find_resource_by_name(webapps, webapp_name)
            if found:
                return found

        if attempt < max_attempts - 1:
            time.sleep(0.5 * (2**attempt))

    return None


@pytest.mark.e2e
@pytest.mark.skip_sls(reason="Generated webapp package bytes vary between recording and replay")
def test_webapp_publish_and_list(
    cli_runner: Any, cli_helper: Any, configured_workspace: str
) -> None:
    """Publish a small webapp, verify it appears in list, then clean up."""
    unique = uuid.uuid4().hex[:8]
    webapp_name = f"e2e-webapp-{unique}"

    webapp_id = None
    try:
        # Create a temporary folder with an index.html
        with tempfile.TemporaryDirectory() as tmpdir:
            tmpdir_path = Path(tmpdir)
            site = tmpdir_path / "site"
            site.mkdir()
            (site / "index.html").write_text("<html><body>e2e</body></html>")

            # Publish the folder (CLI will pack it)
            workspace = configured_workspace
            result = cli_runner(
                ["webapp", "publish", str(site), "--name", webapp_name, "--workspace", workspace]
            )
            cli_helper.assert_success(result)
            webapp_id = _get_created_webapp_id(result.stdout)

        found = _find_published_webapp(cli_runner, cli_helper, webapp_name, workspace)
        if found and not webapp_id:
            webapp_id = found.get("id")
        assert found is not None, f"Published webapp '{webapp_name}' not found in list"

    finally:
        # Always attempt to delete the created webapp regardless of test outcome
        if webapp_id:
            del_res = cli_runner(["webapp", "delete", "--id", webapp_id, "--yes"], check=False)
            cli_helper.assert_success(del_res)


@pytest.mark.e2e
@pytest.mark.skipif(
    not os.environ.get("SLCLI_WEBAPP_E2E_PROJECT")
    and not os.environ.get("SLCLI_WEBAPP_E2E_STORAGE_STATE"),
    reason="Hosted webapp browser test is not configured",
)
def test_generated_webapp_in_systemlink_shell(
    cli_runner: Any, cli_helper: Any, configured_workspace: str
) -> None:
    """Publish a generated build and exercise it in an authenticated shell."""
    project = os.environ.get("SLCLI_WEBAPP_E2E_PROJECT")
    storage_state = os.environ.get("SLCLI_WEBAPP_E2E_STORAGE_STATE")
    if not project and not storage_state:
        pytest.skip("Hosted webapp browser test is not configured")
    if not project or not storage_state:
        pytest.fail("Set both SLCLI_WEBAPP_E2E_PROJECT and SLCLI_WEBAPP_E2E_STORAGE_STATE")

    project_dir = Path(project).resolve()
    storage_state_path = Path(storage_state).resolve()
    package_json = json.loads((project_dir / "package.json").read_text(encoding="utf-8"))
    build_dir = project_dir / "dist" / package_json["name"]
    if (build_dir / "browser").is_dir():
        build_dir /= "browser"
    if not (build_dir / "index.html").is_file() or not storage_state_path.is_file():
        pytest.fail("Hosted webapp production build or browser storage state is missing")

    name = f"e2e-webapp-{uuid.uuid4().hex[:8]}"
    webapp_id = None
    try:
        result = cli_runner(
            [
                "webapp",
                "publish",
                str(build_dir),
                "--name",
                name,
                "--workspace",
                configured_workspace,
            ],
            check=False,
        )
        webapp_id = _get_created_webapp_id(result.stdout)
        cli_helper.assert_success(result)
        url = _get_published_webapp_url(result.stdout)
        assert webapp_id and url, "Publish did not report the webapp ID and shell URL"
        script = Path(__file__).with_name("webapp_hosted_browser.cjs")
        subprocess.run(
            ["node", str(script), url, str(storage_state_path)],
            cwd=project_dir,
            check=True,
            timeout=120,
        )
    finally:
        if not webapp_id:
            found = _find_published_webapp(cli_runner, cli_helper, name, configured_workspace)
            webapp_id = found.get("id") if found else None
        if webapp_id:
            result = cli_runner(["webapp", "delete", "--id", webapp_id, "--yes"], check=False)
            cli_helper.assert_success(result)
