"""Unit tests for slcli webapp commands."""

import io
import re
import shutil
import subprocess
import tarfile
from hashlib import sha256
from json import dumps, loads
from pathlib import Path, PureWindowsPath
from typing import Any, Dict, List, Tuple
from unittest.mock import patch

import pytest
import requests
from click import unstyle
from click.testing import CliRunner
from pytest import MonkeyPatch

from slcli import webapp_bootstrap
from slcli.main import cli
from slcli.utils import ExitCodes
from .test_utils import patch_keyring

pytestmark = pytest.mark.usefixtures("interactive_environment")


def _read_control_file(pkg_path: Path) -> str:
    """Extract and decode the Debian control file from a .nipkg archive."""
    with open(pkg_path, "rb") as package_file:
        assert package_file.read(8) == b"!<arch>\n"

        while True:
            header = package_file.read(60)
            if not header:
                break
            member_name = header[:16].decode("utf-8").strip()
            member_size = int(header[48:58].decode("ascii").strip())
            member_data = package_file.read(member_size)
            if member_size % 2:
                package_file.read(1)

            if member_name == "control.tar.gz":
                with tarfile.open(fileobj=io.BytesIO(member_data), mode="r:gz") as archive:
                    control_member = archive.extractfile("control")
                    assert control_member is not None
                    return control_member.read().decode("utf-8")

    raise AssertionError("control.tar.gz not found in package")


def _read_data_member_names(pkg_path: Path) -> List[str]:
    """Return the member names stored in the data archive of a .nipkg."""
    with open(pkg_path, "rb") as package_file:
        assert package_file.read(8) == b"!<arch>\n"

        while True:
            header = package_file.read(60)
            if not header:
                break
            member_name = header[:16].decode("utf-8").strip()
            member_size = int(header[48:58].decode("ascii").strip())
            member_data = package_file.read(member_size)
            if member_size % 2:
                package_file.read(1)

            if member_name == "data.tar.gz":
                with tarfile.open(fileobj=io.BytesIO(member_data), mode="r:gz") as archive:
                    return [member.name for member in archive.getmembers()]

    raise AssertionError("data.tar.gz not found in package")


def _read_data_member_payloads(pkg_path: Path, member_name: str) -> List[bytes]:
    """Return all payloads for a given member name in the data archive of a .nipkg."""
    with open(pkg_path, "rb") as package_file:
        assert package_file.read(8) == b"!<arch>\n"

        while True:
            header = package_file.read(60)
            if not header:
                break
            archive_member_name = header[:16].decode("utf-8").strip()
            member_size = int(header[48:58].decode("ascii").strip())
            member_data = package_file.read(member_size)
            if member_size % 2:
                package_file.read(1)

            if archive_member_name == "data.tar.gz":
                payloads: List[bytes] = []
                with tarfile.open(fileobj=io.BytesIO(member_data), mode="r:gz") as archive:
                    for archive_member in archive.getmembers():
                        if archive_member.name == member_name:
                            extracted = archive.extractfile(archive_member)
                            assert extracted is not None
                            payloads.append(extracted.read())
                return payloads

    raise AssertionError("data.tar.gz not found in package")


@pytest.fixture(autouse=True)
def _no_profile_workspace() -> Any:
    """Prevent profile workspace default from interfering with tests."""
    with patch("slcli.workspace_utils.get_default_workspace", return_value=None):
        yield


def test_webapp_help_omits_legacy_init_command() -> None:
    runner = CliRunner()

    result = runner.invoke(cli, ["webapp", "--help"])
    rendered_command_names = []
    for line in unstyle(result.output).splitlines():
        command_line = line.strip("\N{BOX DRAWINGS LIGHT VERTICAL} ")
        command_name = command_line.split(maxsplit=1)[0] if command_line else ""
        if command_name in {"init", "new"}:
            rendered_command_names.append(command_name)

    assert result.exit_code == 0
    assert "init" not in rendered_command_names
    assert "new" in rendered_command_names


def test_webapp_init_help_points_to_new_command() -> None:
    runner = CliRunner()

    result = runner.invoke(cli, ["webapp", "init", "--help"])

    assert result.exit_code == 0
    assert "Compatibility-only" in result.output
    assert "slcli webapp new" in result.output


def test_webapp_list_accepts_short_format_alias(monkeypatch: MonkeyPatch) -> None:
    runner = CliRunner()
    monkeypatch.setattr(
        "slcli.webapp_click._query_webapps_http",
        lambda *_args, **_kwargs: [
            {
                "id": "webapp-1",
                "name": "Dashboard",
                "workspace": "workspace-1",
                "type": "WebVI",
            }
        ],
    )
    monkeypatch.setattr("slcli.webapp_click.get_workspace_map", lambda: {})

    result = runner.invoke(cli, ["webapp", "list", "-f", "json"])

    assert result.exit_code == 0
    assert loads(result.output) == [
        {
            "id": "webapp-1",
            "name": "Dashboard",
            "workspace": "workspace-1",
            "type": "WebVI",
        }
    ]


