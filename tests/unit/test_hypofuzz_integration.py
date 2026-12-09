"""Verify that HypoFuzz can execute the unit-test safety fixtures."""

import os
import subprocess
import sys
import textwrap
from pathlib import Path


def test_hypofuzz_can_switch_between_unit_test_fixtures(tmp_path: Path) -> None:
    """Verify fixture setup and teardown after HypoFuzz collects the tests."""
    code = textwrap.dedent("""
        import os
        from pathlib import Path
        import hypofuzz.entrypoint
        import requests
        from hypofuzz.collection import collect_tests
        from slcli import credentials

        original_config = os.environ.get("SLCLI_CONFIG")
        original_request = requests.get
        original_keychain = credentials._security_executable
        targets = collect_tests([
            "-o", "addopts=--strict-markers",
            "tests/unit/test_managed_client_protocol.py",
        ]).fuzz_targets
        assert len(targets) == 2
        for target in targets:
            target._enter_fixtures()
            config_directory = Path(os.environ["SLCLI_CONFIG"]).parent
            assert config_directory.is_dir()
            assert requests.get is not original_request
            assert credentials._security_executable is not original_keychain
            target._exit_fixtures()
            assert not config_directory.exists()
            assert os.environ.get("SLCLI_CONFIG") == original_config
            assert requests.get is original_request
            assert credentials._security_executable is original_keychain
        """)
    env = os.environ.copy()
    env["HYPOTHESIS_STORAGE_DIRECTORY"] = str(tmp_path / "hypothesis")
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
