# Contributing to SystemLink CLI

Thank you for your interest in contributing to SystemLink CLI! This document provides guidelines and information for contributors.

## Development Setup

1. **Install Poetry**

   Install the `poetry-version` that CI uses from the
   [pinned setup-poetry action](https://github.com/ni/python-actions/blob/edaf1454897cb4cd5f6fc0757cb62dee455e57fd/setup-poetry/action.yml#L4).
   Check `poetry --version` before updating `poetry.lock`. Renovate normally
   selects Poetry using the version recorded in the lockfile header. Poetry
   versions before 2.4 do not enforce the minimum release age in `poetry.toml`,
   so using an older version can cause Renovate to select releases that are
   too new.

   ```bash
   pipx install poetry==[version]
   ```

   See [NI Python docs](https://dev.azure.com/ni/DevCentral/_wiki/wikis/AppCentral.wiki/70875/Optional-tools-for-uncommon-cases?anchor=poetry) for more information.

2. **Install dependencies:**

   ```bash
   poetry install
   ```

3. **Running the CLI:**

   ```bash
   # Run the CLI directly
   poetry run slcli

   # Or as a Python module
   poetry run python -m slcli
   ```

## Code Quality Requirements

All code must meet the following standards before being merged:

### Linting and Formatting

- All code must be PEP8-compliant and pass linting (black, ni-python-styleguide)
- All new and modified code must include appropriate docstrings and type hints where possible
- All public functions and classes must have docstrings

```bash
# Run linting
poetry run ni-python-styleguide lint

# Auto-format code
poetry run black .
```

### Testing

- All new features and bugfixes must include or update unit tests
- All tests must pass before merging

```bash
# Run the standard development suite
poetry run pytest

# Run tests with coverage
poetry run pytest --cov

# Run E2E tests in parallel (requires configuration - see tests/e2e/README.md)
poetry run pytest tests/e2e/ -n auto
```

For longer coverage-guided runs of the Hypothesis tests, start HypoFuzz locally:

```bash
HYPOTHESIS_STORAGE_DIRECTORY="$PWD/build/ai/hypofuzz-trial/full-storage" \
  poetry run -- hypothesis fuzz -n 2 --host 127.0.0.1 --port 9999 -- \
  -o addopts=--strict-markers tests/unit
```

Open `http://127.0.0.1:9999/` for the dashboard. Stop the run with Ctrl-C.
The pytest options disable the default coverage collection for parallel workers.
HypoFuzz currently cannot reliably run tests that request pytest's `tmp_path` fixture.

Stop fuzzing before updating the branch or changing code, then restart with the same
storage directory to reuse the local corpus. Check the dashboard for failures; stopping
does not print a final findings report. Replay saved examples through pytest with:

```bash
HYPOTHESIS_STORAGE_DIRECTORY="$PWD/build/ai/hypofuzz-trial/full-storage" \
  poetry run pytest tests/unit -q
```

The corpus is git-ignored and stays on this machine. When a failure is reproducible,
add its minimized example as a regression test before fixing the behavior.

### Changelog Fragments

- Every pull request must include at least one Towncrier change fragment in `newsfragments/`
- CI enforces this with `poetry run towncrier check`
- Use the fragment type to communicate the release bump intent:
   - `major` for breaking changes
   - `minor` for new features
   - `patch` for fixes and behavior changes
   - `doc` for documentation-only changes (still releases as a patch)
   - `misc` for other shipped changes (also releases as a patch)

```bash
# Preferred: create a fragment named after the branch/topic
poetry run towncrier create systems-search-fallback.patch.md --content "Prefer the new systems search endpoint with fallback."

# Also accepted: use the PR or issue number as the prefix
poetry run towncrier create 123.patch.md --content "Prefer the new systems search endpoint with fallback."
```

#### Dependency bot pull requests

Renovate and Dependabot pull requests get a `patch` fragment automatically from
`.github/workflows/bot-towncrier-fragment.yml`, so every merged dependency update
produces a release. The workflow depends on two settings:

- It pushes with `GITHUB_TOKEN`, which does not trigger workflows, so CI does
  not run on the fragment commit. Until the workflow uses a token that triggers
  CI, a maintainer must get checks running on these PRs (for example, by
  closing and reopening the PR) before they can merge.
- It commits as `github-actions[bot]`, which `gitIgnoredAuthors` in
  `renovate.json` lists by email, so Renovate keeps rebasing the branch.
  Renovate drops the fragment commit on each rebase, and the workflow adds it again.

Do not push other commits to Renovate branches. Renovate stops managing a branch
that has commits from other authors.

### CLI Standards

- All CLI commands must provide clear help text and validation
- Use Click for all CLI interfaces (not Typer)
- All API interactions must handle errors gracefully and provide user-friendly messages
- All code must be cross-platform (Windows, macOS, Linux) unless otherwise specified

## CLI Best Practices

Based on [CLI Guidelines](https://clig.dev), SystemLink CLI follows these patterns:

### Output & Formatting

- All list commands must support `--format` with `table` (default) and `json` formats; add `-f` unless a legacy resource-ID option already uses it
- Use `--output` for file path outputs (export, save operations)
- Use consistent visual indicators: `✓` for success messages, `✗` for error messages
- Send all error messages to stderr using `click.echo(..., err=True)`
- For JSON output, display all data at once (no pagination); for table output, retain pagination
- Stop non-interactive table output after one display page; send remaining-results notices to stderr
- Handle empty results gracefully: `[]` for JSON, descriptive message for table format

### Error Handling & Exit Codes

- Use standardized exit codes from the `ExitCodes` class:
  - `SUCCESS = 0`: Successful operation
  - `GENERAL_ERROR = 1`: Generic error
  - `INVALID_INPUT = 2`: Invalid user input or parameters
  - `NOT_FOUND = 3`: Resource not found
  - `PERMISSION_DENIED = 4`: Permission/authorization error
  - `NETWORK_ERROR = 5`: Network connectivity error
- Use `handle_api_error(exc)` function for consistent API error handling
- `handle_api_error(exc)` maps HTTP 401/403 to `PERMISSION_DENIED`, 404 to `NOT_FOUND`, and 400/429/500 to `GENERAL_ERROR` before message-based fallback. Timeouts and connection failures use `NETWORK_ERROR`.
- Use `format_success(message, data)` function for consistent success messages
- Always exit with appropriate codes using `sys.exit(ExitCodes.*)` rather than raising ClickException

### Command Structure

- All commands must validate required parameters and provide helpful error messages
- Use consistent parameter names across similar commands (e.g., `--workspace`, `--output`)
- Provide sensible defaults and show them in help text with `show_default=True`
- Support both ID and name-based lookups where applicable (e.g., `--id` or `--name`)
- Use positive `--take/-t` counts for paginated lists; document per-command retrieval limits
- Use `--yes/-y` for destructive confirmation and retain existing aliases for compatibility
- Never prompt for destructive consent without a terminal; require explicit confirmation instead

## Security

- Use environment variables or the credential-store interface for sensitive data; never add plaintext credentials to source files
- Never commit or suggest committing files listed in `.gitignore`

## Required Actions After Any Change

1. **Run linting and auto-formatting:**

   ```bash
   poetry run ni-python-styleguide lint
   poetry run black .
   ```

2. **Run all tests:**

   ```bash
   poetry run pytest
   ```

3. **If adding or modifying CLI commands:**

   - Update the `README.md` usage examples if needed
   - Ensure it follows the CLI best practices outlined above
   - Ensure it supports JSON output via `--format/-f` option for list commands

4. **If changing the hosted webapp scaffold or bundled template:**

   ```bash
   poetry run python scripts/smoke_test_webapp.py
   ```

5. **If adding dependencies:**

   ```bash
   poetry add <package>
   poetry lock
   ```

6. **If changing packaging or build scripts:**

   ```bash
   poetry run build-pyinstaller
   ```

   Verify it works and produces a binary in `dist/`.

## Build Process

### Building Standalone Binaries

#### macOS/Linux (Homebrew/PyInstaller)

```bash
poetry run python scripts/build_homebrew.py
```

This will:

- Build the PyInstaller binary in `dist/slcli/`
- Create a tarball `dist/slcli.tar.gz`
- Generate a Homebrew formula `dist/homebrew-slcli.rb` with the correct SHA256

You can then install locally with:

```bash
brew install ./dist/homebrew-slcli.rb
```

#### Windows (Scoop/PyInstaller)

```bash
poetry run python scripts/build_pyinstaller.py
poetry run python scripts/build_scoop.py
```

This will:

- Build `dist/slcli.exe`
- Generate a Scoop manifest `dist/scoop-slcli.json` with the correct SHA256

### CI/CD Automation

- All builds, tests, and packaging are automated via GitHub Actions for both Homebrew and Scoop
- Artifacts (`slcli.tar.gz`, `homebrew-slcli.rb`, `slcli.exe`, `scoop-slcli.json`) are uploaded for each build

### Python Versions in CI

- Build, lint, E2E, and release jobs use `ni/python-actions/setup-python` without a `python-version`, so the interpreter bundled into the PyInstaller binaries follows NI's shared default. Do not hard-code a version in these jobs.
- The `unit-tests` matrix in `ci.yml` covers every Python version in the `pyproject.toml` range, because PyPI users can run any of them. Update the matrix and `pyproject.toml` together; Renovate is configured not to change either.

## Release Process

### Creating a Release

1. **Merge pull requests with Towncrier fragments** into `main`.

2. **The automated Towncrier release workflow** will:
   - Determine the next version from the fragment types in `newsfragments/`
   - Update `pyproject.toml` and `slcli/_version.py`
   - Build and prepend the new section in `CHANGELOG.md`
   - Commit the release metadata back to `main`
   - Create and push the `vX.Y.Z` git tag

3. **The tag-triggered release workflow** will:
   - Run all tests and linting
   - Build PyInstaller binaries for all platforms
   - Generate Homebrew formula and Scoop manifest
   - Create GitHub release with all artifacts
   - Automatically update the Homebrew tap (`ni-kismet/homebrew-ni`)

### Release Artifacts

Each release automatically generates:

- `slcli.tar.gz` - Source tarball for Homebrew
- `homebrew-slcli.rb` - Homebrew formula
- `slcli.exe` - Windows executable
- `scoop-slcli.json` - Scoop manifest for Windows

### Homebrew Publishing

The release workflow automatically:

- Updates the formula in `ni-kismet/homebrew-ni` tap
- Calculates SHA256 checksums
- Updates version and download URLs
- Commits changes to the tap repository

Users can then install the latest version with:

```bash
brew update
brew upgrade slcli
```

## Pull Request Requirements

- All code must pass CI (lint, test, build) before merging
- All pull requests must include at least one Towncrier fragment in `newsfragments/`
- All new features must be documented in `README.md`
- All code must be reviewed by at least one other developer
- All new CLI commands must include JSON output support via `--format/-f` option
- All error handling must use standardized exit codes and consistent formatting

## Security scanning

See the [security scanning reference](https://dev.azure.com/ni/DevCentral/_wiki/wikis/Stratus/160265/Security-scanning-reference) for information on security scanning tools, workflows, and best practices.

## Getting Help

For questions about SystemLink CLI development:

1. Check this contributing guide
2. Review existing code patterns in the codebase
3. See [the NI Python development wiki](https://dev.azure.com/ni/DevCentral/_wiki/wikis/AppCentral.wiki/?pagePath=/Tools/Python/Tutorials/Making-a-change-to-an-existing-project) for additional guidelines

## Code Style

- Follow PEP 8 style guidelines
- Use meaningful variable and function names
- Add docstrings to all public functions and classes
- Include type hints where possible
- Keep functions focused and single-purpose
- Use consistent error handling patterns
