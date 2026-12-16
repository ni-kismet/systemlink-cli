"""Hosted webapp bootstrap commands and template generation helpers."""

import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import click

from .utils import (
    ExitCodes,
    format_success,
    handle_api_error,
    load_json_file,
    sanitize_filename,
    save_json_file,
)

_WEBAPP_FRAMEWORK_CHOICES = ("angular", "react")
_WEBAPP_TOOLCHAIN_CHOICES = ("angular-cli", "vite", "vite-plus")
_WEBAPP_FEATURE_PACK_CHOICES = ("nimble", "spright", "clients", "ok")
_WEBAPP_ROUTING_CHOICES = ("hash", "path")
_WEBAPP_AUTH_CHOICES = ("same-origin", "api-key")
_WEBAPP_THEME_SYNC_CHOICES = ("auto", "off")
_WEBAPP_DEFAULT_FEATURE_PACKS = "nimble,clients,ok"
_WEBAPP_SUPPORTED_ANGULAR_MAJOR = "21"
_WEBAPP_REACT_VERSIONS = {
    # renovate: datasource=npm depName=react
    "react": "^19.3.1",
    # renovate: datasource=npm depName=@tanstack/react-router
    "router": "^1.171.0",
    # renovate: datasource=npm depName=@ni/nimble-react
    "nimbleReact": "~0.18.7",
    # renovate: datasource=npm depName=@ni/nimble-components
    "nimbleComponents": "~35.17.7",
    # renovate: datasource=npm depName=@lit/react
    "litReact": "^1.0.8",
    # renovate: datasource=npm depName=@ni/ok-components
    "okComponents": "~1.21.0",
    # renovate: datasource=npm depName=@tanstack/charts
    "charts": "^1.5.0",
    # renovate: datasource=npm depName=typescript
    "typescript": "~7.0.2",
    # renovate: datasource=npm depName=vite
    "vite": "~8.4.2",
    # renovate: datasource=npm depName=vite-plus
    "vitePlus": "1.10.0",
    # renovate: datasource=npm depName=@voidzero-dev/vite-plus-core
    "vitePlusCore": "8.4.2000",
    # renovate: datasource=npm depName=vitest
    "vitest": "5.1.2",
}
_WEBAPP_VERSION_MANIFEST: Dict[str, Dict[str, str]] = {
    "21": {
        # renovate: datasource=npm depName=@angular/core
        "angular": "^21.2.27",
        # renovate: datasource=npm depName=@angular/cli
        "angularCli": "^21.2.33",
        # renovate: datasource=npm depName=typescript
        "typescript": "~5.9.3",
        # renovate: datasource=npm depName=zone.js
        "zoneJs": "~0.16.4",
        # renovate: datasource=npm depName=rxjs
        "rxjs": "~7.8.2",
        # renovate: datasource=npm depName=tslib
        "tslib": "^2.9.1",
        # renovate: datasource=npm depName=@angular/build
        "angularBuild": "^21.2.33",
        # renovate: datasource=npm depName=@cyclonedx/cyclonedx-npm
        "cyclonedxNpm": "~7.0.1",
        # renovate: datasource=npm depName=ajv
        "ajv": "^8.20.0",
        # renovate: datasource=npm depName=ajv-formats
        "ajvFormats": "^3.0.1",
        # renovate: datasource=npm depName=ajv-formats-draft2019
        "ajvFormatsDraft2019": "^1.6.1",
        # renovate: datasource=npm depName=@ni/nimble-angular
        "nimbleAngular": "~34.3.7",
        # renovate: datasource=npm depName=@ni/nimble-components
        "nimbleComponents": "~35.17.7",
        # renovate: datasource=npm depName=@ni/ok-components
        "okComponents": "~1.21.0",
        # renovate: datasource=npm depName=@ni/ok-angular
        "okAngular": "3.4.1",
        # renovate: datasource=npm depName=@ni/unit-format
        "unitFormat": "^1.0.10",
        # renovate: datasource=npm depName=@ni/systemlink-clients-ts
        "systemlinkClients": "6.0.0",
        # renovate: datasource=npm depName=@ni/spright-angular
        "sprightAngular": "11.0.7",
        "nodeEngine": ">=24",
        # renovate: datasource=npm depName=@playwright/test
        "playwright": "~1.66.0",
    }
}


def _webapp_templates_dir_candidates() -> List[Path]:
    """Return candidate bundled template roots for source and frozen layouts."""
    candidates: List[Path] = []

    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "slcli" / "webapp_templates")

    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / "slcli" / "webapp_templates")

    candidates.append(Path(__file__).resolve().parent / "webapp_templates")
    return candidates


def _resolve_webapp_template_directory(framework: str) -> Path:
    """Resolve a bundled webapp template directory from the current install layout."""
    for candidate_root in _webapp_templates_dir_candidates():
        candidate = candidate_root / framework / "base"
        if candidate.exists() and (candidate / "package.json").exists():
            return candidate

    raise FileNotFoundError(f"Bundled webapp template not found for framework '{framework}'.")


def _slugify_webapp_name(value: str) -> str:
    """Return a safe package and project slug for a generated webapp."""
    slug = sanitize_filename(value)
    return slug or "systemlink-webapp"


