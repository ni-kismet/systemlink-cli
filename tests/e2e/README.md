# End-to-End Testing Framework

This directory contains end-to-end (E2E) tests for the SystemLink CLI, including
tests against configured SystemLink test environments and locally managed runtime components.

## Overview

The E2E testing framework validates CLI commands against SystemLink services or
recorded SystemLink API interactions.

Native credential lifecycle tests use actual macOS Keychain, Windows Credential
Manager, or Linux Secret Service entries under unique IDs and isolated configs:

```bash
SLCLI_E2E_NATIVE_CREDENTIALS=1 poetry run pytest tests/e2e/test_credentials_e2e.py --no-cov -v
```

Run this command on each supported OS with its native store unlocked. The local
API-key and PKCE secure/read/logout cases need no server. The login/authenticated
command/logout case requires the E2E server and API key configured below and skips
when they are absent. Native access is opt-in; an unavailable or locked store
fails enabled tests rather than silently falling back to file storage.

The `native-credentials` CI matrix runs the synthetic API-key and PKCE lifecycle
cases on macOS, Windows, and Linux without live server credentials. Linux runs an
unlocked GNOME Keyring inside an isolated D-Bus session. The PKCE case uses a
bundle larger than Windows Credential Manager's single-item limit to exercise
split-token storage. Live login and authenticated-command validation still require
the server configuration below.

Follow the [credential-store manual E2E plan](../../docs/credential-store-manual-test-plan.md)
for installation upgrades and interactive behavior not covered by these tests.

## Test Structure

```
tests/e2e/
├── conftest.py                 # Shared fixtures and configuration
├── test_mcp_e2e.py            # Local MCP streamable HTTP smoke test
├── test_notebook_e2e.py        # Notebook command tests
├── test_spec_e2e.py            # Specification command tests
├── test_user_e2e.py           # User command tests
├── test_dff_e2e.py            # Custom Fields tests
├── test_workspace_e2e.py      # Workspace command tests
├── test_tag_e2e.py            # Tag command tests
├── run_e2e.py                 # E2E test runner
├── e2e_config.json.template   # Configuration template
└── README.md                  # This file
```

## Setup and Configuration

### 1. Environment Variables

Set these environment variables to configure E2E tests:

```bash
export SLCLI_E2E_BASE_URL="https://your-test-systemlink.domain.com"
export SLCLI_E2E_API_KEY="your-api-key"
export SLCLI_E2E_WORKSPACE="Default"  # Optional, defaults to "Default"
export SLCLI_E2E_TIMEOUT="60"         # Optional, defaults to 60 seconds
export SLCLI_E2E_CLEANUP="true"       # Optional, defaults to true
```

### 2. Configuration File (Alternative)

Copy and customize the configuration template:

```bash
cp tests/e2e/e2e_config.json.template tests/e2e/e2e_config.json
```

Edit `e2e_config.json` with your test environment details:

```json
{
  "base_url": "https://your-dev-systemlink.domain.com",
  "api_key": "your-api-key",
  "workspace": "Default",
  "timeout": 60,
  "cleanup": true
}
```

The E2E harness also supports a multi-platform config with separate `sle` and
`sls` sections:

```json
{
  "sle": {
    "base_url": "https://test-api.your-sle-server",
    "api_key": "your-sle-api-key",
    "workspace": "Default",
    "test_notebook_id": "<sle-notebook-id>"
  },
  "sls": {
    "base_url": "https://your-sls-server",
    "api_key": "your-sls-api-key",
    "workspace": "Default",
    "test_notebook_path": "_shared/reports/Throughput.ipynb"
  },
  "timeout": 60,
  "cleanup": true
}
```

Notes:

- `test_notebook_path` is used by the SLS notebook execution tests.
- Use `--e2e-platform sle|sls` or `SLCLI_E2E_PLATFORM=sle|sls` to choose which
  platform the generic `cli_runner` and `configured_workspace` fixtures target.
- In live mode, explicit platform selection requires an E2E URL and API key; it
  does not fall back to the active CLI profile. Set the SLS workspace to
  `SLCLI-Test` locally. SLS replay needs neither a URL nor an API key, while
  recording uses the named source profile.
- The configured SLS workspace must be accessible; tests do not fall back to
  another workspace.
- In `auto` mode, the generic fixtures still prefer SLE when both `sle` and
  `sls` are configured.