def test_webapp_init_creates_starter_files(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    target = tmp_path / "webapp_skel"
    result = runner.invoke(cli, ["webapp", "init", str(target)])
    assert result.exit_code == 0
    assert (target / "PROMPTS.md").exists()
    assert (target / "START_HERE.md").exists()
    assert not (target / "README.md").exists()

    prompts = (target / "PROMPTS.md").read_text(encoding="utf-8")
    starter = (target / "START_HERE.md").read_text(encoding="utf-8")

    assert "slcli webapp new <app-name>" in prompts
    assert "Bootstrap this directory into a maintainable Angular 21 SystemLink webapp" in prompts
    expected_cli_command = (
        f"npx -y @angular/cli@{webapp_bootstrap._WEBAPP_SUPPORTED_ANGULAR_MAJOR} new"
    )
    assert expected_cli_command in prompts
    assert expected_cli_command in starter
    assert "Angular CLI remains the source of truth" in starter
    assert "Use `slcli webapp new <app-name>`" in starter
    assert "@ni/nimble-angular" in starter


def test_webapp_init_starter_creates_prompts(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    target = tmp_path / "ng_app"
    result = runner.invoke(cli, ["webapp", "init", str(target)])
    assert result.exit_code == 0
    assert (target / "PROMPTS.md").exists()
    assert (target / "START_HERE.md").exists()
    prompts = (target / "PROMPTS.md").read_text(encoding="utf-8")
    assert "bundled `slcli` skill" in prompts
    assert "systemlink-clients-ts" in prompts
    assert "low-level manual path" in prompts
    starter = (target / "START_HERE.md").read_text(encoding="utf-8")
    assert "slcli webapp publish" in starter
    assert "Angular CLI remains the source of truth" in starter


def test_webapp_init_no_overwrite(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    target = tmp_path / "ng_app"
    target.mkdir()
    (target / "PROMPTS.md").write_text("existing")

    result = runner.invoke(cli, ["webapp", "init", str(target)])
    assert result.exit_code != 0
    assert "already exist" in result.output


def test_webapp_init_requires_directory(monkeypatch: MonkeyPatch) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    result = runner.invoke(cli, ["webapp", "init"])
    assert result.exit_code != 0
    assert "Missing argument 'DIRECTORY'" in result.output


def test_webapp_init_force_overwrite(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    target = tmp_path / "ng_app"
    target.mkdir()
    (target / "PROMPTS.md").write_text("old")
    (target / "START_HERE.md").write_text("old")

    result = runner.invoke(cli, ["webapp", "init", str(target), "--force"])
    assert result.exit_code == 0
    assert "bundled `slcli` skill" in (target / "PROMPTS.md").read_text(encoding="utf-8")


def test_webapp_init_installs_project_skills(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """Webapp init should install project-scoped skills for the manual starter path."""
    runner = CliRunner()
    patch_keyring(monkeypatch)

    target = tmp_path / "ng_skills"
    result = runner.invoke(cli, ["webapp", "init", str(target)])
    assert result.exit_code == 0
    assert "currently unavailable" not in result.output
    assert "currently unavailable" not in (target / "PROMPTS.md").read_text(encoding="utf-8")
    assert "currently unavailable" not in (target / "START_HERE.md").read_text(encoding="utf-8")
    assert (target / ".agents" / "skills" / "slcli" / "SKILL.md").exists()


def test_webapp_new_creates_host_ready_workspace(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    target = tmp_path / "coffee-roaster"
    result = runner.invoke(
        cli,
        [
            "webapp",
            "new",
            "coffee-roaster",
            "--directory",
            str(target),
            "--skip-install",
        ],
    )

    assert result.exit_code == 0
    assert (target / "package.json").exists()
    assert (target / "angular.json").exists()
    assert (target / "README.md").exists()
    assert (target / "src" / "app" / "app.module.ts").exists()
    assert (target / "src" / "app" / "app-routing.module.ts").exists()
    assert (target / "src" / "app" / "features" / "master-detail").exists()

    package_json = loads((target / "package.json").read_text(encoding="utf-8"))
    angular_json = loads((target / "angular.json").read_text(encoding="utf-8"))
    tsconfig_json = loads((target / "tsconfig.json").read_text(encoding="utf-8"))
    index_html = (target / "src" / "index.html").read_text(encoding="utf-8")
    localize_types = (target / "src" / "localize.d.ts").read_text(encoding="utf-8")
    locale_utils_path = target / "src" / "app" / "core" / "systemlink" / "systemlink-locale.ts"
    assert locale_utils_path.is_file()
    locale_utils = locale_utils_path.read_text(encoding="utf-8")
    runtime_languages = ("de", "en", "es", "fr", "ja", "ko", "zh")
    runtime_catalogs = {
        language: loads(
            (target / "src" / "locale" / f"messages.{language}.json").read_text(encoding="utf-8")
        )
        for language in runtime_languages
    }
    main_ts = (target / "src" / "main.ts").read_text(encoding="utf-8")
    app_component = (target / "src" / "app" / "app.component.ts").read_text(encoding="utf-8")
    app_module = (target / "src" / "app" / "app.module.ts").read_text(encoding="utf-8")
    app_routing = (target / "src" / "app" / "app-routing.module.ts").read_text(encoding="utf-8")
    app_shell = (target / "src" / "app" / "core" / "layout" / "app-shell.component.ts").read_text(
        encoding="utf-8"
    )
    app_shell_template = (
        target / "src" / "app" / "core" / "layout" / "app-shell.component.html"
    ).read_text(encoding="utf-8")
    app_root_template = (target / "src" / "app" / "app.component.html").read_text(encoding="utf-8")
    theme_sync_service = (
        target / "src" / "app" / "core" / "systemlink" / "theme-sync.service.ts"
    ).read_text(encoding="utf-8")
    master_detail_template = (
        target / "src" / "app" / "features" / "master-detail" / "master-detail-page.component.html"
    ).read_text(encoding="utf-8")
    theme_styles = (target / "src" / "styles.scss").read_text(encoding="utf-8")
    readme = (target / "README.md").read_text(encoding="utf-8")

    versions = webapp_bootstrap._WEBAPP_VERSION_MANIFEST["21"]
    assert package_json["dependencies"]["@ni/nimble-angular"] == versions["nimbleAngular"]
    assert package_json["dependencies"]["@ni/nimble-components"] == versions["nimbleComponents"]
    assert package_json["dependencies"]["@ni/ok-angular"] == versions["okAngular"]
    assert (
        package_json["dependencies"]["@ni/systemlink-clients-ts"] == versions["systemlinkClients"]
    )
    assert "@angular/platform-browser-dynamic" not in package_json["dependencies"]
    assert "@angular/animations" not in package_json["dependencies"]
    assert package_json["engines"]["node"] == ">=24"
    assert package_json["devDependencies"]["@angular/localize"] == versions["angular"]
    assert package_json["devDependencies"]["@angular/build"] == versions["angularBuild"]
    assert package_json["devDependencies"]["@angular/cli"] == versions["angularCli"]
    assert package_json["devDependencies"]["@cyclonedx/cyclonedx-npm"] == versions["cyclonedxNpm"]
    assert "@angular-devkit/build-angular" not in package_json["devDependencies"]
    detail_component = (target / "src/app/features/detail/detail-page.component.ts").read_text(
        encoding="utf-8"
    )
    top_level_table_component = (
        target / "src/app/features/top-level-table/top-level-table-page.component.ts"
    ).read_text(encoding="utf-8")
    assert "OkFvDashboardCardModule" in detail_component
    assert "OkFvToolbarModule" in detail_component
    assert "OkFvStickyHeaderModule" in top_level_table_component
    assert "OkFvToolbarModule" in top_level_table_component
    assert not (target / "src/app/shared/ok-layout.directive.ts").exists()
    compiler_options = tsconfig_json["compilerOptions"]
    assert compiler_options["rootDir"] == "./src"
    assert compiler_options["moduleResolution"] == "bundler"
    assert compiler_options["resolveJsonModule"] is True
    assert "baseUrl" not in compiler_options
    assert "downlevelIteration" not in compiler_options
    assert package_json["scripts"]["sbom"] == (
        "cyclonedx-npm --omit dev --output-format JSON "
        "--output-file sbom.cdx.json --validate --output-reproducible "
        "&& node scripts/filter-sbom.cjs sbom.cdx.json"
    )
    assert package_json["scripts"]["i18n:extract"] == "ng extract-i18n"
    assert "build:es" not in package_json["scripts"]
    assert localize_types == "import '@angular/localize';\n"
    project_config = angular_json["projects"]["coffee-roaster"]
    assert project_config["i18n"] == {"sourceLocale": "en-US"}
    assert project_config["architect"]["build"]["options"]["polyfills"] == [
        "zone.js",
        "@angular/localize/init",
    ]
    assert project_config["architect"]["extract-i18n"]["options"] == {
        "buildTarget": "coffee-roaster:build",
        "format": "json",
        "outFile": "messages.en.json",
        "outputPath": "src/locale",
    }
    development_build = angular_json["projects"]["coffee-roaster"]["architect"]["build"][
        "configurations"
    ]["development"]
    assert not {"buildOptimizer", "vendorChunk"}.intersection(development_build)
    assert (
        "spanish-demo"
        not in angular_json["projects"]["coffee-roaster"]["architect"]["build"]["configurations"]
    )
    assert "test" not in package_json["scripts"]
    assert "<base" not in index_html
    assert "bootstrapApplication(AppComponent" in main_ts
    assert "importProvidersFrom(AppModule)" in main_ts
    assert "getSystemLinkLanguage" in main_ts
    assert "loadTranslations" in main_ts
    assert "registerLocaleData" in main_ts
    assert "LOCALE_ID" in main_ts
    assert "provideZoneChangeDetection()" in main_ts
    assert main_ts.index("loadTranslations(") < main_ts.index("import('./app/app.component')")
    assert "language" in locale_utils
    assert "skyline-api-languages" in locale_utils
    assert "navigator?.languages" in locale_utils
    assert "...(globalThis.navigator?.languages ?? [])" in locale_utils
    assert "platformBrowserDynamic" not in main_ts
    assert "standalone: true" in app_component
    assert "AppShellComponent" in app_component
    assert "APP_BASE_HREF" in app_module
    assert "bootstrap:" not in app_module
    assert "CUSTOM_ELEMENTS_SCHEMA" not in app_module
    assert "CommonModule" in app_module
    assert "BrowserModule" not in app_module
    assert "MasterDetailPageComponent" in app_module
    assert "standalone: true" in app_shell
    assert "RouterModule" in app_shell
    assert "AppRoutingModule" not in app_shell
    assert '<header class="shell__header">' not in app_shell_template
    assert "$localize`Overview`" in app_shell
    assert '<nimble-theme-provider [theme]="themeSync.theme">' in app_root_template
    assert "private readonly autoSync = true;" in theme_sync_service
    assert "MutationObserver" in theme_sync_service
    assert "--app-background: #{$ni-nimble-application-background-color};" in theme_styles
    assert "i18n" in master_detail_template
    assert "device.lastSeen | date:'medium'" in master_detail_template
    assert "device.calibrationDue | date:'mediumDate':'UTC'" in master_detail_template
    assert "useHash: true" in app_routing
    assert "path: 'master-detail'" in app_routing
    assert (
        angular_json["projects"]["coffee-roaster"]["architect"]["build"]["builder"]
        == "@angular/build:application"
    )
    assert (
        angular_json["projects"]["coffee-roaster"]["architect"]["build"]["options"]["browser"]
        == "src/main.ts"
    )
    assert "test" not in angular_json["projects"]["coffee-roaster"]["architect"]
    assert (
        angular_json["projects"]["coffee-roaster"]["architect"]["build"]["configurations"][
            "production"
        ]["optimization"]["styles"]["inlineCritical"]
        is False
    )
    assert (
        angular_json["projects"]["coffee-roaster"]["architect"]["build"]["configurations"][
            "production"
        ]["budgets"][0]["maximumWarning"]
        == "1.25MB"
    )
    assert "slcli webapp publish dist/coffee-roaster" in readme
    assert "Top-level Table" in readme
    assert "Node.js 24+ declared" in readme
    assert "standalone root bootstrap" in readme
    assert "warning budget tuned" in readme
    assert "runtime-only CycloneDX document" in readme
    assert "project-root" in readme
    assert "outside `dist/`" in readme
    assert "omits a default test runner setup" in readme
    assert "npm run i18n:extract" in readme
    assert "SystemLink language preference" in readme
    assert "loadTranslations" in readme
    assert "npm run build:es" not in readme
    assert (
        runtime_catalogs["fr"]["translations"]["webappLocalizationTitle"]
        == "Aperçu de la localisation"
    )
    assert (
        runtime_catalogs["es"]["translations"]["webappLocalizationMessage"]
        == "Este mensaje sigue el idioma seleccionado en SystemLink."
    )
    assert runtime_catalogs["en"]["locale"] == "en-US"
    assert "Production smoke" in runtime_catalogs["en"]["translations"].values()
    assert all(
        {
            "webappLocalizationTitle",
            "webappLocalizationMessage",
            "webappLocalizationFormattingHint",
            "webappLocalizationDateLabel",
            "webappLocalizationQuantityLabel",
        }.issubset(runtime_catalogs[language]["translations"])
        for language in runtime_languages
    )
    english_messages = set(runtime_catalogs["en"]["translations"].values())
    assert {"Overview", "Master Detail", "Top-level Table"}.issubset(english_messages)
    detail_component = (target / "src/app/features/detail/detail-page.component.ts").read_text(
        encoding="utf-8"
    )
    detail_template = (target / "src/app/features/detail/detail-page.component.html").read_text(
        encoding="utf-8"
    )
    for message in (
        "Pass rate",
        "Tests run",
        "Mean duration",
        "Open issues",
        "Pass rate trend: 90.1% to 94.2% over 7 days",
        "Daily tests run: 152 to 212 over 7 days",
        "Mean duration trend: 4m 50s to 4m 12s over 7 days",
        "Open issues by severity: 3 high, 4 low",
    ):
        assert f"$localize`{message}`" in detail_component
        assert message in english_messages
    assert "<nimble-tab i18n>Comments ({{ comments.length }})</nimble-tab>" in detail_template
    assert "Comments ({$INTERPOLATION})" in english_messages
    assert "## Localization" in readme
    assert "## Theming" in readme
    assert "Skipped npm install, npm run sbom, and npm run build" in result.output


def test_webapp_new_with_nimble_only_keeps_template_base_dependencies(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    target = tmp_path / "nimble-only"
    result = runner.invoke(
        cli,
        [
            "webapp",
            "new",
            "nimble-only",
            "--directory",
            str(target),
            "--skip-install",
            "--with",
            "nimble",
            "--routing",
            "path",
        ],
    )

    assert result.exit_code == 0

    package_json = loads((target / "package.json").read_text(encoding="utf-8"))
    dependencies = package_json["dependencies"]

    assert (
        dependencies["@ni/nimble-angular"]
        == webapp_bootstrap._WEBAPP_VERSION_MANIFEST["21"]["nimbleAngular"]
    )
    assert "@ni/systemlink-clients-ts" not in dependencies
    assert "@ni/ok-angular" not in dependencies
    assert "@ni/ok-components" not in dependencies
    assert "@tanstack/charts" not in dependencies
    assert not (target / "src/app/bulk-edit").exists()
    assert not (target / "src/app/features/detail").exists()
    assert not (target / "src/app/features/top-level-table").exists()
    assert "path: 'bulk-edit'" not in (target / "src/app/app-routing.module.ts").read_text(
        encoding="utf-8"
    )

    app_module = (target / "src" / "app" / "app.module.ts").read_text(encoding="utf-8")
    master_detail_html = (
        target / "src" / "app" / "features" / "master-detail" / "master-detail-page.component.html"
    ).read_text(encoding="utf-8")

    assert "@ni/ok-angular" not in app_module
    assert "OkFvMasterDetailListModule" not in app_module
    assert "ok-fv-master-detail-list" not in master_detail_html
    assert "nimble-select" in master_detail_html
    assert "nimble-list-option" in master_detail_html
    assert 'class="master-detail__filter"' not in master_detail_html
    assert 'filter-mode="standard"' in master_detail_html
    assert "<ng-container i18n>Devices</ng-container>" in master_detail_html
    master_detail_spec = (target / "e2e/master-detail.e2e.ts").read_text(encoding="utf-8")
    assert "const useHash: boolean = false;" in master_detail_spec
    assert "name: 'Devices'" in master_detail_spec
    assert "Filter devices" not in master_detail_spec


def test_webapp_new_accepts_ok_feature_pack(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    target = tmp_path / "ok-pack"
    result = runner.invoke(
        cli,
        [
            "webapp",
            "new",
            "ok-pack",
            "--directory",
            str(target),
            "--skip-install",
            "--with",
            "nimble,ok",
        ],
    )

    assert result.exit_code == 0
    package_json = loads((target / "package.json").read_text(encoding="utf-8"))

    assert (
        package_json["dependencies"]["@ni/ok-angular"]
        == webapp_bootstrap._WEBAPP_VERSION_MANIFEST["21"]["okAngular"]
    )
    assert (
        package_json["dependencies"]["@ni/ok-components"]
        == webapp_bootstrap._WEBAPP_VERSION_MANIFEST["21"]["okComponents"]
    )
    assert (
        package_json["dependencies"]["@tanstack/charts"]
        == webapp_bootstrap._WEBAPP_REACT_VERSIONS["charts"]
    )
    assert "@ni/systemlink-clients-ts" not in package_json["dependencies"]


def test_webapp_new_force_preserves_incompatible_ok_sources(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)
    target = tmp_path / "existing-app"
    args = ["webapp", "new", "existing-app", "--directory", str(target), "--skip-install"]
    assert runner.invoke(cli, args).exit_code == 0
    package = target / "package.json"
    source = target / "src/app/bulk-edit/model.ts"
    original_package = package.read_bytes()
    original_source = source.read_bytes()

    result = runner.invoke(cli, [*args, "--force", "--with", "nimble"])

    assert result.exit_code == ExitCodes.INVALID_INPUT
    assert "remove the incompatible files yourself" in result.output
    assert package.read_bytes() == original_package
    assert source.read_bytes() == original_source


def test_webapp_new_accepts_spright_feature_pack(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    target = tmp_path / "spright-pack"
    result = runner.invoke(
        cli,
        [
            "webapp",
            "new",
            "spright-pack",
            "--directory",
            str(target),
            "--skip-install",
            "--with",
            "nimble,spright",
        ],
    )

    assert result.exit_code == 0
    package_json = loads((target / "package.json").read_text(encoding="utf-8"))

    assert (
        package_json["dependencies"]["@ni/nimble-components"]
        == webapp_bootstrap._WEBAPP_VERSION_MANIFEST["21"]["nimbleComponents"]
    )
    assert (
        package_json["dependencies"]["@ni/spright-angular"]
        == webapp_bootstrap._WEBAPP_VERSION_MANIFEST["21"]["sprightAngular"]
    )


def test_webapp_sbom_filter_removes_development_components(tmp_path: Path) -> None:
    node_path = shutil.which("node")
    if node_path is None:
        pytest.skip("Node.js is required to test the generated SBOM filter")

    nested_runtime = {
        "type": "library",
        "name": "rxjs",
        "version": "7.8.2",
        "bom-ref": "nested-runtime",
    }
    nested_development = {
        "type": "library",
        "name": "typescript",
        "version": "5.9.3",
        "bom-ref": "nested-development",
        "properties": [{"name": "cdx:npm:package:development", "value": "true"}],
    }
    nested_development_child = {
        "type": "library",
        "name": "development-child",
        "version": "1.0.0",
        "bom-ref": "nested-development-child",
    }
    nested_development_parent = {
        "type": "library",
        "name": "development-parent",
        "version": "1.0.0",
        "bom-ref": "nested-development-parent",
        "properties": [{"name": "cdx:npm:package:development", "value": "true"}],
        "components": [nested_development_child],
    }
    runtime_component = {
        "type": "library",
        "name": "webapp",
        "version": "0.1.0",
        "bom-ref": "runtime",
        "components": [nested_development, nested_runtime],
    }
    top_level_development = {
        "type": "library",
        "name": "@angular/build",
        "version": "21.2.33",
        "bom-ref": "top-level-development",
        "properties": [{"name": "cdx:npm:package:development", "value": "true"}],
    }
    sbom_path = tmp_path / "sbom.cdx.json"
    sbom_path.write_text(
        dumps(
            {
                "bomFormat": "CycloneDX",
                "specVersion": "1.6",
                "version": 1,
                "components": [runtime_component, top_level_development, nested_development_parent],
                "dependencies": [
                    {
                        "ref": "runtime",
                        "dependsOn": [
                            "nested-development",
                            "nested-runtime",
                            "top-level-development",
                            "nested-development-parent",
                        ],
                    },
                    {"ref": "top-level-development", "dependsOn": []},
                    {
                        "ref": "nested-development-parent",
                        "dependsOn": ["nested-development-child"],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    script_path = (
        Path(__file__).parents[2]
        / "slcli"
        / "webapp_templates"
        / "shared"
        / "scripts"
        / "filter-sbom.cjs"
    )
    subprocess.run([node_path, str(script_path), str(sbom_path)], check=True)

    filtered = loads(sbom_path.read_text(encoding="utf-8"))
    assert filtered["components"] == [
        {
            "type": "library",
            "name": "webapp",
            "version": "0.1.0",
            "bom-ref": "runtime",
            "components": [nested_runtime],
        }
    ]
    assert filtered["dependencies"] == [{"ref": "runtime", "dependsOn": ["nested-runtime"]}]


@pytest.mark.parametrize("toolchain", [None, "vite-plus"])
@pytest.mark.parametrize("theme_sync", ["auto", "off"])
def test_webapp_new_react_generates_hosted_starter(
    tmp_path: Path, monkeypatch: MonkeyPatch, toolchain: str | None, theme_sync: str
) -> None:
    patch_keyring(monkeypatch)
    target = tmp_path / "react-starter"
    arguments = [
        "webapp",
        "new",
        "React Starter",
        "--framework",
        "react",
        "--directory",
        str(target),
        "--skip-install",
        "--plugin-manager",
        "--theme-sync",
        theme_sync,
    ]
    if toolchain:
        arguments.extend(["--toolchain", toolchain])
    result = CliRunner().invoke(cli, arguments)

    assert result.exit_code == 0, result.output
    package = loads((target / "package.json").read_text(encoding="utf-8"))
    config = loads((target / "nipkg.config.json").read_text(encoding="utf-8"))
    assert "@ni/nimble-react" in package["dependencies"]
    assert "@ni/ok-components" in package["dependencies"]
    assert (
        package["devDependencies"]["typescript"]
        == webapp_bootstrap._WEBAPP_REACT_VERSIONS["typescript"]
    )
    assert (
        package["dependencies"]["@ni/ok-components"]
        == webapp_bootstrap._WEBAPP_REACT_VERSIONS["okComponents"]
    )
    assert (
        package["dependencies"]["@tanstack/charts"]
        == webapp_bootstrap._WEBAPP_REACT_VERSIONS["charts"]
    )
    assert (target / "src/app/bulk-edit/mount.ts").is_file()
    assert (target / "src/app/bulk-edit/model.ts").is_file()
    assert 'path: "/bulk-edit"' in (target / "src/app/app.tsx").read_text(encoding="utf-8")
    app = (target / "src/app/app.tsx").read_text(encoding="utf-8")
    assert 'path: "/assets"' not in app
    assert 'href="#/assets"' not in app
    assert not (target / "src/app/assets-page.tsx").exists()
    assert 'path: "/top-level-table"' in app
    assert 'path: "/detail"' in app
    assert 'path: "/master-detail"' in app
    assert "<NimbleSwitch" in app
    assert f"observeTheme(setTheme, {str(theme_sync == 'auto').lower()})" in app
    for name in ("top-level-table-page.tsx", "detail-page.tsx", "master-detail-page.tsx"):
        assert (target / "src/app" / name).is_file()
    for name in ("top-level-table", "detail-page", "bulk-edit", "master-detail"):
        assert (target / "e2e" / f"{name}.e2e.ts").is_file()
    assert package["scripts"]["test:e2e"] == "playwright test"
    assert "@playwright/test" in package["devDependencies"]
    assert "@ni/systemlink-clients-ts" in package["dependencies"]
    assert not any(name.startswith("@angular/") for name in package["dependencies"])
    assert package["allowScripts"] == {"@parcel/watcher": False, "fsevents": False}
    assert config["buildDir"] == "dist/react-starter"
    assert config["buildCommand"] == "npm run build"
    assert config["slPluginManagerTags"] == "systemlink,webapp,react"
    assert package["scripts"]["pack:webapp"] == "slcli webapp pack --config nipkg.config.json"
    assert "dist/react-starter" in package["scripts"]["publish:webapp"]
    assert (target / "scripts" / "filter-sbom.cjs").is_file()
    assert (target / "src/app/core/systemlink/systemlink-locale.ts").is_file()
    assert not (target / "angular.json").exists()
    assert not (target / "node_modules").exists()
    for path in target.rglob("*"):
        if path.is_file():
            assert not re.search(r"\{\{[A-Z_]+\}\}", path.read_text(encoding="utf-8"))
    vite_config = (target / "vite.config.ts").read_text(encoding="utf-8")
    assert 'base: "./"' in vite_config
    assert "assetsInlineLimit: 0" in vite_config
    if toolchain == "vite-plus":
        assert package["scripts"]["start"] == "vp dev"
        assert package["devDependencies"]["vite"] == package["overrides"]["vite"]
        assert package["overrides"]["vite"].endswith(
            "@" + webapp_bootstrap._WEBAPP_REACT_VERSIONS["vitePlusCore"]
        )
        assert 'from "vite-plus"' in vite_config
    else:
        assert package["scripts"]["start"] == "vite"
        assert "vite-plus" not in package["devDependencies"]
        assert 'from "vite"' in vite_config


@pytest.mark.parametrize(
    "options, message",
    [
        (["--toolchain", "vite-plus"], "does not support --toolchain"),
        (["--framework", "react", "--toolchain", "angular-cli"], "does not support --toolchain"),
        (["--framework", "react", "--routing", "path"], "only --routing hash"),
        (["--framework", "react", "--with", "nimble,clients,ok"], "exactly --with nimble,clients"),
        (["--framework", "react", "--with", "nimble"], "exactly --with nimble,clients"),
    ],
)
def test_webapp_new_rejects_unsupported_combinations_before_writing(
    tmp_path: Path, monkeypatch: MonkeyPatch, options: List[str], message: str
) -> None:
    patch_keyring(monkeypatch)
    target = tmp_path / "unsupported"
    result = CliRunner().invoke(
        cli, ["webapp", "new", "unsupported", "--directory", str(target), *options]
    )
    assert result.exit_code == ExitCodes.INVALID_INPUT, result.output
    assert message in result.output
    assert not target.exists()


def test_webapp_new_react_dry_run_includes_shared_files_and_toolchain(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    patch_keyring(monkeypatch)
    target = tmp_path / "react-dry-run"
    result = CliRunner().invoke(
        cli,
        [
            "webapp",
            "new",
            "preview",
            "--framework",
            "react",
            "--toolchain",
            "vite-plus",
            "--directory",
            str(target),
            "--dry-run",
        ],
    )
    assert result.exit_code == 0, result.output
    assert not target.exists()
    assert "Toolchain: vite-plus" in result.output
    assert "scripts/filter-sbom.cjs" in result.output
    assert "src/app/bulk-edit/mount.ts" in result.output
    assert "vite-plus@" in result.output
    assert "Angular localize" not in result.output


def test_webapp_new_dry_run_does_not_write_files(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    target = tmp_path / "yield-dashboard"
    result = runner.invoke(
        cli,
        [
            "webapp",
            "new",
            "yield-dashboard",
            "--directory",
            str(target),
            "--dry-run",
        ],
    )

    assert result.exit_code == 0
    assert not target.exists()
    assert "Webapp generation dry run" in result.output
    assert "Package list:" in result.output
    assert "Config mutations:" in result.output
    assert "src/app/app.module.ts" in result.output


def test_template_relative_file_list_normalizes_windows_paths(monkeypatch: MonkeyPatch) -> None:
    class FakeWindowsFile:
        def __init__(self, raw_path: str) -> None:
            self._path = PureWindowsPath(raw_path)

        def is_file(self) -> bool:
            return True

        def relative_to(self, other: Path) -> PureWindowsPath:
            return self._path.relative_to(PureWindowsPath(str(other)))

    def fake_rglob(_self: Path, _pattern: str) -> list[FakeWindowsFile]:
        return [
            FakeWindowsFile("C:/template/src/app/app.module.ts"),
            FakeWindowsFile("C:/template/src/styles.scss"),
        ]

    monkeypatch.setattr(Path, "rglob", fake_rglob)

    assert webapp_bootstrap._template_relative_file_list(Path("C:/template")) == [
        "src/app/app.module.ts",
        "src/styles.scss",
    ]


def test_webapp_new_plugin_manager_writes_packaging_metadata(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    target = tmp_path / "asset-browser"
    result = runner.invoke(
        cli,
        [
            "webapp",
            "new",
            "asset-browser",
            "--directory",
            str(target),
            "--skip-install",
            "--plugin-manager",
            "--publish-name",
            "Asset Browser",
            "--workspace",
            "Training - April 2026",
        ],
    )

    assert result.exit_code == 0
    assert (target / "icon.svg").exists()
    assert (target / "nipkg.config.json").exists()
    package_json = loads((target / "package.json").read_text(encoding="utf-8"))
    pack_config = loads((target / "nipkg.config.json").read_text(encoding="utf-8"))

    assert package_json["scripts"]["pack:webapp"] == "slcli webapp pack --config nipkg.config.json"
    assert pack_config["package"] == "asset-browser"
    assert pack_config["displayName"] == "Asset Browser"
    assert pack_config["buildDir"] == "dist/asset-browser"
    assert "npm run pack:webapp" in result.output


def test_webapp_new_angular_includes_all_example_routes(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    target = tmp_path / "angular-example"
    result = runner.invoke(
        cli,
        [
            "webapp",
            "new",
            "angular-example",
            "--directory",
            str(target),
            "--skip-install",
        ],
    )

    assert result.exit_code == 0

    routing = (target / "src" / "app" / "app-routing.module.ts").read_text(encoding="utf-8")
    shell = (target / "src" / "app" / "core" / "layout" / "app-shell.component.ts").read_text(
        encoding="utf-8"
    )
    readme = (target / "README.md").read_text(encoding="utf-8")

    for route in ("", "bulk-edit", "top-level-table", "detail", "master-detail"):
        assert f"path: '{route}'" in routing
    for route in ("assets", "datasets", "operations", "settings"):
        assert f"path: '{route}'" not in routing
    for label in ("Bulk Edit", "Top-level Table", "Detail", "Master Detail"):
        assert label in shell
        assert label in readme
    for file in (
        "src/app/features/detail/detail-page.component.ts",
        "src/app/features/top-level-table/top-level-table-page.component.ts",
        "src/app/features/bulk-edit/bulk-edit-page.component.ts",
        "src/app/bulk-edit/mount.ts",
        "e2e/master-detail.e2e.ts",
        "e2e/detail-page.e2e.ts",
        "e2e/tsconfig.json",
    ):
        assert (target / file).is_file()
    assert not (target / "src/app/features/assets/assets-page.component.ts").exists()


@pytest.mark.parametrize("framework", ["angular", "react"])
def test_webapp_new_has_no_template_selection(
    tmp_path: Path, monkeypatch: MonkeyPatch, framework: str
) -> None:
    patch_keyring(monkeypatch)
    help_result = CliRunner().invoke(cli, ["webapp", "new", "--help"])
    assert "--template" not in help_result.output
    target = tmp_path / framework
    result = CliRunner().invoke(
        cli,
        [
            "webapp",
            "new",
            framework,
            "--framework",
            framework,
            "--directory",
            str(target),
            "--template",
            "blank",
            "--skip-install",
        ],
    )
    assert result.exit_code == ExitCodes.INVALID_INPUT
    assert "No such option" in result.output
    assert "--template" in result.output
    assert not target.exists()


def test_resolve_webapp_template_directory_reports_framework(
    monkeypatch: MonkeyPatch,
) -> None:
    monkeypatch.setattr(webapp_bootstrap, "_webapp_templates_dir_candidates", lambda: [])

    with pytest.raises(FileNotFoundError) as exc_info:
        webapp_bootstrap._resolve_webapp_template_directory("angular")

    assert "framework 'angular'" in str(exc_info.value)


def test_webapp_new_runs_install_and_build(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)
    monkeypatch.setattr(webapp_bootstrap.shutil, "which", lambda command: command)

    commands: List[List[str]] = []

    class Completed:
        def __init__(self) -> None:
            self.returncode = 0
            self.stdout = ""
            self.stderr = ""

    def fake_run(*args: Any, **kwargs: Any) -> Completed:
        commands.append(list(args[0]))
        assert kwargs["cwd"] == tmp_path / "build-check"
        assert kwargs["encoding"] == "utf-8"
        assert kwargs["errors"] == "replace"
        return Completed()

    monkeypatch.setattr("slcli.webapp_bootstrap.subprocess.run", fake_run)

    result = runner.invoke(
        cli,
        ["webapp", "new", "build-check", "--directory", str(tmp_path / "build-check")],
    )

    assert result.exit_code == 0
    npm_executable = "npm.cmd" if webapp_bootstrap.sys.platform == "win32" else "npm"
    assert commands == [
        [npm_executable, "install"],
        [npm_executable, "run", "sbom"],
        [npm_executable, "run", "build"],
    ]
    assert "npm run sbom and npm run build passed" in result.output


def test_webapp_new_reports_missing_prerequisites(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)
    monkeypatch.setattr(webapp_bootstrap.shutil, "which", lambda command: None)

    target = tmp_path / "missing-tools"
    result = runner.invoke(cli, ["webapp", "new", "missing-tools", "--directory", str(target)])

    assert result.exit_code == ExitCodes.GENERAL_ERROR
    assert "Missing required webapp dependencies: Node.js, npm" in result.output
    assert "Node.js 24+" in result.output
    assert not target.exists()


def test_webapp_local_command_uses_npm_cmd_on_windows(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    commands: List[List[str]] = []

    class Completed:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(*args: Any, **kwargs: Any) -> Completed:
        commands.append(list(args[0]))
        return Completed()

    monkeypatch.setattr(webapp_bootstrap.sys, "platform", "win32")
    monkeypatch.setattr("slcli.webapp_bootstrap.subprocess.run", fake_run)

    webapp_bootstrap._run_webapp_local_command(tmp_path, ["npm", "install"], "npm install")

    assert commands == [["npm.cmd", "install"]]


def test_webapp_manifest_init_writes_pack_config_only(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    target = tmp_path / "my-dashboard"
    icon_source = tmp_path / "shared-icon.svg"
    icon_source.write_text("<svg></svg>", encoding="utf-8")
    result = runner.invoke(
        cli,
        [
            "webapp",
            "manifest",
            "init",
            str(target),
            "--description",
            "A dashboard for monitoring fleet status and calibration trends.",
            "--section",
            "Dashboard",
            "--maintainer",
            "Test User <test@example.com>",
            "--license",
            "MIT",
            "--icon-file",
            str(icon_source),
            "--homepage",
            "https://example.com/my-dashboard",
            "--tags",
            "dashboard,monitoring,assets",
            "--min-server-version",
            "2024 Q4",
        ],
    )

    assert result.exit_code == 0

    config = loads((target / "nipkg.config.json").read_text(encoding="utf-8"))

    assert config["package"] == "my-dashboard"
    assert config["version"] == "0.1.0"
    assert config["displayName"] == "My Dashboard"
    assert config["section"] == "Dashboard"
    assert config["maintainer"] == "Test User <test@example.com>"
    assert config["xbPlugin"] == "webapp"
    assert config["slPluginManagerTags"] == "dashboard,monitoring,assets"
    assert config["slPluginManagerMinServerVersion"] == "2024 Q4"
    assert config["buildDir"] == "dist/my-dashboard/browser"
    assert config["buildCommand"] == "npm run build"
    assert config["iconFile"] == "shared-icon.svg"
    assert "nipkgFile" not in config
    assert not (target / "manifest.json").exists()
    assert (target / "shared-icon.svg").exists()


def test_webapp_manifest_init_defaults_build_dir_from_directory_not_package(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    target = tmp_path / "angular-app"
    icon_source = tmp_path / "dashboard-icon.svg"
    icon_source.write_text("<svg></svg>", encoding="utf-8")
    result = runner.invoke(
        cli,
        [
            "webapp",
            "manifest",
            "init",
            str(target),
            "--package",
            "plugin-catalog-entry",
            "--description",
            "A dashboard for monitoring fleet status and calibration trends.",
            "--section",
            "Dashboard",
            "--maintainer",
            "Test User <test@example.com>",
            "--license",
            "MIT",
            "--icon-file",
            str(icon_source),
        ],
    )

    assert result.exit_code == 0

    config = loads((target / "nipkg.config.json").read_text(encoding="utf-8"))

    assert config["package"] == "plugin-catalog-entry"
    assert config["buildDir"] == "dist/angular-app/browser"


def test_webapp_manifest_init_rejects_invalid_metadata(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    target = tmp_path / "bad-dashboard"
    icon_source = tmp_path / "bad-dashboard.svg"
    icon_source.write_text("<svg></svg>", encoding="utf-8")
    result = runner.invoke(
        cli,
        [
            "webapp",
            "manifest",
            "init",
            str(target),
            "--version",
            "1.0",
            "--description",
            "too short",
            "--section",
            "D",
            "--maintainer",
            "not-an-email",
            "--license",
            "M",
            "--icon-file",
            str(icon_source),
        ],
    )

    assert result.exit_code == ExitCodes.INVALID_INPUT
    assert "version must be strict semver" in result.output
    assert "description must be at least 20 characters" in result.output
    assert "maintainer must be in the format" in result.output
    assert not (target / "bad-dashboard.svg").exists()


def test_webapp_manifest_init_does_not_copy_icon_when_config_exists(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    target = tmp_path / "existing-manifest"
    target.mkdir()
    (target / "nipkg.config.json").write_text("{}", encoding="utf-8")
    icon_source = tmp_path / "existing-icon.svg"
    icon_source.write_text("<svg></svg>", encoding="utf-8")

    result = runner.invoke(
        cli,
        [
            "webapp",
            "manifest",
            "init",
            str(target),
            "--description",
            "A dashboard for monitoring fleet status and calibration trends.",
            "--section",
            "Dashboard",
            "--maintainer",
            "Test User <test@example.com>",
            "--license",
            "MIT",
            "--icon-file",
            str(icon_source),
        ],
    )

    assert result.exit_code == ExitCodes.INVALID_INPUT
    assert "nipkg.config.json already exist" in result.output
    assert not (target / "existing-icon.svg").exists()


def test_webapp_manifest_init_rejects_schema_length_limits_and_unknown_fields(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    target = tmp_path / "too-long"
    config_path = target / "invalid.json"
    target.mkdir()
    (target / "icon.svg").write_text("<svg></svg>", encoding="utf-8")
    invalid_config = {
        "package": "p" * 101,
        "version": "1.2.3",
        "displayName": "D" * 201,
        "description": "A" * 5001,
        "section": "Dashboard",
        "maintainer": "Test User <test@example.com>",
        "license": "MIT",
        "xbPlugin": "webapp",
        "iconFile": "icon.svg",
        "unexpected": "value",
    }
    config_path.write_text(
        dumps(invalid_config),
        encoding="utf-8",
    )

    result = runner.invoke(
        cli,
        [
            "webapp",
            "pack",
            str(target),
            "--config",
            str(config_path),
        ],
    )

    assert result.exit_code == ExitCodes.INVALID_INPUT
    assert "package must be at most 100 characters" in result.output
    assert "displayName must be at most 200 characters" in result.output
    assert "description must be at most 5000 characters" in result.output
    assert "unexpected field(s): unexpected" in result.output


def test_webapp_pack_creates_nipkg(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    folder = tmp_path / "site"
    folder.mkdir()
    (folder / "index.html").write_text("hello")

    out = tmp_path / "site_out.nipkg"
    result = runner.invoke(cli, ["webapp", "pack", str(folder), "--output", str(out)])
    assert result.exit_code == 0
    assert out.exists()
    # verify it's a Debian-style ar archive (.nipkg)
    with open(out, "rb") as f:
        magic = f.read(8)
    assert magic == b"!<arch>\n"

    # Simple check that the archive contains the standard members by searching bytes
    data = out.read_bytes()
    assert b"debian-binary" in data
    assert b"control.tar.gz" in data
    assert b"data.tar.gz" in data


def test_webapp_pack_uses_plugin_manager_metadata_from_config(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    project_dir = tmp_path / "plugin-project"
    build_dir = project_dir / "dist" / "plugin-project" / "browser"
    build_dir.mkdir(parents=True)
    (build_dir / "index.html").write_text("hello", encoding="utf-8")
    (project_dir / "icon.svg").write_text("<svg></svg>", encoding="utf-8")

    config_path = project_dir / "nipkg.config.json"
    config_path.write_text(
        """
{
  "package": "plugin-project",
  "version": "1.2.3",
  "displayName": "Plugin Project",
  "description": "A plugin for monitoring assets and publishing fleet dashboards.",
  "section": "Monitoring",
  "maintainer": "Plugin Team <plugins@example.com>",
  "homepage": "https://example.com/plugin-project",
  "license": "MIT",
  "xbPlugin": "webapp",
  "slPluginManagerTags": "monitoring,assets,webapp",
  "slPluginManagerMinServerVersion": "2024 Q4",
    "iconFile": "icon.svg",
  "buildDir": "dist/plugin-project/browser",
  "buildCommand": "npm run build"
}
""".strip(),
        encoding="utf-8",
    )

    output_path = tmp_path / "plugin-project_1.2.3_all.nipkg"
    result = runner.invoke(
        cli,
        [
            "webapp",
            "pack",
            "--config",
            str(config_path),
            "--output",
            str(output_path),
        ],
    )

    assert result.exit_code == 0
    manifest_path = project_dir / "manifest.json"
    manifest = loads(manifest_path.read_text(encoding="utf-8"))
    control_file = _read_control_file(output_path)
    assert manifest["schemaVersion"] == 2
    assert manifest["nipkgFile"] == "plugin-project_1.2.3_all.nipkg"
    assert manifest["sha256"] == sha256(output_path.read_bytes()).hexdigest()
    assert "Package: plugin-project" in control_file
    assert "Version: 1.2.3" in control_file
    assert "Section: Monitoring" in control_file
    assert "Maintainer: Plugin Team <plugins@example.com>" in control_file
    assert "Homepage: https://example.com/plugin-project" in control_file
    assert "XB-DisplayName: Plugin Project" in control_file
    assert "XB-Plugin: webapp" in control_file
    assert "XB-SlPluginManagerLicense: MIT" in control_file
    assert "XB-SlPluginManagerTags: monitoring,assets,webapp" in control_file
    assert "XB-SlPluginManagerMinServerVersion: 2024 Q4" in control_file
    assert "XB-SlPluginManagerIcon: icon.svg" in control_file

    data_members = _read_data_member_names(output_path)
    assert any(member.endswith("icon.svg") for member in data_members)


def test_webapp_pack_replaces_existing_build_icon_without_duplicates(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    project_dir = tmp_path / "pack-icon-override"
    build_dir = project_dir / "dist" / "pack-icon-override" / "browser"
    build_dir.mkdir(parents=True)
    (build_dir / "index.html").write_text("hello", encoding="utf-8")
    (build_dir / "icon.svg").write_text("<svg>build</svg>", encoding="utf-8")

    icon_source_dir = project_dir / "assets"
    icon_source_dir.mkdir()
    (icon_source_dir / "icon.svg").write_text("<svg>source</svg>", encoding="utf-8")

    config_path = project_dir / "nipkg.config.json"
    config_path.write_text(
        dumps(
            {
                "package": "pack-icon-override",
                "version": "1.2.3",
                "displayName": "Pack Icon Override",
                "description": "A plugin package should keep only one icon entry in the payload.",
                "section": "Monitoring",
                "maintainer": "Plugin Team <plugins@example.com>",
                "license": "MIT",
                "xbPlugin": "webapp",
                "iconFile": "assets/icon.svg",
                "buildDir": "dist/pack-icon-override/browser",
                "buildCommand": "npm run build",
            }
        ),
        encoding="utf-8",
    )

    output_path = tmp_path / "pack-icon-override_1.2.3_all.nipkg"
    result = runner.invoke(
        cli,
        [
            "webapp",
            "pack",
            "--config",
            str(config_path),
            "--output",
            str(output_path),
        ],
    )

    assert result.exit_code == 0
    icon_payloads = _read_data_member_payloads(output_path, "./icon.svg")
    assert len(icon_payloads) == 1
    assert icon_payloads[0] == b"<svg>source</svg>"


def test_webapp_pack_generates_manifest_with_provenance(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    project_dir = tmp_path / "provenance-plugin"
    build_dir = project_dir / "dist" / "provenance-plugin" / "browser"
    build_dir.mkdir(parents=True)
    (build_dir / "index.html").write_text("hello", encoding="utf-8")
    (project_dir / "icon.svg").write_text("<svg></svg>", encoding="utf-8")

    config_path = project_dir / "nipkg.config.json"
    config_path.write_text(
        dumps(
            {
                "package": "provenance-plugin",
                "version": "1.2.3",
                "displayName": "Provenance Plugin",
                "description": "A plugin package with provenance for reviewed release artifacts.",
                "section": "Monitoring",
                "maintainer": "Plugin Team <plugins@example.com>",
                "license": "MIT",
                "xbPlugin": "webapp",
                "iconFile": "icon.svg",
                "buildDir": "dist/provenance-plugin/browser",
                "buildCommand": "npm run build",
                "sourceRepo": "ni-kismet/systemlink-plugin-manager",
                "releaseTag": "v1.2.3",
                "sourceCommit": "0123456789abcdef0123456789abcdef01234567",
                "screenshots": ["catalog.png"],
            }
        ),
        encoding="utf-8",
    )

    output_path = tmp_path / "provenance-plugin_1.2.3_all.nipkg"
    result = runner.invoke(
        cli,
        [
            "webapp",
            "pack",
            "--config",
            str(config_path),
            "--output",
            str(output_path),
        ],
    )

    assert result.exit_code == 0
    manifest = loads((project_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["sourceRepo"] == "ni-kismet/systemlink-plugin-manager"
    assert manifest["releaseTag"] == "v1.2.3"
    assert manifest["sourceCommit"] == "0123456789abcdef0123456789abcdef01234567"
    assert manifest["screenshots"] == ["catalog.png"]


def test_webapp_pack_rejects_missing_icon_file(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    project_dir = tmp_path / "missing-icon"
    build_dir = project_dir / "dist" / "missing-icon" / "browser"
    build_dir.mkdir(parents=True)
    (build_dir / "index.html").write_text("hello", encoding="utf-8")

    config_path = project_dir / "nipkg.config.json"
    config_path.write_text(
        dumps(
            {
                "package": "missing-icon",
                "version": "1.2.3",
                "displayName": "Missing Icon",
                "description": "A plugin config without an icon should now be rejected.",
                "section": "Monitoring",
                "maintainer": "Plugin Team <plugins@example.com>",
                "license": "MIT",
                "xbPlugin": "webapp",
                "buildDir": "dist/missing-icon/browser",
                "buildCommand": "npm run build",
            }
        ),
        encoding="utf-8",
    )

    result = runner.invoke(cli, ["webapp", "pack", "--config", str(config_path)])

    assert result.exit_code == ExitCodes.INVALID_INPUT
    assert "iconFile is required" in result.output


def test_webapp_pack_accepts_legacy_appstore_keys(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    project_dir = tmp_path / "legacy-plugin"
    build_dir = project_dir / "dist" / "legacy-plugin" / "browser"
    build_dir.mkdir(parents=True)
    (build_dir / "index.html").write_text("hello", encoding="utf-8")
    (project_dir / "legacy-icon.svg").write_text("<svg></svg>", encoding="utf-8")

    config_path = project_dir / "legacy.json"
    config_path.write_text(
        dumps(
            {
                "package": "legacy-plugin",
                "version": "1.2.3",
                "displayName": "Legacy Plugin",
                "description": "A legacy App Store config should normalize to Plugin Manager fields.",
                "appStoreCategory": "Monitoring",
                "appStoreAuthor": "Plugin Team <plugins@example.com>",
                "appStoreRepo": "https://example.com/legacy-plugin",
                "license": "MIT",
                "appStoreType": "webapp",
                "appStoreTags": "legacy,monitoring",
                "appStoreMinServerVersion": "2024 Q4",
                "iconFile": "legacy-icon.svg",
                "buildDir": "dist/legacy-plugin/browser",
                "buildCommand": "npm run build",
            }
        ),
        encoding="utf-8",
    )

    output_path = tmp_path / "legacy-plugin_1.2.3_all.nipkg"
    result = runner.invoke(
        cli,
        [
            "webapp",
            "pack",
            "--config",
            str(config_path),
            "--output",
            str(output_path),
        ],
    )

    assert result.exit_code == 0
    control_file = _read_control_file(output_path)
    assert "Section: Monitoring" in control_file
    assert "Maintainer: Plugin Team <plugins@example.com>" in control_file
    assert "Homepage: https://example.com/legacy-plugin" in control_file
    assert "XB-Plugin: webapp" in control_file
    assert "XB-SlPluginManagerTags: legacy,monitoring" in control_file
    assert "XB-SlPluginManagerMinServerVersion: 2024 Q4" in control_file
    assert "XB-SlPluginManagerIcon: legacy-icon.svg" in control_file


def test_webapp_list_shows_items(monkeypatch: MonkeyPatch) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    import requests

    class MockResp:
        def __init__(self, data: Dict[str, Any]):
            self._data = data

        def json(self) -> Dict[str, Any]:
            return self._data

        @property
        def status_code(self) -> int:
            return 200

        def raise_for_status(self) -> None:
            return None

    def mock_post(url: str, **kwargs: Any) -> MockResp:
        return MockResp(
            {"webapps": [{"id": "a1", "name": "AppOne", "workspace": "ws1", "type": "WebVI"}]}
        )

    monkeypatch.setattr(requests, "post", mock_post)
    # patch workspace map
    import slcli.utils

    monkeypatch.setattr(slcli.utils, "get_workspace_map", lambda: {})

    result = runner.invoke(cli, ["webapp", "list"])
    assert result.exit_code == 0
    assert "AppOne" in result.output


@pytest.mark.parametrize("paged", [False, True])
def test_webapp_query_uses_certificate_file(monkeypatch: MonkeyPatch, paged: bool) -> None:
    """Both query paths verify with the server's certificate file."""
    from slcli import webapp_click

    trusted_path = "managed.pem"

    monkeypatch.setattr(
        webapp_click, "_get_webapp_base_url", lambda: "https://example.com/niapp/v1"
    )
    monkeypatch.setattr(webapp_click, "get_headers", lambda *_args: {})

    def get_verify(url: str) -> str:
        assert url == "https://example.com/niapp/v1/webapps/query?includeTotalCount=true"
        return trusted_path

    class Response:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> Dict[str, Any]:
            return {"webapps": []}

    def send_request(method: str, url: str, **kwargs: Any) -> Response:
        assert (method, kwargs["verify"]) == ("POST", trusted_path)
        return Response()

    monkeypatch.setattr(webapp_click, "active_profile_ssl_verify", get_verify)
    monkeypatch.setattr(webapp_click, "send_request", send_request)
    if paged:
        assert webapp_click._fetch_webapps_page("")[0] == []
    else:
        assert webapp_click._query_webapps_http("") == []


@pytest.mark.parametrize(
    "args,expected_methods",
    [
        (["get", "--id", "app"], ["GET"]),
        (["delete", "--id", "app", "--yes"], ["DELETE"]),
        (["open", "--id", "app"], ["GET"]),
        (["publish", "app.nipkg", "--name", "app"], ["POST", "PUT"]),
        (["publish", "app.nipkg", "--id", "app"], ["PUT", "GET"]),
        (["publish", "folder", "--name", "app"], ["POST", "PUT"]),
    ],
)
def test_webapp_commands_use_certificate_file(
    monkeypatch: MonkeyPatch, tmp_path: Path, args: List[str], expected_methods: List[str]
) -> None:
    """Every webapp request verifies with the server's certificate file."""
    from slcli import webapp_click

    patch_keyring(monkeypatch)
    monkeypatch.chdir(tmp_path)
    Path("app.nipkg").write_bytes(b"package")
    Path("folder").mkdir()
    Path("folder", "index.html").write_text("page", encoding="utf-8")
    sent: List[Tuple[str, Any]] = []

    def send_request(method: str, url: str, **kwargs: Any) -> requests.Response:
        sent.append((method, kwargs["verify"]))
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"id": "app", "name": "app", "type": "WebVI", "workspace": "ws"}'
        return response

    monkeypatch.setattr(webapp_click, "send_request", send_request)
    monkeypatch.setattr(webapp_click, "active_profile_ssl_verify", lambda _url: "managed.pem")
    monkeypatch.setattr(webapp_click, "get_workspace_map", lambda: {"ws": "Default"})
    monkeypatch.setattr(webapp_click, "get_workspace_id_with_fallback", lambda _name: "ws")
    monkeypatch.setattr("webbrowser.open", lambda _url: True)

    result = CliRunner().invoke(cli, ["webapp", *args])

    assert result.exit_code == 0, result.output
    assert sent == [(method, "managed.pem") for method in expected_methods]


def test_webapp_list_with_filter(monkeypatch: MonkeyPatch) -> None:
    """Ensure user filter is combined with base filter."""
    runner = CliRunner()
    patch_keyring(monkeypatch)

    import requests

    class MockResp:
        def __init__(self, data: Dict[str, Any]):
            self._data = data

        def json(self) -> Dict[str, Any]:
            return self._data

        @property
        def status_code(self) -> int:
            return 200

        def raise_for_status(self) -> None:
            return None

    def mock_post(url: str, **kwargs: Any) -> MockResp:
        payload = kwargs.get("json", {})
        filt = payload.get("filter", "")
        assert '(type == "WebVI")' in filt
        # New implementation avoids ToLower(); ensure one of the variants is present
        assert 'name.Contains("appone")' in filt or 'name.Contains("Appone")' in filt
        return MockResp({"webapps": []})

    monkeypatch.setattr(requests, "post", mock_post)
    import slcli.utils

    monkeypatch.setattr(slcli.utils, "get_workspace_map", lambda: {})

    result = runner.invoke(
        cli,
        ["webapp", "list", "--filter", "AppOne", "--format", "json"],
    )
    assert result.exit_code == 0


def test_webapp_list_paging_default(monkeypatch: MonkeyPatch) -> None:
    """Default take should be 25 and the CLI should offer to show the next 25."""
    runner = CliRunner()
    patch_keyring(monkeypatch)

    import requests

    class MockResp:
        def __init__(self, data: Dict[str, Any]):
            self._data = data

        def json(self) -> Dict[str, Any]:
            return self._data

        @property
        def status_code(self) -> int:
            return 200

        def raise_for_status(self) -> None:
            return None

    def make_items(start: int, count: int) -> list:
        return [
            {"id": f"id{n}", "name": f"App{n}", "workspace": "ws1", "type": "WebVI"}
            for n in range(start, start + count)
        ]

    # Create two pages: 25 items, then 5 items
    pages = [make_items(1, 25), make_items(26, 5)]
    call = {"i": 0}

    def mock_post(url: str, **kwargs: Any) -> Any:
        i = call["i"]
        call["i"] += 1
        data: Dict[str, Any] = {"webapps": pages[i]}
        # Add continuation token on first page
        if i == 0:
            data["continuationToken"] = "tok1"
        return MockResp(data)

    monkeypatch.setattr(requests, "post", mock_post)
    # patch workspace map
    import slcli.utils

    monkeypatch.setattr(slcli.utils, "get_workspace_map", lambda: {})

    # Simulate user answering 'n' to the "Show next set of results?" prompt
    with patch("slcli.webapp_click.questionary.confirm") as mock_confirm:
        mock_confirm.return_value.ask.return_value = False
        result = runner.invoke(cli, ["webapp", "list"])
    assert result.exit_code == 0
    # Should contain first page item but not an item from the second page
    assert "App1" in result.output
    assert "App26" not in result.output


def test_webapp_list_paging_custom_take(monkeypatch: MonkeyPatch) -> None:
    """When the user specifies --take 10 the CLI should page by 10 and offer next 10."""
    runner = CliRunner()
    patch_keyring(monkeypatch)

    import requests

    class MockResp:
        def __init__(self, data: Dict[str, Any]):
            self._data = data

        def json(self) -> Dict[str, Any]:
            return self._data

        @property
        def status_code(self) -> int:
            return 200

        def raise_for_status(self) -> None:
            return None

    def make_items(start: int, count: int) -> list:
        return [
            {"id": f"id{n}", "name": f"App{n}", "workspace": "ws1", "type": "WebVI"}
            for n in range(start, start + count)
        ]

    # Pages of 10, 10, 5
    pages = [make_items(1, 10), make_items(11, 10), make_items(21, 5)]
    call = {"i": 0}

    def mock_post(url: str, **kwargs: Any) -> Any:
        i = call["i"]
        call["i"] += 1
        data: Dict[str, Any] = {"webapps": pages[i]}
        if i < 2:
            data["continuationToken"] = f"tok{i+1}"
        return MockResp(data)

    monkeypatch.setattr(requests, "post", mock_post)
    import slcli.utils

    monkeypatch.setattr(slcli.utils, "get_workspace_map", lambda: {})

    # Simulate user answering 'y' to fetch second page, then 'n' to stop before third
    with patch("slcli.webapp_click.questionary.confirm") as mock_confirm:
        mock_confirm.return_value.ask.side_effect = [True, False]
        result = runner.invoke(cli, ["webapp", "list", "--take", "10"])
    assert result.exit_code == 0
    # First and second page items should be present, third page should not
    assert "App1" in result.output
    assert "App20" in result.output
    assert "App21" not in result.output


def test_webapp_get_shows_metadata(monkeypatch: MonkeyPatch) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)

    import requests

    class MockResp:
        def __init__(self, data: Dict[str, Any]):
            self._data = data

        def json(self) -> Dict[str, Any]:
            return self._data

        @property
        def status_code(self) -> int:
            return 200

        def raise_for_status(self) -> None:
            return None

    def mock_get(url: str, **kwargs: Any) -> Any:
        return MockResp({"id": "abc", "name": "MyApp", "properties": {}, "type": "WebVI"})

    monkeypatch.setattr(requests, "get", mock_get)
    result = runner.invoke(cli, ["webapp", "get", "--id", "abc"])
    assert result.exit_code == 0
    assert "MyApp" in result.output


def test_webapp_publish_creates_and_uploads(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)
    import slcli.webapp_click

    # create a source folder to publish
    folder = tmp_path / "site"
    folder.mkdir()
    (folder / "index.html").write_text("hi")

    import requests

    class MockPostResp:
        def __init__(self, data: Dict[str, Any]):
            self._data = data

        def json(self) -> Dict[str, Any]:
            return self._data

        @property
        def status_code(self) -> int:
            return 201

        def raise_for_status(self) -> None:
            return None

    class MockPutResp:
        text = ""

        @property
        def status_code(self) -> int:
            return 204

        def raise_for_status(self) -> None:
            return None

    def mock_post(url: str, **kwargs: Any) -> Any:
        return MockPostResp({"id": "new-webapp-id"})

    def mock_put(url: str, **kwargs: Any) -> Any:
        return MockPutResp()

    monkeypatch.setattr(requests, "post", mock_post)
    monkeypatch.setattr(requests, "put", mock_put)
    monkeypatch.setattr(slcli.webapp_click, "get_workspace_id_with_fallback", lambda _: "ws1")
    monkeypatch.setattr(slcli.webapp_click, "get_workspace_map", lambda: {"ws1": "Default"})
    monkeypatch.setattr(slcli.webapp_click, "get_web_url", lambda: "https://web.example.test")

    result = runner.invoke(
        cli, ["webapp", "publish", str(folder), "--name", "NewApp", "--workspace", "Default"]
    )
    assert result.exit_code == 0
    assert "Published webapp content" in result.output or "Created webapp metadata" in result.output
    assert "Published URL" in result.output
    assert "https://web.example.test/webapps/app/Default/NewApp" in result.output


@pytest.mark.parametrize("source_kind", ["package", "folder"])
def test_webapp_publish_duplicate_name_shows_conflicting_webapp_details(
    tmp_path: Path, monkeypatch: MonkeyPatch, source_kind: str
) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)
    import requests
    import slcli.webapp_click

    if source_kind == "package":
        source = tmp_path / "app.nipkg"
        source.write_bytes(b"test")
    else:
        source = tmp_path / "site"
        source.mkdir()
        (source / "index.html").write_text("hi")

    class MockPostResp:
        status_code = 409

        def json(self) -> Dict[str, Any]:
            return {
                "error": {
                    "message": "The webapp name is already in use.",
                }
            }

        def raise_for_status(self) -> None:
            return None

    class MockQueryResp:
        def json(self) -> Dict[str, Any]:
            return {
                "webapps": [
                    {
                        "id": "conflicting-webapp-id",
                        "name": "Existing App",
                        "workspace": "ws1",
                        "type": "WebVI",
                        "properties": {},
                    }
                ]
            }

        def raise_for_status(self) -> None:
            return None

    def mock_post(url: str, **kwargs: Any) -> Any:
        if url.endswith("/webapps"):
            return MockPostResp()
        return MockQueryResp()

    monkeypatch.setattr(requests, "post", mock_post)
    monkeypatch.setattr(slcli.webapp_click, "get_workspace_id_with_fallback", lambda _: "ws1")
    monkeypatch.setattr(slcli.webapp_click, "get_workspace_map", lambda: {"ws1": "Default"})
    monkeypatch.setattr(slcli.webapp_click, "get_web_url", lambda: "https://web.example.test")

    result = runner.invoke(
        cli, ["webapp", "publish", str(source), "--name", "Existing App", "--workspace", "Default"]
    )

    assert result.exit_code == ExitCodes.INVALID_INPUT
    assert "The webapp name is already in use." in result.output
    assert "Conflicting Webapp ID: conflicting-webapp-id" in result.output
    assert (
        "Conflicting Webapp URL: https://web.example.test/webapps/app/Default/Existing%20App"
        in result.output
    )


def test_webapp_publish_existing_id_includes_published_url(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)
    import slcli.webapp_click

    package = tmp_path / "app.nipkg"
    package.write_bytes(b"test")

    import requests

    class MockGetResp:
        def json(self) -> Dict[str, Any]:
            return {
                "id": "existing-id",
                "name": "Existing App",
                "workspace": "ws1",
                "properties": {},
                "type": "WebVI",
            }

        def raise_for_status(self) -> None:
            return None

    class MockPutResp:
        text = ""

        @property
        def status_code(self) -> int:
            return 204

        def raise_for_status(self) -> None:
            return None

    monkeypatch.setattr(requests, "get", lambda *a, **k: MockGetResp())
    monkeypatch.setattr(requests, "put", lambda *a, **k: MockPutResp())
    monkeypatch.setattr(slcli.webapp_click, "get_workspace_map", lambda: {"ws1": "Default"})
    monkeypatch.setattr(slcli.webapp_click, "get_web_url", lambda: "https://web.example.test")

    result = runner.invoke(cli, ["webapp", "publish", str(package), "--id", "existing-id"])

    assert result.exit_code == 0
    assert "Published URL" in result.output
    assert "https://web.example.test/webapps/app/Default/Existing%20App" in result.output


def test_webapp_publish_existing_id_without_workspace_mapping_uses_content_url(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    runner = CliRunner()
    patch_keyring(monkeypatch)
    import slcli.webapp_click

    package = tmp_path / "app.nipkg"
    package.write_bytes(b"test")

    import requests

    class MockGetResp:
        def json(self) -> Dict[str, Any]:
            return {
                "id": "existing-id",
                "name": "Existing App",
                "workspace": "ws1",
                "properties": {},
                "type": "WebVI",
            }

        def raise_for_status(self) -> None:
            return None

    class MockPutResp:
        text = ""

        @property
        def status_code(self) -> int:
            return 204

        def raise_for_status(self) -> None:
            return None

    monkeypatch.setattr(requests, "get", lambda *a, **k: MockGetResp())
    monkeypatch.setattr(requests, "put", lambda *a, **k: MockPutResp())
    monkeypatch.setattr(slcli.webapp_click, "get_workspace_map", lambda: {})
    monkeypatch.setattr(
        slcli.webapp_click,
        "_get_webapp_base_url",
        lambda: "https://api.example.test/niapp/v1",
    )

    result = runner.invoke(cli, ["webapp", "publish", str(package), "--id", "existing-id"])

    assert result.exit_code == 0
    assert "Published URL" in result.output
    assert "https://api.example.test/niapp/v1/webapps/existing-id/content" in result.output
    assert "/webapps/app/Default/Existing%20App" not in result.output


def test_webapp_open_uses_workspace_url(monkeypatch: MonkeyPatch) -> None:
    """Ensure open builds friendly URL when workspace name is available."""
    runner = CliRunner()
    patch_keyring(monkeypatch)

    import requests

    import slcli.webapp_click

    class MockResp:
        def json(self) -> Dict[str, Any]:
            return {
                "id": "app1",
                "name": "AppOne",
                "workspace": "ws1",
                "properties": {},
                "type": "WebVI",
            }

        def raise_for_status(self) -> None:
            return None

    opened: list[str] = []

    import webbrowser

    monkeypatch.setattr(requests, "get", lambda *a, **k: MockResp())
    monkeypatch.setattr(slcli.webapp_click, "get_web_url", lambda: "https://web.example.test")
    monkeypatch.setattr(slcli.webapp_click, "get_workspace_map", lambda: {"ws1": "Workspace One"})
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url))

    result = runner.invoke(cli, ["webapp", "open", "--id", "app1"])

    assert result.exit_code == 0
    assert opened[0] == "https://web.example.test/webapps/app/Workspace%20One/AppOne"
    assert "Opening" in result.output


def test_webapp_open_uses_server_hash_url(monkeypatch: MonkeyPatch) -> None:
    """Ensure Server webapps use the WebVI host route instead of the cloud route."""
    runner = CliRunner()
    patch_keyring(monkeypatch)

    import requests
    import slcli.webapp_click
    from slcli.platform import PLATFORM_SLS

    class MockResp:
        def json(self) -> Dict[str, Any]:
            return {
                "id": "cfb6266e-edbd-4ded-8a3b-9f15bd44abd8",
                "name": "AppOne",
                "workspace": "ws1",
                "properties": {},
                "type": "WebVI",
            }

        def raise_for_status(self) -> None:
            return None

    opened: list[str] = []

    import webbrowser

    monkeypatch.setattr(requests, "get", lambda *a, **k: MockResp())
    monkeypatch.setattr(slcli.webapp_click, "get_platform", lambda: PLATFORM_SLS)
    monkeypatch.setattr(slcli.webapp_click, "get_web_url", lambda: "https://base.systemlink.io")
    monkeypatch.setattr(slcli.webapp_click, "get_workspace_map", lambda: {"ws1": "Default"})
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url))

    result = runner.invoke(
        cli,
        ["webapp", "open", "--id", "cfb6266e-edbd-4ded-8a3b-9f15bd44abd8"],
    )

    assert result.exit_code == 0
    assert opened[0] == (
        "https://base.systemlink.io/#/webvihost/view/webvi/" "cfb6266e-edbd-4ded-8a3b-9f15bd44abd8"
    )
    assert "Opening" in result.output
