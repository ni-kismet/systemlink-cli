"""Generate and build a temporary hosted webapp as a smoke test."""

import argparse
import functools
import json
import re
import subprocess
import sys
import tempfile
import threading
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Sequence


def _run_command(command: Sequence[str], cwd: Path | None = None) -> None:
    """Run a command and exit immediately if it fails."""
    local_command = list(command)
    if sys.platform == "win32" and local_command[0] == "npm":
        local_command[0] = "npm.cmd"
    result = subprocess.run(local_command, cwd=cwd, check=False)
    if result.returncode != 0:
        raise SystemExit(result.returncode)


def _decode_javascript_unicode_escapes(content: str) -> str:
    """Decode Unicode escapes used by optimized JavaScript bundles."""

    def decode(match: re.Match[str]) -> str:
        codepoint = match.group(1)
        if codepoint is None:
            codepoint = match.group(2)
        assert codepoint is not None
        return chr(int(codepoint, 16))

    return re.sub(r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4}))", decode, content)


def _verify_runtime_localized_build(workspace_dir: Path, app_name: str) -> None:
    """Verify runtime locale catalogs and hosted HTML were emitted by the build."""
    angular_json_path = workspace_dir / "angular.json"
    angular_json = json.loads(angular_json_path.read_text(encoding="utf-8"))
    try:
        project = next(iter(angular_json["projects"].values()))
        output_path = project["architect"]["build"]["options"]["outputPath"]
    except (KeyError, StopIteration, TypeError) as error:
        raise RuntimeError(
            f"Could not find the Angular build output path for {app_name!r} "
            f"in {angular_json_path}"
        ) from error
    if not isinstance(output_path, str) or not output_path:
        raise RuntimeError(f"Invalid Angular build output path for {app_name!r}: {output_path!r}")

    output_dir = workspace_dir / output_path / "browser"
    index_file = output_dir / "index.html"
    javascript_files = list(output_dir.rglob("*.js"))
    if not index_file.is_file() or not javascript_files:
        raise RuntimeError(f"Localized build output is incomplete: {output_dir}")

    index_html = index_file.read_text(encoding="utf-8")
    if '<html lang="en-US"' not in index_html or "<base" in index_html.casefold():
        raise RuntimeError("Localized build has an invalid source language or base element")

    bundle = _decode_javascript_unicode_escapes(
        "\n".join(path.read_text(encoding="utf-8") for path in javascript_files)
    )
    required_messages = (
        "skyline-api-languages",
        "Aperçu de la localisation",
        "Vista previa de localización",
        "Vorschau der Lokalisierung",
        "ローカライズのプレビュー",
        "현지화 미리 보기",
        "本地化预览",
    )
    missing_messages = [message for message in required_messages if message not in bundle]
    if missing_messages:
        raise RuntimeError(
            f"Runtime localization strings are missing from {output_dir}: "
            f"{', '.join(missing_messages)}"
        )


class _InlineScriptFinder(HTMLParser):
    """Detect script elements that contain inline code."""

    def __init__(self) -> None:
        super().__init__()
        self._in_script = False
        self.found = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._in_script = tag == "script"

    def handle_endtag(self, tag: str) -> None:
        self._in_script = False

    def handle_data(self, data: str) -> None:
        self.found = self.found or (self._in_script and bool(data.strip()))


def _verify_react_build(workspace_dir: Path) -> None:
    """Verify the React build emits a sub-path-safe static app with split JavaScript."""
    package_json = json.loads((workspace_dir / "package.json").read_text(encoding="utf-8"))
    output_dir = workspace_dir / "dist" / package_json["name"]
    html = (output_dir / "index.html").read_text(encoding="utf-8")
    references = re.findall(r'(?:src|href)="([^"]+)"', html)
    if "<base" in html.casefold() or not references:
        raise RuntimeError("React build must emit relative assets without a base element")
    for reference in references:
        if not reference.startswith("./") or not (output_dir / reference).is_file():
            raise RuntimeError(f"React build has an invalid asset reference: {reference}")
    if len(list(output_dir.rglob("*.js"))) < 2:
        raise RuntimeError("React build must include lazy-loaded example routes")
    inline_scripts = _InlineScriptFinder()
    inline_scripts.feed(html)
    if inline_scripts.found:
        raise RuntimeError("React build must not emit inline scripts")