**⚠️ Important:** Add `e2e_config.json` to `.gitignore` to avoid committing credentials.

### 3. API Key Setup

The API key should have:

- Access to the configured workspace
- Permissions to create/read/update/delete notebooks
- Access to user management APIs
- Permission to create, read, update, and delete authorization policy templates
- Access to workspace management APIs
- Access to Custom Fields (if testing custom fields functionality)

## Running E2E Tests

### Run All E2E Tests

```bash
# Using the test runner
python tests/e2e/run_e2e.py

# Or directly with pytest
poetry run pytest tests/e2e/ -m e2e -v

# Force generic tests to target SystemLink Server
poetry run pytest tests/e2e/ -m "e2e and not sle" --e2e-platform sls -v

# Force generic tests to target SystemLink Enterprise
poetry run pytest tests/e2e/ -m "e2e and not sls" --e2e-platform sle -v
```

The `e2e` family includes server-backed and local runtime tests; `sls` and `sle`
are exclusivity markers. Tests without either exclusivity marker are included in
both backend jobs. Tests marked `e2e_no_server` do not require a SystemLink
server.

### Record and Replay SLS E2E Tests

The SLS CI job uses `SLCLI_E2E_SLS_MODE=replay` and needs no server or API
key. Tests marked `e2e_sls_replay` use individual tapes in
`tests/e2e/tapes/sls/`; tests marked `e2e_no_server` run without tapes.
Tests marked `skip_sls` are skipped on SLS with a reason, but still run on SLE
when selected. A missing tape for a test marked `e2e_sls_replay` fails the run.

SLS record/replay does not support flat E2E configuration or the
`SLCLI_E2E_BASE_URL`, `SLCLI_E2E_API_KEY`, and `SLCLI_E2E_WORKSPACE`
environment variables. Use a multi-platform config with an `sls` section to
set the workspace, or omit configuration to use `Default`.

To record marked tests against a local SLS profile, set
`SLCLI_E2E_SLS_MODE=record` and `SLCLI_E2E_SOURCE_PROFILE` to that profile,
then select the desired tests with `--e2e-platform sls`. Record sequentially,
inspect the resulting tapes for sensitive data, and replay them before committing.
Use the same workspace configuration for replay as for recording; the recorded
requests and responses are specific to that workspace.
Replace sensitive values consistently in recorded requests and responses, and
add an exchange `note` explaining each edit.
The default mode is `live`; SLE and migration E2E configuration is unchanged.

```bash
SLCLI_E2E_SLS_MODE=record SLCLI_E2E_SOURCE_PROFILE=sls-vm \
  poetry run pytest tests/e2e/test_workspace_e2e.py -m e2e_sls_replay --e2e-platform sls
SLCLI_E2E_SLS_MODE=replay \
  poetry run pytest tests/e2e/test_workspace_e2e.py -m e2e_sls_replay --e2e-platform sls
```

Tapes are loaded per test. The configured-workspace fixture is function-scoped
during SLS record/replay so its requests belong to the test's tape; its live
and SLE behavior is unchanged. Tests can use `e2e_unique_id` for a fresh
identifier during recording and the same identifier during replay.

### Run Migration Tests

Migration tests use their own markers and are selected separately from
the server-backed `e2e` tests. Prefect-backed non-server tests also run
here to keep unit tests fast.

```bash
poetry run pytest tests/e2e/ -m e2e_migration --timeout=300 --no-cov
```

Migration tests use named slcli profiles rather than `e2e_config.json`,
because a migration spans a source (SLS) and a destination (SLE).
Tests that need a source skip unless `SLCLI_E2E_SOURCE_PROFILE` is set.
Tests that need a destination also skip unless `SLCLI_E2E_DESTINATION_PROFILE`
is set. Fixtures get or create the fixed `e2e-slcli-migration-destination`
workspace and clear fixture-owned Test Monitor resources from it before,
between, and after migration tests. Workspaces cannot be deleted on shared
servers, so every name a test creates leaks permanently. Fixtures may only
create the fixed names in `tests/e2e/workspaces.py` (`E2EWorkspace`); never make
names unique per run.
Cleanup selects resources by a test-specific `slcli.e2e.owner` property and
workspace. SLS products have no workspace, so they are selected by their
test-specific owner alone. Migrated resources keep their source properties,
including the ownership marker. Unmarked resources are left untouched.
Source setup also checks all results in its managed workspaces and refuses
to continue if any lack the expected ownership marker, so workspace-based
discovery cannot migrate foreign results. Destination cleanup remains owner-scoped
without requiring an otherwise empty workspace.
Fixed workspaces are shared, so these tests are not parallel-safe.