def _default_publish_name(app_name: str) -> str:
    """Return a human-friendly publish name derived from the app name."""
    words = re.split(r"[._\s-]+", app_name.strip())
    rendered = " ".join(word.capitalize() for word in words if word)
    return rendered or "SystemLink WebApp"


def _parse_feature_pack_selection(selection: str, framework: str = "angular") -> List[str]:
    """Parse and validate the requested feature packs."""
    requested = [item.strip().lower() for item in selection.split(",") if item.strip()]
    if not requested:
        click.echo("✗ --with must include at least one feature pack.", err=True)
        sys.exit(ExitCodes.INVALID_INPUT)

    invalid = [item for item in requested if item not in _WEBAPP_FEATURE_PACK_CHOICES]
    if invalid:
        click.echo(
            f"✗ Unsupported feature pack(s): {', '.join(sorted(set(invalid)))}. "
            f"Choose from: {', '.join(_WEBAPP_FEATURE_PACK_CHOICES)}.",
            err=True,
        )
        sys.exit(ExitCodes.INVALID_INPUT)

    unique_requested = list(dict.fromkeys(requested))
    if "nimble" not in unique_requested:
        click.echo(
            f"✗ {framework.capitalize()} webapp templates require the 'nimble' feature pack in --with.",
            err=True,
        )
        sys.exit(ExitCodes.INVALID_INPUT)

    return unique_requested


def _template_relative_file_list(template_dir: Path) -> List[str]:
    """Return the relative file list for a bundled template."""
    return sorted(
        path.relative_to(template_dir).as_posix()
        for path in template_dir.rglob("*")
        if path.is_file()
    )


def _render_template_tokens(template_text: str, replacements: Dict[str, str]) -> str:
    """Replace all template tokens in a text file."""
    rendered = template_text
    for key, value in replacements.items():
        rendered = rendered.replace(f"{{{{{key}}}}}", value)
    return rendered


def _ensure_generation_directory(directory: Path, force: bool) -> None:
    """Validate the target directory for webapp generation."""
    if directory.exists() and not directory.is_dir():
        click.echo(f"✗ Target path is not a directory: {directory}", err=True)
        sys.exit(ExitCodes.INVALID_INPUT)

    if directory.exists() and any(directory.iterdir()) and not force:
        click.echo(
            f"✗ Target directory is not empty: {directory}. Use --force to continue.",
            err=True,
        )
        sys.exit(ExitCodes.INVALID_INPUT)

    directory.mkdir(parents=True, exist_ok=True)


def _publish_command_for_directory(
    project_name: str, publish_name: str, workspace_name: str
) -> str:
    """Return the default publish command for a generated webapp."""
    command = f'slcli webapp publish dist/{project_name} --name "{publish_name}"'
    if workspace_name:
        command += f' --workspace "{workspace_name}"'
    return command


def _build_webapp_template_replacements(
    app_name: str,
    project_name: str,
    publish_name: str,
    workspace_name: str,
    routing_mode: str,
    auth_mode: str,
    theme_sync: str,
) -> Dict[str, str]:
    """Build the token replacement map for the bundled template files."""
    return {
        "APP_NAME": app_name,
        "PROJECT_NAME": project_name,
        "PUBLISH_NAME": publish_name,
        "WORKSPACE_NAME": workspace_name or "Default",
        "WORKSPACE_NOTE": workspace_name or "Set a workspace when you publish the app.",
        "ROUTER_USE_HASH": "true" if routing_mode == "hash" else "false",
        "AUTH_MODE": auth_mode,
        "THEME_SYNC_ENABLED": "true" if theme_sync == "auto" else "false",
        "PUBLISH_COMMAND": _publish_command_for_directory(
            project_name, publish_name, workspace_name
        ),
    }


def _write_rendered_template_tree(
    template_dir: Path, target_dir: Path, replacements: Dict[str, str]
) -> None:
    """Copy a bundled template into the target directory with token replacement."""
    for source_path in template_dir.rglob("*"):
        if source_path.is_dir():
            continue

        relative_path = source_path.relative_to(template_dir)
        target_path = target_dir / relative_path
        target_path.parent.mkdir(parents=True, exist_ok=True)

        rendered_text = _render_template_tokens(
            source_path.read_text(encoding="utf-8"), replacements
        )
        target_path.write_text(rendered_text, encoding="utf-8")