def _verify_production_browser(workspace_dir: Path, framework: str) -> None:
    """Exercise a production build served below a non-root path."""
    project_name = json.loads((workspace_dir / "package.json").read_text(encoding="utf-8"))["name"]
    path = f"/{project_name}/browser/" if framework == "angular" else f"/{project_name}/"
    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(workspace_dir / "dist"))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        script = Path(__file__).with_name("smoke_test_webapp_browser.cjs")
        _run_command(
            ["node", str(script), f"http://127.0.0.1:{server.server_port}{path}"], workspace_dir
        )
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def smoke_test_webapp(
    workspace_dir: Path,
    app_name: str,
    framework: str = "angular",
    toolchain: str | None = None,
    browser: bool = False,
    browser_system_deps: bool = False,
) -> None:
    """Generate a hosted webapp and verify tests, SBOM generation, and production builds."""
    command = [
        sys.executable,
        "-m",
        "slcli",
        "webapp",
        "new",
        app_name,
        "--directory",
        str(workspace_dir),
        "--skip-install",
    ]
    if framework != "angular":
        command.extend(["--framework", framework])
    if toolchain:
        command.extend(["--toolchain", toolchain])
    _run_command(command)
    _run_command(["npm", "install"], cwd=workspace_dir)
    if framework == "angular":
        _run_command(["npm", "run", "i18n:extract"], cwd=workspace_dir)
    else:
        _run_command(["npm", "run", "check"], cwd=workspace_dir)
        _run_command(["npm", "test"], cwd=workspace_dir)
    _run_command(["npm", "run", "sbom"], cwd=workspace_dir)
    _run_command(["npm", "run", "build"], cwd=workspace_dir)
    if framework == "angular":
        _verify_runtime_localized_build(workspace_dir, app_name)
    else:
        _verify_react_build(workspace_dir)
    if browser:
        install_command = ["npm", "exec", "--", "playwright", "install"]
        if browser_system_deps:
            install_command.append("--with-deps")
        install_command.append("chromium")
        _run_command(install_command, cwd=workspace_dir)
        _run_command(["npm", "run", "test:e2e"], cwd=workspace_dir)
        _verify_production_browser(workspace_dir, framework)


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments for the webapp smoke test."""
    parser = argparse.ArgumentParser(
        description=(
            "Generate a hosted webapp and verify npm install, tests or localization extraction, "
            "SBOM generation, and a production build."
        ),
    )
    parser.add_argument("--framework", choices=["angular", "react"], default="angular")
    parser.add_argument("--toolchain", choices=["angular-cli", "vite", "vite-plus"], default=None)
    parser.add_argument(
        "--browser", action="store_true", help="Run generated and production browser tests."
    )
    parser.add_argument(
        "--browser-system-deps", action="store_true", help="Install Chromium system dependencies."
    )
    parser.add_argument(
        "--app-name",
        default="smoke-check",
        help="App name to pass to `slcli webapp new`.",
    )
    parser.add_argument(
        "--directory",
        type=Path,
        default=None,
        help="Optional output directory to keep after the smoke test completes.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.browser_system_deps and not args.browser:
        parser.error("--browser-system-deps requires --browser")
    return args


def main(argv: Sequence[str] | None = None) -> None:
    """Run the hosted webapp smoke-build flow."""
    args = _parse_args(argv)

    if args.directory is not None:
        smoke_test_webapp(
            args.directory.resolve(),
            args.app_name,
            args.framework,
            args.toolchain,
            args.browser,
            args.browser_system_deps,
        )
        return

    with tempfile.TemporaryDirectory(prefix="slcli-webapp-smoke-") as temp_dir:
        smoke_test_webapp(
            Path(temp_dir) / args.app_name,
            args.app_name,
            args.framework,
            args.toolchain,
            args.browser,
            args.browser_system_deps,
        )


if __name__ == "__main__":
    main()