Each pytest session starts its own Prefect server (~10s). To reuse one across
runs, start it in another terminal and point the tests at it:

```bash
PREFECT_HOME=build/ai/prefect-dev poetry run prefect server start --host 127.0.0.1 --port 4200

export SLCLI_E2E_SOURCE_PROFILE="sls-vm"
export SLCLI_TEST_PREFECT_API_URL="http://127.0.0.1:4200/api"
poetry run pytest tests/e2e/ -m e2e_migration --timeout=300 --no-cov
```

#### Record and Replay Migration Tests

Migration tests can run against HTTP tapes instead of real servers. A tape is a
readable YAML dump of the real requests and responses from one test module, under
`tests/e2e/tapes/<side>/<module>.yaml`. The source (SLS) and destination (SLE)
sides each have their own mode:

| Mode     | Behavior                                                  |
| -------- | --------------------------------------------------------- |
| `live`   | Talk to the real server for the side's profile.           |
| `record` | Talk to the real server and rewrite the side's tapes.     |
| `replay` | Serve the side's tapes from a local fake; no server.      |

Select modes with `SLCLI_E2E_SOURCE_MODE` (default `replay`) and
`SLCLI_E2E_DESTINATION_MODE` (default `live`). `live` and `record` need the
side's profile (`SLCLI_E2E_SOURCE_PROFILE`, `SLCLI_E2E_DESTINATION_PROFILE`);
`replay` needs none. The default — replayed source, live destination — is the
pre-submit configuration, so the retired SLS server is never needed.
The file migration tests replay a seeded source file, including its binary
payload and a Test Monitor result referencing it, while transferring to the
live destination.

**1. Log in to both servers** (once; keys can expire):

```bash
slcli login --profile sls-vm     # SystemLink Server (source)
slcli login --profile default    # SystemLink Enterprise dev (destination)
```

**2. Record tapes for both sides:**

```powershell
# PowerShell
$env:SLCLI_E2E_SOURCE_PROFILE = "sls-vm"; $env:SLCLI_E2E_SOURCE_MODE = "record"
$env:SLCLI_E2E_DESTINATION_PROFILE = "default"; $env:SLCLI_E2E_DESTINATION_MODE = "record"
poetry run pytest tests/e2e -m e2e_migration --timeout=300 --no-cov
```

```bash
# bash
SLCLI_E2E_SOURCE_PROFILE=sls-vm SLCLI_E2E_SOURCE_MODE=record \
SLCLI_E2E_DESTINATION_PROFILE=default SLCLI_E2E_DESTINATION_MODE=record \
poetry run pytest tests/e2e -m e2e_migration --timeout=300 --no-cov
```

A module's tapes are rewritten only if every test in it passed; a failed
recording keeps the previous tape. Record a single side by setting only that
side's mode to `record`.

**3. Inspect the tapes.** Each exchange is a request line, an optional body,
and the response. Server URLs are written as `{{base_url}}`; headers and
credentials are never recorded. Generated values the product would randomize
(migration IDs) are stored under `generated:` so replays are deterministic.
Tapes may be edited by hand — for example, to duplicate exchanges into a larger
case. Add a `note:` to an exchange explaining any hand edit.

```yaml
exchanges:
- request: POST /nitestmonitor/v2/query-products
  body: {filter: ..., take: 1000}
  response:
    status: 200
    contentType: application/json
    body: {products: [...], continuationToken: null}
```

Binary bodies, such as downloaded packages (`.nipkg`, `.ipk`, `.deb`) and the
file parts of multipart uploads, are not stored in the YAML. Any response the
server sends as a download (`Content-Disposition: attachment`) is treated the
same way, even if it is text, and keeps its exact bytes. Recording writes
them to a directory named after the tape (`tapes/<side>/<module>/`), and the
tape references them with `!file`, relative to the tape's directory. Multipart
requests are stored as a list of parts, so a new random boundary still matches.
File parts match on their content's SHA-256. `.gitattributes` marks these files
`-text`, so Git never converts their line endings; tape `.yaml` files are marked `text`.