def _build_master_detail_page_template(enable_ok_feature: bool) -> str:
    """Render master-detail-page.component.html for the selected feature-pack set."""
    list_markup = """
            <ok-fv-master-detail-list
                class=\"master-detail__list\"
                placeholder=\"Filter devices...\"
                i18n-placeholder
                (change)=\"onSelectionChange($event)\"
            >
                <ok-fv-master-detail-list-item
                    *ngFor=\"let device of devices\"
                    [attr.title-text]=\"device.name\"
                    [attr.subtitle]=\"device.model + ' · ' + device.location\"
                    [attr.value]=\"device.id\"
                    [attr.status-color]=\"device.statusColor || null\"
                    [attr.status-label]=\"device.statusLabel || null\"
                    [selected]=\"device.id === selectedDeviceId\"
                ></ok-fv-master-detail-list-item>
            </ok-fv-master-detail-list>
""".rstrip()
    if not enable_ok_feature:
        list_markup = """
            <nimble-select
                class=\"master-detail__list\"
                filter-mode=\"standard\"
                [(ngModel)]=\"selectedDeviceId\"
                (ngModelChange)=\"onSelectedDeviceIdChange()\"
            >
                <ng-container i18n>Devices</ng-container>
                <nimble-list-option *ngFor=\"let device of devices\" [value]=\"device.id\">
                    {{ device.name }} · {{ device.model }} · {{ device.location }}
                </nimble-list-option>
            </nimble-select>
""".rstrip()

    return (
        """<section class=\"master-detail sl-page\">
    <header class=\"sl-page__intro\">
        <p class=\"sl-page__eyebrow\" i18n>Starter Pattern: Master Detail</p>
        <h2 i18n>Use this sample layout when selection and lightweight editing need to stay side by side.</h2>
        <p i18n>
            The list items, fields, and helper copy here are starter content. Replace them when the
            route is connected to the real records your app manages.
        </p>
    </header>

    <div class=\"master-detail__toolbar sl-toolbar\">
        <div class=\"sl-toolbar__primary\">
            <nimble-button
                appearance=\"block\"
                appearance-variant=\"accent\"
                (click)=\"isEditing ? saveChanges() : toggleEditMode()\"
                [disabled]=\"!selectedDevice\"
            >
                <ng-container *ngIf=\"isEditing\" i18n>Save details</ng-container>
                <ng-container *ngIf=\"!isEditing\" i18n>Edit details</ng-container>
            </nimble-button>
        </div>
    </div>

    <div class=\"master-detail__workspace\">
        <aside class=\"master-detail__master\">
"""
        + list_markup
        + """
        </aside>

        <section class=\"master-detail__detail\" *ngIf=\"selectedDevice as device; else emptyState\">
            <div class=\"master-detail__detail-header\">
                <div>
                    <h3>{{ device.name }}</h3>
                    <p *ngIf=\"device.statusLabel\">{{ device.statusLabel }}</p>
                </div>
                <nimble-chip *ngIf=\"device.statusLabel\">{{ device.statusLabel }}</nimble-chip>
            </div>

            <div class=\"master-detail__detail-grid\">
                <div>
                    <span i18n>Device name</span>
                    <strong>{{ device.name }}</strong>
                </div>
                <div>
                    <span i18n>Model</span>
                    <strong>{{ device.model }}</strong>
                </div>
                <div>
                    <span i18n>IP address</span>
                    <strong>{{ device.ipAddress }}</strong>
                </div>
                <div>
                    <span i18n>Firmware version</span>
                    <strong>{{ device.firmwareVersion }}</strong>
                </div>
            </div>

            <div class=\"master-detail__edit-grid\">
                <nimble-text-field [(ngModel)]=\"device.location\" [readonly]=\"!isEditing\">
                    <ng-container i18n>Location</ng-container>
                </nimble-text-field>
                <nimble-text-field [(ngModel)]=\"device.systemId\" [readonly]=\"!isEditing\">
                    <ng-container i18n>Device ID</ng-container>
                </nimble-text-field>
            </div>

            <nimble-text-area [(ngModel)]=\"device.notes\" [readonly]=\"!isEditing\" resize=\"vertical\">
                <ng-container i18n>Notes</ng-container>
            </nimble-text-area>

            <nimble-switch [(ngModel)]=\"device.monitorEnabled\" [disabled]=\"!isEditing\">
                <ng-container i18n>Include in monitor roster</ng-container>
            </nimble-switch>

            <nimble-banner *ngIf=\"device.statusCode === 'pending-changes'\" [open]=\"true\" severity=\"warning\" i18n>
                Review the pending changes before this device returns to the connected roster.
            </nimble-banner>

            <dl class=\"master-detail__facts\">
                <div>
                    <dt i18n>Last seen</dt>
                    <dd>{{ device.lastSeen | date:'medium' }}</dd>
                </div>
                <div>
                    <dt i18n>Calibration due</dt>
                    <dd>{{ device.calibrationDue | date:'mediumDate':'UTC' }}</dd>
                </div>
            </dl>
        </section>
    </div>

    <ng-template #emptyState>
        <sl-empty-state [message]=\"emptyStateMessage\"></sl-empty-state>
    </ng-template>
</section>
"""
    )


def _base_angular_dependencies(angular_major: str) -> Dict[str, str]:
    """Return the Angular runtime dependency set for a generated app."""
    manifest = _WEBAPP_VERSION_MANIFEST[angular_major]
    angular_version = manifest["angular"]
    return {
        "@angular/common": angular_version,
        "@angular/compiler": angular_version,
        "@angular/core": angular_version,
        "@angular/forms": angular_version,
        "@angular/platform-browser": angular_version,
        "@angular/router": angular_version,
        "rxjs": manifest["rxjs"],
        "tslib": manifest["tslib"],
        "zone.js": manifest["zoneJs"],
    }


