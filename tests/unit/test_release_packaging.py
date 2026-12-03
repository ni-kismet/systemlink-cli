"""Regression tests for release packaging metadata."""

import json
import os
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest
from scripts import build_homebrew, build_pyinstaller, build_scoop


def test_render_formula_installs_binary_contents(tmp_path: Path, monkeypatch: Any) -> None:
    """The Homebrew formula should install the staged archive contents into libexec."""
    output_path = tmp_path / "homebrew-slcli.rb"
    monkeypatch.setattr(build_homebrew, "DIST_FORMULA", output_path)

    build_homebrew.render_formula("linux-sha", "macos-sha", "macos-intel-sha", "1.2.3")

    rendered = output_path.read_text(encoding="utf-8")

    assert (
        'url "https://github.com/ni-kismet/systemlink-cli/releases/download/v1.2.3/slcli-linux.tar.gz"'
        in rendered
    )
    assert (
        'url "https://github.com/ni-kismet/systemlink-cli/releases/download/v1.2.3/slcli-macos.tar.gz"'
        in rendered
    )
    assert (
        'url "https://github.com/ni-kismet/systemlink-cli/releases/download/v1.2.3/slcli-macos-15-intel.tar.gz"'
        in rendered
    )
    assert 'libexec.install Dir["*"]' in rendered
    assert 'bin.install_symlink libexec/"slcli"' in rendered


def test_render_manifest_matches_release_zip_layout(tmp_path: Path, monkeypatch: Any) -> None:
    """The Scoop manifest should point at the release ZIP and extracted executable layout."""
    output_path = tmp_path / "scoop-slcli.json"
    monkeypatch.setattr(build_scoop, "DIST_MANIFEST", output_path)

    build_scoop.render_manifest(
        "1.2.3",
        "https://github.com/ni-kismet/systemlink-cli/releases/download/v1.2.3/slcli.zip",
        "ABC123",
    )

    manifest = json.loads(output_path.read_text(encoding="utf-8"))

    assert manifest["version"] == "1.2.3"
    assert manifest["architecture"]["64bit"]["url"] == (
        "https://github.com/ni-kismet/systemlink-cli/releases/download/v1.2.3/slcli.zip"
    )
    assert manifest["architecture"]["64bit"]["hash"] == "ABC123"
    assert manifest["extract_dir"] == "slcli"
    assert manifest["bin"] == "slcli.exe"


def test_optional_data_args_skips_missing_directory(tmp_path: Path, capsys: Any) -> None:
    """Skip optional directories that are intentionally absent from PyInstaller packaging."""
    args = build_pyinstaller._optional_data_args(tmp_path / "missing", "skills")

    assert args == []
    assert "Skipping optional data directory missing" in capsys.readouterr().out


def test_optional_data_args_includes_existing_directory(tmp_path: Path) -> None:
    """Include optional directories in PyInstaller packaging when they exist."""
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()

    args = build_pyinstaller._optional_data_args(skills_dir, "skills")

    assert args == ["--add-data", f"{skills_dir}{os.pathsep}skills"]


def test_required_data_args_includes_existing_directory(tmp_path: Path) -> None:
    """Include required directories in PyInstaller packaging when they exist."""
    templates_dir = tmp_path / "webapp_templates"
    templates_dir.mkdir()

    args = build_pyinstaller._required_data_args(templates_dir, "slcli/webapp_templates")

    assert args == ["--add-data", f"{templates_dir}{os.pathsep}slcli/webapp_templates"]


def test_pyinstaller_includes_runtime_loaded_managed_client_dependency() -> None:
    """The packaged binary includes MessagePack loaded by the protocol module."""
    assert build_pyinstaller._hidden_import_args("msgpack") == ["--hidden-import=msgpack"]


def test_pyinstaller_bundles_windows_abi3t_compat_dll(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Collect the Python ABI DLL used by Windows Python 3.15 cryptography wheels."""
    compat_dir = tmp_path / "abi3t-compat"
    compat_dir.mkdir()
    dll = compat_dir / "python3t.dll"
    dll.touch()
    monkeypatch.setattr(build_pyinstaller.sys, "platform", "win32")
    monkeypatch.setattr(build_pyinstaller.sys, "base_prefix", str(tmp_path))
    monkeypatch.setattr("sysconfig.get_config_var", lambda _: 0)
    monkeypatch.setattr(build_pyinstaller, "generate_version_file", lambda: "1.2.3")
    monkeypatch.chdir(tmp_path)
    commands: list[list[str]] = []

    def run(command: list[str]) -> subprocess.CompletedProcess[bytes]:
        commands.append(command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(build_pyinstaller.subprocess, "run", run)

    build_pyinstaller.main()

    assert "--add-binary" in commands[0]
    assert f"{dll}{os.pathsep}." in commands[0]
    executable = tmp_path / "dist" / "slcli" / "slcli.exe"
    assert commands[1] == [str(executable), "--version"]


@pytest.mark.parametrize(
    "platform,compat_exists,free_threaded",
    [("linux", True, False), ("win32", False, False), ("win32", True, True)],
)
def test_pyinstaller_skips_unneeded_abi3t_compat(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    compat_exists: bool,
    free_threaded: bool,
) -> None:
    """Only collect the compatibility DLL for standard Windows builds that have one."""
    if compat_exists:
        compat_dir = tmp_path / "abi3t-compat"
        compat_dir.mkdir()
        (compat_dir / "python3t.dll").touch()
    monkeypatch.setattr(build_pyinstaller.sys, "platform", platform)
    monkeypatch.setattr(build_pyinstaller.sys, "base_prefix", str(tmp_path))
    monkeypatch.setattr("sysconfig.get_config_var", lambda _: int(free_threaded))

    assert build_pyinstaller._python_abi3t_binary_args() == []


def test_pyinstaller_rejects_incomplete_abi3t_compat_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Fail explicitly if Python's compatibility directory is missing its DLL."""
    (tmp_path / "abi3t-compat").mkdir()
    monkeypatch.setattr(build_pyinstaller.sys, "platform", "win32")
    monkeypatch.setattr(build_pyinstaller.sys, "base_prefix", str(tmp_path))
    monkeypatch.setattr("sysconfig.get_config_var", lambda _: 0)

    with pytest.raises(SystemExit) as exc_info:
        build_pyinstaller._python_abi3t_binary_args()

    assert exc_info.value.code == 1
    assert "python3t.dll" in capsys.readouterr().out


def test_pyinstaller_rejects_broken_packaged_startup(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A successful freeze must not hide a failing executable startup."""
    monkeypatch.setattr(build_pyinstaller, "generate_version_file", lambda: "1.2.3")

    def run(command: list[str]) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(command, 1 if command[-1] == "--version" else 0)

    monkeypatch.setattr(build_pyinstaller.subprocess, "run", run)

    with pytest.raises(SystemExit) as exc_info:
        build_pyinstaller.main()

    assert exc_info.value.code == 1
    assert "startup" in capsys.readouterr().out.lower()


def test_pyproject_includes_bundled_skills_and_templates() -> None:
    """Wheel and sdist packaging should include bundled skills and webapp templates."""
    pyproject_path = Path(__file__).resolve().parents[2] / "pyproject.toml"
    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))

    included_paths = {
        entry["path"]
        for entry in pyproject["tool"]["poetry"]["include"]
        if isinstance(entry, dict) and "path" in entry
    }

    assert "slcli/skills" in included_paths
    assert "slcli/webapp_templates" in included_paths