```yaml
- request: GET /nirepo/v1/files/packages/foo_1.0_x64.nipkg
  response:
    status: 200
    contentType: application/octet-stream
    body: !file 'test_module/3f2a9c1b7d4e-foo_1.0_x64.nipkg'
- request: POST /nifeed/v1/feeds/<id>/packages?shouldOverwrite=false
  body:
    multipart:
    - name: package
      filename: foo_1.0_x64.nipkg
      contentType: application/octet-stream
      body: !file 'test_module/3f2a9c1b7d4e-foo_1.0_x64.nipkg'
  response: ...
```

`test_migration_feeds_e2e.py` creates its own feed in the fixture-owned source
workspace, uploads the packages in `tests/e2e/packages/`, and deletes the feed
afterward. Recording it needs a source key that can create and delete feeds and
upload packages.

**4. Replay both SystemLink endpoints** (experimental; clear the variables from step 2 first):

Destination replay is a local debugging option, not a pipeline-tested configuration,
and requires locally recorded destination tapes. The file tests record and reuse
migration-allocated destination file IDs as well as fixture-generated IDs.
Prefect still starts locally.

```bash
SLCLI_E2E_SOURCE_MODE=replay SLCLI_E2E_DESTINATION_MODE=replay \
poetry run pytest tests/e2e -m e2e_migration --timeout=300 --no-cov
```

**5. Run the pre-submit configuration** (replayed source, live destination):

```bash
SLCLI_E2E_DESTINATION_PROFILE=default \
poetry run pytest tests/e2e -m e2e_migration --timeout=300 --no-cov
```

**Debugging replays.** A request with no matching exchange gets HTTP 598, and
the test fails with a "Replay misses" report listing the unmatched requests.
Matching ignores query parameter order and masks migration timestamps. Re-record
after changing which requests the product makes. To poke at a tape directly,
serve it with `python -m tests.replay tests/e2e/tapes/source/<module>.yaml`.

This repository is public: commit source (SLS) tapes only.
`tests/e2e/tapes/destination/` is listed in `.gitignore`, so destination tapes
stay local; record them yourself before replaying the destination.

#### Run the Source on a Local SystemLink Server Container

Instead of replaying source tapes, migration tests can run against a fresh
SystemLink Server container started from the published base image
(`ghcr.io/ni-kismet/sls-server:26.5`, public). The tests seed all source data
themselves; CI runs this configuration in the `E2E (Migration - SLS container)`
job, next to the replay job.