def _base_angular_dev_dependencies(angular_major: str) -> Dict[str, str]:
    """Return the Angular dev dependency set for a generated app."""
    manifest = _WEBAPP_VERSION_MANIFEST[angular_major]
    angular_version = manifest["angular"]
    return {
        "@angular/build": manifest["angularBuild"],
        "@angular/cli": manifest["angularCli"],
        "@angular/compiler-cli": angular_version,
        "@angular/localize": angular_version,
        "@cyclonedx/cyclonedx-npm": manifest["cyclonedxNpm"],
        "ajv": manifest["ajv"],
        "ajv-formats": manifest["ajvFormats"],
        "ajv-formats-draft2019": manifest["ajvFormatsDraft2019"],
        "typescript": manifest["typescript"],
        "@playwright/test": manifest["playwright"],
    }


def _feature_pack_dependencies(feature_packs: List[str], angular_major: str) -> Dict[str, str]:
    """Return dependency versions for the selected feature packs."""
    manifest = _WEBAPP_VERSION_MANIFEST[angular_major]
    dependencies: Dict[str, str] = {}
    if "nimble" in feature_packs:
        dependencies.update(
            {
                "@ni/nimble-angular": manifest["nimbleAngular"],
                "@ni/nimble-components": manifest["nimbleComponents"],
                "@ni/unit-format": manifest["unitFormat"],
            }
        )
    if "clients" in feature_packs:
        dependencies["@ni/systemlink-clients-ts"] = manifest["systemlinkClients"]
    if "spright" in feature_packs:
        dependencies["@ni/spright-angular"] = manifest["sprightAngular"]
    if "ok" in feature_packs:
        dependencies["@ni/ok-angular"] = manifest["okAngular"]
        dependencies["@ni/ok-components"] = manifest["okComponents"]
        dependencies["@tanstack/charts"] = _WEBAPP_REACT_VERSIONS["charts"]
    return dependencies


def _customize_generated_package_json(
    package_json_path: Path,
    feature_packs: List[str],
    angular_major: str,
    project_name: str,
    publish_name: str,
    workspace_name: str,
    plugin_manager: bool,
) -> Dict[str, Any]:
    """Apply package versions and scripts to the generated package.json."""
    package_json = load_json_file(str(package_json_path))
    manifest = _WEBAPP_VERSION_MANIFEST[angular_major]
    dependencies = _base_angular_dependencies(angular_major)
    dependencies.update(_feature_pack_dependencies(feature_packs, angular_major))
    dev_dependencies = _base_angular_dev_dependencies(angular_major)

    package_json["name"] = project_name
    package_json["description"] = f"{publish_name} hosted Angular webapp for SystemLink."
    package_json["engines"] = {"node": manifest["nodeEngine"]}
    package_json["dependencies"] = dependencies
    package_json["devDependencies"] = dev_dependencies
    package_json["scripts"] = {
        "start": "ng serve --host 0.0.0.0",
        "build": "ng build",
        "i18n:extract": "ng extract-i18n",
        "test:e2e": "tsc -p e2e/tsconfig.json && playwright test",
        "sbom": (
            "cyclonedx-npm --omit dev --output-format JSON "
            "--output-file sbom.cdx.json --validate --output-reproducible "
            "&& node scripts/filter-sbom.cjs sbom.cdx.json"
        ),
        "publish:webapp": _publish_command_for_directory(
            project_name, publish_name, workspace_name
        ),
    }
    if plugin_manager:
        package_json["scripts"]["pack:webapp"] = "slcli webapp pack --config nipkg.config.json"

    save_json_file(package_json, str(package_json_path))
    return package_json


def _render_plugin_manager_icon(publish_name: str) -> str:
    """Return a simple SVG placeholder for Plugin Manager packaging."""
    safe_label = publish_name.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" role="img" aria-label="{safe_label}">\n'
        '  <rect width="128" height="128" rx="24" fill="#0f172a" />\n'
        '  <rect x="18" y="18" width="92" height="92" rx="18" fill="#2563eb" opacity="0.18" />\n'
        '  <path d="M40 44h48v8H40zm0 16h48v8H40zm0 16h30v8H40z" fill="#f8fafc" />\n'
        f'  <text x="64" y="108" text-anchor="middle" fill="#bfdbfe" font-size="10" font-family="Source Sans Pro, Arial, sans-serif">{safe_label}</text>\n'
        "</svg>\n"
    )


def _initialize_plugin_manager_files(
    directory: Path, project_name: str, publish_name: str, framework: str = "angular"
) -> None:
    """Generate Plugin Manager starter files for a new webapp."""
    icon_path = directory / "icon.svg"
    icon_path.write_text(_render_plugin_manager_icon(publish_name), encoding="utf-8")

    config = {
        "package": project_name,
        "version": "0.1.0",
        "displayName": publish_name,
        "description": f"{publish_name} hosted {framework.capitalize()} webapp for SystemLink.",
        "section": "Web Apps",
        "maintainer": "Your Team <team@example.com>",
        "homepage": "",
        "license": "MIT",
        "xbPlugin": "webapp",
        "slPluginManagerTags": f"systemlink,webapp,{framework}",
        "slPluginManagerMinServerVersion": "",
        "iconFile": icon_path.name,
        "buildDir": f"dist/{project_name}",
        "buildCommand": "npm run build",
    }
    save_json_file(config, str(directory / "nipkg.config.json"))
    if framework == "react":
        with (directory / "nipkg.config.json").open("a", encoding="utf-8") as config_file:
            config_file.write("\n")


def _npm_executable() -> str:
    """Return the npm executable name for the current platform."""
    return "npm.cmd" if sys.platform == "win32" else "npm"


def _validate_webapp_prerequisites() -> None:
    """Verify the external runtimes required to install and build a webapp."""
    required_commands = [("Node.js", "node"), ("npm", _npm_executable())]
    missing_commands = [
        display_name
        for display_name, executable in required_commands
        if shutil.which(executable) is None
    ]
    if missing_commands:
        click.echo(
            "✗ Missing required webapp dependencies: " + ", ".join(missing_commands),
            err=True,
        )
        click.echo(
            "Install Node.js 24+ and ensure both node and npm are available on PATH.",
            err=True,
        )
        sys.exit(ExitCodes.GENERAL_ERROR)


def _run_webapp_local_command(directory: Path, command: List[str], label: str) -> None:
    """Run a local process for webapp generation and surface actionable failures."""
    click.echo(f"→ {label}")
    local_command = list(command)
    if sys.platform == "win32" and local_command and local_command[0] == "npm":
        local_command[0] = _npm_executable()
    try:
        result = subprocess.run(
            local_command,
            cwd=directory,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except FileNotFoundError as exc:
        click.echo(f"✗ {label} failed: {exc}", err=True)
        click.echo("Generated files were preserved for inspection.", err=True)
        sys.exit(ExitCodes.GENERAL_ERROR)

    if result.returncode != 0:
        click.echo(f"✗ {label} failed in {directory}", err=True)
        if result.stdout.strip():
            click.echo(result.stdout.rstrip(), err=True)
        if result.stderr.strip():
            click.echo(result.stderr.rstrip(), err=True)
        click.echo("Generated files were preserved for inspection.", err=True)
        sys.exit(ExitCodes.GENERAL_ERROR)


def _emit_webapp_new_dry_run(
    framework: str,
    directory: Path,
    feature_packs: List[str],
    package_json: Dict[str, Any],
    plugin_manager: bool,
    toolchain: str = "angular-cli",
) -> None:
    """Print the generation plan without writing files."""
    click.echo("Webapp generation dry run")
    click.echo(f"  Framework: {framework}")
    click.echo(f"  Toolchain: {toolchain}")
    click.echo(f"  Directory: {directory}")
    click.echo("  File plan:")
    template_dir = _resolve_webapp_template_directory(framework)
    shared_dir = template_dir.parents[1] / "shared"
    files = _template_relative_file_list(template_dir) + _template_relative_file_list(shared_dir)
    if framework == "react" or "ok" in feature_packs:
        files += _template_relative_file_list(template_dir.parents[1] / "bulk-edit")
        if framework == "angular":
            files += _template_relative_file_list(template_dir.parent / "ok")
    for relative_path in sorted(set(files)):
        click.echo(f"    - {relative_path}")
    if plugin_manager:
        click.echo("    - icon.svg")
        click.echo("    - nipkg.config.json")
    click.echo("  Package list:")
    for package_name, version in sorted(package_json["dependencies"].items()):
        click.echo(f"    - {package_name}@{version}")
    for package_name, version in sorted(package_json.get("devDependencies", {}).items()):
        click.echo(f"    - {package_name}@{version} (development)")
    click.echo("  Config mutations:")
    click.echo(f"    - feature packs: {', '.join(feature_packs)}")
    if framework == "react":
        click.echo(
            "    - enabled routes: home, bulk-edit, top-level-table, detail, master-detail "
            "(TanStack Router, hash history)"
        )
        click.echo("    - relative asset URLs and no <base> tag")
        click.echo("    - SystemLink language detection, auth, and live Nimble theme sync")
        click.echo("    - runtime-only CycloneDX SBOM generated after npm install")
        return
    click.echo(
        "    - enabled routes: "
        + (
            "home, bulk-edit, top-level-table, detail, master-detail"
            if "ok" in feature_packs
            else "home, master-detail"
        )
    )
    click.echo("    - APP_BASE_HREF provider with no <base> tag")
    click.echo("    - Angular localize build polyfill and en-US source locale")
    click.echo("    - i18n:extract script for the English fallback catalog")
    click.echo("    - SystemLink runtime language detection and locale-aware bootstrap")
    click.echo("    - root Nimble theme provider with shell synchronization enabled by default")
    click.echo("    - Nimble fonts in src/styles.scss")
    click.echo("    - @angular/build application builder with inlineCritical disabled")
    click.echo("    - hash routing enabled unless --routing path is requested")
    click.echo("    - runtime-only CycloneDX SBOM generated after npm install")


def _react_package_json(
    project_name: str, publish_name: str, workspace_name: str, toolchain: str, plugin_manager: bool
) -> Dict[str, Any]:
    """Build the React starter's package manifest for the selected local toolchain."""
    versions = _WEBAPP_REACT_VERSIONS
    angular_versions = _WEBAPP_VERSION_MANIFEST[_WEBAPP_SUPPORTED_ANGULAR_MAJOR]
    package_json: Dict[str, Any] = {
        "name": project_name,
        "version": "0.1.0",
        "private": True,
        "description": f"{publish_name} hosted React webapp for SystemLink.",
        "type": "module",
        "scripts": {
            "start": "vite",
            "build": "tsc --noEmit && vite build",
            "check": "tsc --noEmit",
            "test": "vitest run",
            "test:e2e": "playwright test",
            "sbom": (
                "cyclonedx-npm --omit dev --output-format JSON "
                "--output-file sbom.cdx.json --validate --output-reproducible "
                "&& node scripts/filter-sbom.cjs sbom.cdx.json"
            ),
            "publish:webapp": _publish_command_for_directory(
                project_name, publish_name, workspace_name
            ),
        },
        "dependencies": {
            "react": versions["react"],
            "react-dom": versions["react"],
            "@tanstack/react-router": versions["router"],
            "@tanstack/charts": versions["charts"],
            "@lit/react": versions["litReact"],
            "@ni/nimble-react": versions["nimbleReact"],
            "@ni/nimble-components": versions["nimbleComponents"],
            "@ni/ok-components": versions["okComponents"],
            "@ni/systemlink-clients-ts": angular_versions["systemlinkClients"],
        },
        "devDependencies": {
            "@playwright/test": angular_versions["playwright"],
            # renovate: datasource=npm depName=@types/react
            "@types/react": "^19.3.3",
            # renovate: datasource=npm depName=@types/react-dom
            "@types/react-dom": "^19.3.0",
            # renovate: datasource=npm depName=@vitejs/plugin-react
            "@vitejs/plugin-react": "~6.3.1",
            "typescript": versions["typescript"],
            "@cyclonedx/cyclonedx-npm": angular_versions["cyclonedxNpm"],
            "ajv": angular_versions["ajv"],
            "ajv-formats": angular_versions["ajvFormats"],
            "ajv-formats-draft2019": angular_versions["ajvFormatsDraft2019"],
            # renovate: datasource=npm depName=sass
            "sass": "~1.109.0",
            "vite": versions["vite"],
            "vitest": versions["vitest"],
        },
    }
    if toolchain == "vite-plus":
        vite_alias = f"npm:@voidzero-dev/vite-plus-core@{versions['vitePlusCore']}"
        package_json["devDependencies"].update(
            {"vite": vite_alias, "vite-plus": versions["vitePlus"]}
        )
        del package_json["devDependencies"]["vitest"]
        package_json["overrides"] = {"vite": vite_alias, "vitest": versions["vitest"]}
        package_json["scripts"].update(
            {
                "start": "vp dev",
                "build": "tsc --noEmit && vp build",
                "check": "tsc --noEmit && vp check",
                "test": "vp test run",
            }
        )
    if plugin_manager:
        package_json["scripts"]["pack:webapp"] = "slcli webapp pack --config nipkg.config.json"
    package_json["engines"] = {"node": "^24.11.0 || >=26.0.0"}
    package_json["allowScripts"] = {"@parcel/watcher": False, "fsevents": False}
    for key in ("dependencies", "devDependencies"):
        package_json[key] = dict(sorted(package_json[key].items()))
    return package_json


def _generate_new_webapp(
    app_name: str,
    framework: str,
    directory: Path,
    workspace_name: str,
    publish_name: str,
    feature_pack_selection: str,
    plugin_manager: bool,
    skip_install: bool,
    dry_run: bool,
    angular_version: str,
    routing_mode: str,
    auth_mode: str,
    theme_sync: str,
    force: bool,
    toolchain: Optional[str] = None,
) -> None:
    """Generate a hosted, buildable SystemLink app from a bundled template."""
    toolchain = toolchain or ("angular-cli" if framework == "angular" else "vite")
    if (framework == "angular" and toolchain != "angular-cli") or (
        framework == "react" and toolchain not in ("vite", "vite-plus")
    ):
        click.echo(f"✗ --framework {framework} does not support --toolchain {toolchain}.", err=True)
        sys.exit(ExitCodes.INVALID_INPUT)
    if framework == "react" and routing_mode != "hash":
        click.echo("✗ React currently supports only --routing hash.", err=True)
        sys.exit(ExitCodes.INVALID_INPUT)
    if angular_version != _WEBAPP_SUPPORTED_ANGULAR_MAJOR:
        click.echo(
            f"✗ Phase 1 currently supports only --angular-version {_WEBAPP_SUPPORTED_ANGULAR_MAJOR}.",
            err=True,
        )
        sys.exit(ExitCodes.INVALID_INPUT)

    feature_packs = _parse_feature_pack_selection(feature_pack_selection, framework)
    if framework == "react" and set(feature_packs) != {"nimble", "clients"}:
        click.echo("✗ React currently requires exactly --with nimble,clients.", err=True)
        sys.exit(ExitCodes.INVALID_INPUT)

    project_name = _slugify_webapp_name(app_name)
    target_dir = directory.resolve()
    publish_display_name = publish_name or _default_publish_name(app_name)
    template_dir = _resolve_webapp_template_directory(framework)
    replacements = _build_webapp_template_replacements(
        app_name=app_name,
        project_name=project_name,
        publish_name=publish_display_name,
        workspace_name=workspace_name,
        routing_mode=routing_mode,
        auth_mode=auth_mode,
        theme_sync=theme_sync,
    )
    replacements["TOOLCHAIN_IMPORT"] = "vite-plus" if toolchain == "vite-plus" else "vite"
    replacements["TEST_IMPORT"] = "vite-plus/test" if toolchain == "vite-plus" else "vitest"
    replacements["VITE_PLUS_CONFIG"] = (
        "lint: { options: { typeAware: true, typeCheck: true } },"
        if toolchain == "vite-plus"
        else ""
    )
    include_bulk_edit = framework == "react" or "ok" in feature_packs
    replacements["ANGULAR_OK_ROUTES"] = (
        "\n".join(
            f"  {{ path: '{path}', loadComponent: () => import('./features/{path}/{path}-page.component').then(m => m.{component}) }},"
            for path, component in (
                ("bulk-edit", "BulkEditPageComponent"),
                ("top-level-table", "TopLevelTablePageComponent"),
                ("detail", "DetailPageComponent"),
            )
        )
        if include_bulk_edit
        else ""
    )
    replacements["ANGULAR_OK_LINKS"] = (
        "\n".join(
            f"    {{ label: $localize`{label}`, route: '/{path}' }},"
            for path, label in (
                ("bulk-edit", "Bulk Edit"),
                ("top-level-table", "Top-level Table"),
                ("detail", "Detail"),
            )
        )
        if include_bulk_edit
        else ""
    )
    replacements["ANGULAR_MASTER_IMPORTS"] = (
        "import { OkFvMasterDetailListItemModule } from '@ni/ok-angular/fv/master-detail-list-item';\n"
        "import { OkFvMasterDetailListModule } from '@ni/ok-angular/fv/master-detail-list';"
        if include_bulk_edit
        else "import { NimbleListOptionModule, NimbleSelectModule } from '@ni/nimble-angular';"
    )
    replacements["ANGULAR_MASTER_MODULES"] = (
        "OkFvMasterDetailListModule, OkFvMasterDetailListItemModule"
        if include_bulk_edit
        else "NimbleSelectModule, NimbleListOptionModule"
    )

    if framework == "react":
        package_json_preview = _react_package_json(
            project_name, publish_display_name, workspace_name, toolchain, plugin_manager
        )
    else:
        package_json_preview = load_json_file(str(template_dir / "package.json"))
        package_json_preview["dependencies"] = _base_angular_dependencies(angular_version)
        package_json_preview["dependencies"].update(
            _feature_pack_dependencies(feature_packs, angular_version)
        )

    if dry_run:
        _emit_webapp_new_dry_run(
            framework=framework,
            directory=target_dir,
            feature_packs=feature_packs,
            package_json=package_json_preview,
            plugin_manager=plugin_manager,
            toolchain=toolchain,
        )
        return

    if not skip_install:
        _validate_webapp_prerequisites()

    if framework == "angular" and not include_bulk_edit and target_dir.is_dir():
        for overlay in (template_dir.parents[1] / "bulk-edit", template_dir.parent / "ok"):
            for source in overlay.rglob("*.ts"):
                existing = target_dir / source.relative_to(overlay)
                if existing.exists():
                    click.echo(
                        f"✗ Cannot generate without the ok feature pack: {existing} already exists. "
                        "Use an empty directory or remove the incompatible files yourself.",
                        err=True,
                    )
                    sys.exit(ExitCodes.INVALID_INPUT)

    _ensure_generation_directory(target_dir, force)
    _write_rendered_template_tree(template_dir.parents[1] / "shared", target_dir, replacements)
    if include_bulk_edit:
        _write_rendered_template_tree(
            template_dir.parents[1] / "bulk-edit", target_dir, replacements
        )
        if framework == "angular":
            _write_rendered_template_tree(template_dir.parent / "ok", target_dir, replacements)
    _write_rendered_template_tree(template_dir, target_dir, replacements)
    if framework == "angular" and not include_bulk_edit:
        _write_rendered_template_tree(template_dir.parent / "nimble", target_dir, replacements)
    if framework == "react":
        save_json_file(package_json_preview, str(target_dir / "package.json"))
        with (target_dir / "package.json").open("a", encoding="utf-8") as package_file:
            package_file.write("\n")
    else:
        if not include_bulk_edit:
            (
                target_dir / "src/app/features/master-detail/master-detail-page.component.html"
            ).write_text(_build_master_detail_page_template(False), encoding="utf-8")
        _customize_generated_package_json(
            package_json_path=target_dir / "package.json",
            feature_packs=feature_packs,
            angular_major=angular_version,
            project_name=project_name,
            publish_name=publish_display_name,
            workspace_name=workspace_name,
            plugin_manager=plugin_manager,
        )
        if include_bulk_edit:
            styles_path = target_dir / "src" / "styles.scss"
            styles_path.write_text(
                "@use './bulk-edit';\n" + styles_path.read_text(encoding="utf-8"),
                encoding="utf-8",
            )
    if plugin_manager:
        _initialize_plugin_manager_files(target_dir, project_name, publish_display_name, framework)

    if not skip_install:
        _run_webapp_local_command(target_dir, ["npm", "install"], "npm install")
        _run_webapp_local_command(target_dir, ["npm", "run", "sbom"], "npm run sbom")
        _run_webapp_local_command(target_dir, ["npm", "run", "build"], "npm run build")

    result_data: Dict[str, Any] = {
        "Directory": str(target_dir),
        "Framework": framework,
        "Toolchain": toolchain,
        "Publish command": _publish_command_for_directory(
            project_name, publish_display_name, workspace_name
        ),
    }
    if skip_install:
        result_data["Validation"] = "Skipped npm install, npm run sbom, and npm run build"
    else:
        result_data["Validation"] = "npm run sbom and npm run build passed"
    if plugin_manager:
        result_data["Pack command"] = "npm run pack:webapp"

    format_success(f"Created SystemLink {framework.capitalize()} webapp", result_data)


def register_webapp_bootstrap_commands(webapp: Any) -> None:
    """Register high-level hosted webapp bootstrap commands."""

    @webapp.command(name="new")
    @click.argument("app_name", type=str)
    @click.option(
        "--toolchain",
        type=click.Choice(list(_WEBAPP_TOOLCHAIN_CHOICES)),
        default=None,
        help="Build tooling. Defaults to angular-cli for Angular, vite for React.",
    )
    @click.option(
        "--framework",
        type=click.Choice(list(_WEBAPP_FRAMEWORK_CHOICES)),
        default="angular",
        show_default=True,
        help="Framework starter to generate.",
    )
    @click.option(
        "--directory",
        type=click.Path(file_okay=False, dir_okay=True, path_type=Path),
        default=None,
        help="Target directory. Defaults to <app-name>.",
    )
    @click.option("--workspace", "workspace_name", default="", help="Default workspace name.")
    @click.option(
        "--publish-name",
        "publish_name",
        default="",
        help="Friendly publish name for scripts and defaults.",
    )
    @click.option(
        "--with",
        "feature_pack_selection",
        default=None,
        help="Feature packs. Defaults to nimble,clients,ok for Angular; nimble,clients for React.",
    )
    @click.option(
        "--plugin-manager",
        is_flag=True,
        help="Generate Plugin Manager packaging metadata and icon placeholder.",
    )
    @click.option(
        "--skip-install", is_flag=True, help="Generate files without running npm install."
    )
    @click.option(
        "--skip-git", is_flag=True, help="Reserved for future git initialization support."
    )
    @click.option("--dry-run", is_flag=True, help="Show the file and package plan without writing.")
    @click.option("--defaults", is_flag=True, help="Use opinionated non-interactive defaults.")
    @click.option("--force", is_flag=True, help="Allow generation into a non-empty directory.")
    @click.option(
        "--angular-version",
        default=_WEBAPP_SUPPORTED_ANGULAR_MAJOR,
        show_default=False,
        hidden=True,
        help="Advanced: Angular major version for scaffold testing.",
    )
    @click.option(
        "--routing",
        "routing_mode",
        type=click.Choice(list(_WEBAPP_ROUTING_CHOICES)),
        default="hash",
        show_default=True,
        help="Router mode for hosted navigation.",
    )
    @click.option(
        "--style",
        type=click.Choice(["scss"]),
        default="scss",
        show_default=True,
        help="Stylesheet format for the generated app.",
    )
    @click.option(
        "--auth",
        "auth_mode",
        type=click.Choice(list(_WEBAPP_AUTH_CHOICES)),
        default="same-origin",
        show_default=True,
        help="Sample auth wiring for generated services.",
    )
    @click.option(
        "--theme-sync",
        type=click.Choice(list(_WEBAPP_THEME_SYNC_CHOICES)),
        default="auto",
        show_default=True,
        help="Theme synchronization with the host shell.",
    )
    def new_webapp(
        app_name: str,
        framework: str,
        toolchain: Optional[str],
        directory: Optional[Path],
        workspace_name: str,
        publish_name: str,
        feature_pack_selection: Optional[str],
        plugin_manager: bool,
        skip_install: bool,
        skip_git: bool,
        dry_run: bool,
        defaults: bool,
        force: bool,
        angular_version: str,
        routing_mode: str,
        style: str,
        auth_mode: str,
        theme_sync: str,
    ) -> None:
        """Generate a host-ready SystemLink Angular or React webapp in one pass."""
        del skip_git
        del defaults
        if style != "scss":
            click.echo("✗ Phase 1 currently supports only --style scss.", err=True)
            sys.exit(ExitCodes.INVALID_INPUT)

        target_directory = directory if directory is not None else Path(app_name)

        try:
            _generate_new_webapp(
                app_name=app_name,
                framework=framework,
                directory=target_directory,
                workspace_name=workspace_name,
                publish_name=publish_name,
                feature_pack_selection=(
                    feature_pack_selection
                    if feature_pack_selection is not None
                    else (
                        _WEBAPP_DEFAULT_FEATURE_PACKS
                        if framework == "angular"
                        else "nimble,clients"
                    )
                ),
                plugin_manager=plugin_manager,
                skip_install=skip_install,
                dry_run=dry_run,
                angular_version=angular_version,
                routing_mode=routing_mode,
                auth_mode=auth_mode,
                theme_sync=theme_sync,
                force=force,
                toolchain=toolchain,
            )
        except SystemExit:
            raise
        except Exception as exc:
            handle_api_error(exc)