The container needs Docker with KVM: Linux, or Windows with Docker Engine inside
a WSL2 distro that has nested virtualization (`/dev/kvm` must exist there). See
the [sls-test local guide](https://github.com/ni-kismet/sls-test/blob/main/docs/local.md).

**1. Start the server** with the compose file from a checkout of
[`ni-kismet/sls-test`](https://github.com/ni-kismet/sls-test) (the first pull is ~20 GB):

```bash
SLS_IMAGE=ghcr.io/ni-kismet/sls-server:26.5 SLS_HTTP_PORT=8080 \
docker compose -f src/testkit/compose.yaml up -d --wait
```

**2. Prepare the source.** This signs in as the container's web admin
(`admin`/`test`), creates an API key, saves it in the `migration-source` slcli
profile, and waits until the source workspaces accept writes. A freshly started
server can take several minutes:

```bash
poetry run python -m tests.e2e.sls_container --url http://127.0.0.1:8080
```

Add `--container <name>` (see `docker compose -f src/testkit/compose.yaml ps`) to
stop waiting as soon as the container records a Windows bugcheck; in CI it
defaults to `$SLS_CONTAINER` from `sls-start-server`.

**3. Run the tests** with a live source:

```bash
SLCLI_E2E_SOURCE_MODE=live SLCLI_E2E_SOURCE_PROFILE=migration-source \
SLCLI_E2E_DESTINATION_PROFILE=default \
poetry run pytest tests/e2e -m e2e_migration --timeout=300 --no-cov
```

Stop the server with `docker compose -f src/testkit/compose.yaml down -t 150`;
add `-v` to discard its data for a fresh server next time.

Workspace-mapping, Test Monitor migration, and manual workspace-creation tests
bypass user review with an empty selection, avoiding interactive prompts and
unrelated user grants.
The dedicated user-migration module covers source discovery with a sanitized
source tape (including multiple Super Users and the special `-` email account)
and destination creation/reuse with ownership-scoped cleanup.

#### Manually Test Destination Workspace Creation

The Workspace API does not provide a way to delete workspaces, so to test creation of missing workspaces (without acumulating disabled workspaces over time), we have to use a temporary destination Valinor deployment that can be thrown away. These tests require an explicit opt-in (via env var) and are not run on the CI.

```powershell
$env:SLCLI_E2E_SOURCE_PROFILE = "sls-vm"
$env:SLCLI_E2E_DESTINATION_PROFILE = "valinor"
$env:SLCLI_E2E_ENABLE_WORKSPACE_CREATION_TESTS = "DESTINATION_VALINOR_IS_TEMPORARY_AND_DISPOSABLE"
poetry run pytest tests/e2e/test_migration_workspace_creation_manual_e2e.py `
  -m e2e_migration_manual --timeout=300 --no-cov
```

Each run leaves one uniquely named workspace on the destination. Do not set the
acknowledgement when using a shared SLE or other non-disposable destination.

### Run The Local MCP Streamable HTTP Smoke Test

The MCP smoke test connects to a locally running streamable HTTP server and exercises the
full MCP tool surface that is expected to work in local environments.

Start the server in one terminal:

```bash
poetry run slcli mcp serve
```

Run the smoke test in another terminal:

```bash
poetry run pytest tests/e2e/test_mcp_e2e.py -m e2e -v
```

Optional overrides:

```bash
export SLCLI_MCP_E2E_URL="http://127.0.0.1:8765/mcp"
export SLCLI_MCP_E2E_TIMEOUT="5"
export SLCLI_MCP_E2E_USER_ID="<known-user-id>"
export SLCLI_MCP_E2E_TAG_PATH="<known-tag-path>"
export SLCLI_MCP_E2E_SYSTEM_ID="<known-system-id>"
export SLCLI_MCP_E2E_ASSET_ID="<known-asset-id>"
export SLCLI_MCP_E2E_RESULT_ID="<known-result-id>"
export SLCLI_MCP_E2E_ROUTINE_ID="<known-routine-id>"
export SLCLI_MCP_E2E_FILE_ID="<known-file-id>"
export SLCLI_MCP_E2E_NOTEBOOK_ID="<known-notebook-id-or-path>"
export SLCLI_MCP_E2E_FEED_ID="<known-feed-id>"
export SLCLI_MCP_E2E_WEBAPP_ID="<known-webapp-id>"
export SLCLI_MCP_E2E_POLICY_ID="<known-policy-id>"
export SLCLI_MCP_E2E_COMMENT_RESOURCE_TYPE="workitem:workitem"
export SLCLI_MCP_E2E_COMMENT_RESOURCE_ID="<known-resource-id>"
```

Notes:

- This is a smoke test for MCP server stability and invocation breadth, not a
  guarantee that every local environment can return successful results for
  every tool.
- Some detail calls may legitimately return MCP-level errors in sparse,
  partially provisioned, or permission-limited environments; the test still
  verifies that those tools can be invoked without destabilizing the HTTP
  server.
- The test skips only when the local MCP endpoint is unreachable. Other failures
  are treated as real regressions.

### Run Specific Test Categories

```bash
# Notebook tests only
poetry run pytest tests/e2e/test_notebook_e2e.py -m e2e -v

# User management tests only
poetry run pytest tests/e2e/test_user_e2e.py -m e2e -v

# Workspace tests only
poetry run pytest tests/e2e/test_workspace_e2e.py -m e2e -v

# Custom fields tests only
poetry run pytest tests/e2e/test_dff_e2e.py -m e2e -v

# Tag tests only
poetry run pytest tests/e2e/test_tag_e2e.py -m e2e -v

# Specification tests only
poetry run pytest tests/e2e/test_spec_e2e.py -m e2e -v
```

### Run SLS-Supported E2E Tests

The only tests that are explicitly marked and curated for SLS today are the
supported SLS subset.

```bash
# Run the supported SLS subset
poetry run pytest tests/e2e/ -m "e2e and not sle" --e2e-platform sls -v

# Run the SLS notebook execution suite directly
poetry run pytest tests/e2e/test_notebook_e2e.py -m "e2e and sls" --e2e-platform sls -v

# Run the SLS notebook execution suite in parallel
poetry run pytest tests/e2e/test_notebook_e2e.py -m "e2e and sls" --e2e-platform sls -n auto -v
```

If you want to run a specific generic suite against SLS, select SLS explicitly:

```bash
# Example: run file E2E tests against SLS
poetry run pytest tests/e2e/test_file_e2e.py -m e2e --e2e-platform sls -v

# Example: run workspace E2E tests against SLS
poetry run pytest tests/e2e/test_workspace_e2e.py -m e2e --e2e-platform sls -v

# Example: run the SLE-only subset against SLE
poetry run pytest tests/e2e/ -m "e2e and sle" --e2e-platform sle -v
```

Tests marked `sle` are skipped automatically when targeting SLS, and tests
marked `sls` are skipped automatically when targeting SLE.

### Run with Different Markers

```bash
# Fast tests only (excludes slow/long-running tests)
poetry run pytest tests/e2e/ -m "e2e and not slow" -v

# Slow tests only
poetry run pytest tests/e2e/ -m "e2e and slow" -v

# Notebook-specific tests
poetry run pytest tests/e2e/ -m "e2e and notebook" -v

# Tag-specific tests
poetry run pytest tests/e2e/ -m "e2e and tag" -v
```

### Parallel Execution

E2E tests can be run in parallel to significantly reduce execution time:

```bash
# Auto-detect CPU count and run in parallel
poetry run pytest tests/e2e/ -n auto

# Run with specific number of workers
poetry run pytest tests/e2e/ -n 4

# Combine with other options
poetry run pytest tests/e2e/ -m "e2e and not slow" -n auto -v
```

**Benefits:**

- Reduces test execution time by ~60-70%
- Each worker runs tests in isolation
- Safe for tests that create independent resources

**Requirements:**

- `pytest-xdist` must be installed (included in dev dependencies)
- Tests must be stateless and not depend on execution order
- Each test should clean up its own resources

**Verifying Parallel Safety:**

```bash
# Run tests multiple times in parallel to detect race conditions
poetry run pytest tests/e2e/ -n auto --count=3

# Run with different worker counts to verify isolation
poetry run pytest tests/e2e/ -n 2
poetry run pytest tests/e2e/ -n 4

# Run specific test files in parallel
poetry run pytest tests/e2e/test_notebook_e2e.py -n auto -v
```

If tests fail only in parallel mode, they likely have:

- Shared resource naming conflicts (missing UUID)
- Missing cleanup (resources leak between runs)
- Order dependencies (test A expects test B ran first)

## Test Categories

### ✅ Core Functionality Tests

- User list operations with filtering and pagination
- Workspace read operations
- Basic CLI command validation
- Error handling and edge cases

### 📓 Notebook Tests

- Create, list, download, delete notebooks
- Notebook content validation
- Workspace filtering
- Name vs ID-based operations

### 🔧 Custom Fields Tests

- Configuration CRUD operations
- Groups and fields listing
- Template initialization
- Export/import functionality

### 🏢 Workspace Tests

- Workspace list and read operations
- Permission validation
- Workspace filtering

## Test Markers

The framework uses pytest markers to categorize tests:

- `@pytest.mark.e2e` - All E2E tests
- `@pytest.mark.e2e_migration` - Migration end-to-end tests
- `@pytest.mark.slow` - Long-running tests
- `@pytest.mark.notebook` - Notebook-related tests
- `@pytest.mark.dff` - Custom Fields tests
- `@pytest.mark.workspace` - Workspace-related tests
- `@pytest.mark.user` - User management tests
- `@pytest.mark.sls` - SystemLink Server-specific tests
- `@pytest.mark.sle` - SystemLink Enterprise-specific tests

## Local Development Integration

### Local-First, CI-Optional

The E2E testing framework supports local development against real SystemLink
environments and selected CI runs. The SLS job uses replay; SLE and migration
jobs require a live SLE environment and credentials.

### Environment Setup

Configure these environment variables for local E2E testing:

- `SLCLI_E2E_BASE_URL` - Test environment URL
- `SLCLI_E2E_API_KEY` - Test user API key
- `SLCLI_E2E_WORKSPACE` - Target workspace (default: "Default")
- `SLCLI_E2E_TIMEOUT` - Request timeout in seconds (default: 60)
- `SLCLI_E2E_CLEANUP` - Clean up test resources (default: true)

## CI Configuration

The GitHub Actions pipeline runs these E2E jobs:

- `E2E (SLS)` runs `poetry run pytest tests/e2e/ -m "e2e and not sle" --e2e-platform sls -n auto --timeout=300`
- `E2E (SLE)` runs `poetry run pytest tests/e2e/ -m "e2e and not sls" --e2e-platform sle -n auto --timeout=300`
- `E2E (Migration - full OS matrix)` runs the subset of `e2e_migration` tests requiring supported-OS coverage on Ubuntu, macOS, and Windows.
- `E2E (Migration)` runs all other `e2e_migration` tests with a replayed source.
- `E2E (Migration - SLS container)` runs the same tests with a live source: a fresh SystemLink Server container started by `ni-kismet/sls-test/sls-start-server` on `ubuntu-26.04`. The Windows guest can crash or hang on nested KVM; `sls-start-server` starts a new container once when that happens while starting, but the tests do not retry. On failure the job reports the container health, any bugcheck, and the host CPU in the job summary; it always uploads the container logs, including those of failed start attempts.
- `Native credentials` runs `poetry run pytest tests/e2e/test_credentials_e2e.py -k test_native_secure_read_logout --timeout=120 --no-cov -q` on Ubuntu, macOS, and Windows.

The CI jobs use `SLCLI_E2E_SLS_BASE_URL` for SLS and
`https://test-api.lifecyclesolutions.ni.com` for SLE. Set the SLS URL to the
new server reachable by GitHub-hosted runners and update the SLS API key secret
for that server before running CI. The `E2E (Migration)` job needs no SLS
server: it replays the committed source tapes. The `E2E (Migration - SLS
container)` job needs no SLS secret: it creates an API key on its own container
with `python -m tests.e2e.sls_container`, and it uses SLE's final host,
`https://test-api.systemlink.ni.dev`, because a redirected POST cannot resend a
streamed file upload. Both run the destination live against
SLE with `SLCLI_E2E_SLE_API_KEY`, using the fixed migration fixture workspaces,
so they share a concurrency group and never overlap.

### Required GitHub Secrets

- `SLCLI_E2E_SLE_API_KEY` - API key for the SystemLink Enterprise (SLE) test user

### GitHub Repository Variables

- `SLCLI_E2E_SLE_WORKSPACE` - Workspace for the SLE test user (optional, defaults to `Default`)
- `SLCLI_E2E_SLE_TEST_NOTEBOOK_ID` - Notebook ID used by SLE routine/notebook tests (optional, enables more SLE coverage)
- `SLCLI_E2E_TIMEOUT` - Global E2E timeout in seconds (optional, defaults to `60`)
- `SLCLI_E2E_CLEANUP` - Whether the suite should clean up created resources (optional, defaults to `true`)

### API Key Scope Recommendations

Create a test-user API key for the live SLE environment:

- `SLCLI_E2E_SLE_API_KEY`: an SLE test user with access to the target workspace and the services covered by the SLE suite, including notebooks, routines, work items, comments, feeds, files, tags, users, workspaces, and test monitor resources

The live SLE and migration jobs are skipped when the SLE API key is not configured.

## Test Design Principles

### 1. Statefulness and Isolation

Tests follow one of two patterns:

#### Pattern A: Read-Only (Fully Stateless)

Tests that only read existing data are inherently stateless and safe for parallel execution:

```python
def test_user_list_basic(self, cli_runner, cli_helper):
    """Read-only test - fully stateless."""
    result = cli_runner(["user", "list", "--format", "json"])
    # No mutations, no cleanup needed
```

#### Pattern B: Self-Contained CRUD Cycles

Tests that create resources must clean up in the same test using unique identifiers:

```python
def test_notebook_create_and_delete_cycle(self, cli_runner, cli_helper):
    """Self-contained test - stateless across test runs."""
    # Use UUID for unique resource names to avoid conflicts
    notebook_name = f"e2e-test-{uuid.uuid4().hex[:8]}.ipynb"

    try:
        # Create resource
        result = cli_runner(["notebook", "create", "--name", notebook_name])
        notebook_id = extract_id(result)

        # Test operations...

        # Always clean up
        cli_runner(["notebook", "delete", "--id", notebook_id])
    finally:
        # Ensure cleanup even on failure
        cleanup_if_exists(notebook_id)
```

**Key Requirements for Parallel Safety:**

- ✅ Use `uuid.uuid4()` or timestamps for unique resource names
- ✅ Clean up resources in the same test (try/finally or fixtures)
- ✅ Don't assume specific resource counts (use relative assertions)
- ✅ Don't depend on test execution order
- ❌ Avoid shared state between tests
- ❌ Don't rely on resources created by other tests

### 2. Resilience

- Tests handle environment variations gracefully
- Partial failures don't break entire test suite
- Retry logic for transient network issues

### 3. Real-world Scenarios

- Tests simulate actual user workflows
- Both success and error paths validated
- Edge cases and boundary conditions tested

## Fixtures and Utilities

### Core Fixtures

- `e2e_config` - Test configuration
- `cli_runner` - Execute CLI commands
- `cli_helper` - Common test operations
- `temp_file` - Temporary file management

### Test Data Fixtures

- `sample_notebook_content` - Valid notebook JSON
- `sample_dff_config` - Custom Fields configuration template

### Helper Classes

- `CLITestHelper` - Assert success/failure, parse JSON, find resources

## Troubleshooting

### Common Issues

1. **Authentication Failures**
   - Verify credentials are correct
   - Check if test user account is active
   - Ensure user has required permissions

2. **Network/Connectivity Issues**
   - Verify dev environment URL is accessible
   - Check firewall/VPN requirements
   - Increase timeout values if needed

3. **Permission Errors**
   - Verify test user has workspace access
   - Check API permissions for user role
   - Ensure workspace exists and is accessible

4. **Test Data Conflicts**
   - Enable cleanup to remove test artifacts
   - Use unique names with UUID suffixes
   - Check for leftover data from previous runs

5. **Interactive Pagination Issues**
   - E2E tests automatically disable interactive pagination
   - CLI detects non-interactive environments (pytest, automated testing, piped output)
   - Set `SLCLI_NON_INTERACTIVE=true` to force non-interactive mode
   - Use `--format json` to avoid pagination entirely

6. **Custom Fields Configuration Creation Failures**
   - Custom Fields API requires workspace IDs, not workspace names
   - Use `slcli workspace list --format json` to get workspace IDs
   - Verify all required fields are present in configuration JSON
   - Check that `resourceType` values are valid (use `slcli customfield init --help`)

7. **Custom Fields Export/Import Structure Issues**
   - Export commands return data with `configurations` (plural) key
   - Import commands expect same structure with `configurations` array
   - Single configuration get commands also return `configurations` array
   - Always check for array structure, not single object structure

### Debug Mode

Run tests with additional debugging:

```bash
# Verbose output with full tracebacks
poetry run pytest tests/e2e/ -v --tb=long -s

# Stop on first failure
poetry run pytest tests/e2e/ -x

# Run specific test with debugging
poetry run pytest tests/e2e/test_notebook_e2e.py::TestNotebookE2E::test_notebook_create_and_delete_cycle -v -s
```

### Custom Fields Debugging

For Custom Fields tests, common issues and solutions:

```bash
# Test custom fields configuration creation manually
poetry run slcli customfield create --file /path/to/config.json

# Check workspace ID (custom fields require IDs, not names)
poetry run slcli workspace list --format json | jq '.[] | select(.name=="Default") | .id'

# Verify custom fields export structure
poetry run slcli customfield export --id <config-id> --output /tmp/export.json
cat /tmp/export.json | jq keys  # Should show "configurations", "groups", "fields"

# Test resource type validation
poetry run slcli customfield init --help  # Shows valid resource types
```

## Best Practices

### For Test Authors

1. **Use descriptive test names** that explain the scenario
2. **Include cleanup logic** in finally blocks or fixtures
3. **Test both success and failure cases**
4. **Use unique identifiers** to avoid conflicts
5. **Add appropriate markers** for test categorization
6. **Keep tests independent** - don't rely on other test state

### For Environment Setup

1. **Use dedicated test workspace** to isolate test data
2. **Create service account** for consistent test user
3. **Monitor test data accumulation** and implement cleanup
4. **Rotate test credentials** regularly
5. **Set up monitoring** for test environment health

## Future Enhancements

- **Performance benchmarking** - Track command execution times
- **Parallel test execution** - Speed up test runs
- **Test data seeding** - Pre-populate test environment
- **Cross-environment testing** - Test against multiple dev tiers
- **Integration with test management tools** - Better reporting and tracking
