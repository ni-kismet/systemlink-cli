# CHANGELOG

<!-- towncrier release notes start -->

## v3.22.9 (2026-12-30)

### Bug Fixes

- Update dependency vite-plus to v1.12.0 [SECURITY] and @voidzero-dev/vite-plus-core to the matching v8.4.5000. (deps-renovate-npm-vite-plus-vulnerability)


## v3.22.8 (2026-12-29)

### Bug Fixes

- Update dependency node to v26. (deps-renovate-major-github-actions)


## v3.22.7 (2026-12-29)

### Bug Fixes

- Update Python packages. (deps-renovate-python)


## v3.22.6 (2026-12-29)

### Bug Fixes

- Update Python runtime dependencies. (deps-renovate-python-runtime-dependencies)


## v3.22.5 (2026-12-29)

### Bug Fixes

- Update GitHub Actions. (deps-renovate-github-actions)


## v3.22.4 (2026-12-29)

### Other Changes

- Remove an internal codename from migration docs, comments, and manual E2E test constants. (scrub-internal-codename)


## v3.22.3 (2026-12-29)

### Other Changes

- Add test style guidance to AGENTS.md. (agents-test-style)


## v3.22.2 (2026-12-17)

### Bug Fixes

- Lock file maintenance. (deps-renovate-lock-file-maintenance)


## v3.22.1 (2026-12-17)

### Documentation

- Document that contributions must not include internal information because the repository is public. (public-repo-internal-info)


## v3.22.0 (2026-12-17)

### Features

- Plan assets around existing destination assets: accept unannotated matches as existing, leave out assets that earlier migrations completed, and exclude conflicting assets with a reason. (asset-global-reconciliation)


## v3.21.0 (2026-12-17)

### Features

- Reconcile planned feeds and packages against destination state before migration. (feeds-reconcile)


## v3.20.0 (2026-12-16)

### Features

- Discover files, Test Monitor results, assets, and feeds concurrently during migration discovery. (migration-discovery-parallelization)


## v3.19.2 (2026-12-16)

### Bug Fixes

- Update Python packages. (deps-renovate-python)


## v3.19.1 (2026-12-15)

### Other Changes

- Reconcile planned assets with the destination during migration apply and report the results. (asset-reconciliation-apply)


## v3.19.0 (2026-12-15)

### Features

- Migration planning leaves out files, products, and completed results that earlier migrations from the same source already created on the destination. (global-reconciliation)


## v3.18.2 (2026-12-15)

### Bug Fixes

- Update Python runtime dependencies. (deps-renovate-python-runtime-dependencies)


## v3.18.1 (2026-12-14)

### Other Changes

- Decide how planned assets reconcile with existing destination assets. (asset-reconciliation)


## v3.18.0 (2026-12-14)

### Features

- Show migration stage messages on standard output while planning and applying migrations. (migration-terminal-lifecycle)

### Other Changes

- Avoid stale system search results when selecting systems for E2E tests. (stale-systems-index)


## v3.17.0 (2026-12-14)

### Features

- Add a notebook metadata reference and a `notebook_helper.py` script to the slcli skill for scaffolding and validating SystemLink papermill parameters cells, and fix the documented scalar and data frame result formats. (papermill-support)


## v3.16.2 (2026-12-14)

### Bug Fixes

- Update generated Angular 21 and React webapp template dependencies. (webapp-template-dependencies)


## v3.16.1 (2026-12-14)

### Bug Fixes

- Update GitHub Actions. (deps-renovate-github-actions)


## v3.16.0 (2026-12-11)

### Features

- Reconcile Test Monitor and file batches after cancellation or a process crash so resumed migrations reuse completed writes and safely retry incomplete ones. Scope Test Monitor reconciliation to the current migration and bound result queries by copied execution dates rather than client clocks. Report and cache partial file outcomes without stopping other transfers; ordinary resume does not retry recorded item errors. Saved migration plans must be recreated for the updated discovery schema. (batch-reconciliation)


## v3.15.2 (2026-12-11)

### Bug Fixes

- Exclude assets that Asset Service cannot identify from migration plans, with the missing identification as the reason. (asset-identification)


## v3.15.1 (2026-12-11)

### Documentation

- Refresh the documentation website design and improve navigation, install guidance, and command discovery. (docs-website-redesign)


## v3.15.0 (2026-12-10)

### Features

- Check source permissions between workspace discovery and resource discovery and plan-specific permissions before migration writes. When a check fails or finds missing permissions, interactive users can choose to continue; non-interactive runs stop. (#4088606)


## v3.14.0 (2026-12-10)

### Features

- Pressing Ctrl+C during `slcli migrate` cancels queued tasks and waits for active batches. Press Ctrl+C again to stop immediately; in-flight destination writes may still have completed. Interrupted planning prints `plan --migration-id` so continuing it does not apply the migration. Interrupted runs exit with code 130 and print the log and continuation command. (migration-interrupt)


## v3.13.2 (2026-12-10)

### Other Changes

- Simplify generated webapp bulk-edit browser tests to cover the core edit-and-save workflow. (webapp-bulk-edit-smoke)


## v3.13.1 (2026-12-10)

### Bug Fixes

- Harden the local custom fields editor: keep the session secret in memory instead of writing it to a temporary file, and verify Monaco CDN assets with subresource integrity. (dff-editor-security)


## v3.13.0 (2026-12-10)

### Features

- Provide one batteries-included example app per framework, removing the template-type option. Add React support with Vite or Vite+ and update Angular to match, with table/detail examples, charts, comments, Master Detail, and shared bulk edit, plus Playwright browser tests. Remove the Assets page. Update SBOM tooling to remove vulnerable dependencies and clarify install-script warnings. (react-webapp-toolchains)


## v3.12.3 (2026-12-09)

### Bug Fixes

- Update dependency cyclonedx-bom to v9. (deps-renovate-major-python)


## v3.12.2 (2026-12-09)

### Bug Fixes

- Update Python runtime dependencies. (deps-renovate-python-runtime-dependencies)


## v3.12.1 (2026-12-09)

### Other Changes

- Require TLS 1.2 or newer for TLS diagnostics and certificate inspection, and tighten the SBOM source-link check. (codeql-hardening)


## v3.12.0 (2026-12-09)

### Features

- Add SystemLink Server feed and package discovery and destination-constraint planning to migrations. (feed-migration-discovery)


## v3.11.0 (2026-12-08)

### Features

- Plan source assets against destination workspaces, systems, and files when creating a migration plan, and show excluded assets, assets without a destination system, and unmapped file links with their causes in the plan. (asset-planning)


## v3.10.3 (2026-12-08)

### Bug Fixes

- Update Python packages to v2.16.2. (deps-renovate-python)


## v3.10.2 (2026-12-08)

### Other Changes

- Refresh the Poetry lockfile with the NI-standard Poetry version for Renovate. (renovate-poetry-version)


## v3.10.1 (2026-12-07)

### Other Changes

- Add CodeQL static analysis for Python, JavaScript, and GitHub Actions workflows. (add-codeql)


## v3.10.0 (2026-12-04)

### Features

- Discover source assets during migration discovery and plan them against destination workspaces, systems, and files during migration. (asset-migration-flow)

### Other Changes

- Restrict GitHub Actions workflow token permissions to least privilege. (least-privilege-workflow-permissions)


## v3.9.4 (2026-12-04)

### Other Changes

- Exercise file migration and result file references with a replayed SLS source.
  Run Prefect-backed file transfer task tests with migration E2E tests. (file-migration-replay)


## v3.9.3 (2026-12-03)

### Other Changes

- Document explicit reasons for remaining SLS E2E skips. (sls-explicit-skips)


## v3.9.2 (2026-12-03)

### Documentation

- Add a SECURITY.md describing how to privately report security vulnerabilities. (add-security-policy)


## v3.9.1 (2026-12-03)

### Other Changes

- Replay SLS inventory, error handling, and resource lifecycle E2E tests offline. (sls-inventory-replay)


## v3.9.0 (2026-12-03)

### Features

- Add interactive migration of active users and their workspace access to `slcli migrate`. User records without an account type are treated as users, special users with a `-` email are excluded, and users matching multiple destination accounts are skipped with a warning. Duplicate selected source emails fail the review before it is cached so the selection can be corrected on resume; destination service accounts and users without usable emails are ignored for matching. Existing policy-derived destination workspace access is preserved. (valinor-user-migration)

### Other Changes

- Migration E2E fixtures leave already-disabled workspaces untouched, so tests no longer need permission to disable them. (e2e-conditional-disable-workspace)


## v3.8.1 (2026-12-03)

### Bug Fixes

- Hide the development-only `--prefect-api-url` option of the `slcli migrate` subcommands. By default, migration trusts only a Prefect server that it started and whose listening port belongs to that process; the hidden development option bypasses this check. (migration-prefect-server-trust)


## v3.8.0 (2026-12-03)

### Features

- Migration runs record each server's normalized URL and TLS certificate fingerprint. Continuing or applying a saved migration refuses a run whose profiles now point to a different URL before resolving any credentials. Certificate changes are recorded in the run log. (migration-trust-evidence)


## v3.7.0 (2026-12-03)

### Features

- Split `slcli migrate` into `run`, `plan`, and `apply` subcommands. `plan` saves discovery without changing the destination, and `apply --migration-id` applies a completed plan without rediscovering the source. Continue interrupted work with `run --migration-id` to finish planning and applying, or `plan --migration-id` to finish planning only. Existing migrations reuse their saved inputs and reject input overrides. A run saved by an incompatible slcli version fails with recovery guidance. (migration-plan-apply)


## v3.6.6 (2026-12-03)

### Bug Fixes

- Fix Intel macOS release builds restoring an incompatible Apple Silicon Poetry cache. (macos-intel-poetry-cache)


## v3.6.5 (2026-12-03)

### Bug Fixes

- Report inaccessible credential-store reads, verify credentials before removing plaintext, and retain failed credential deletions for retry. (inaccessible-credential-cleanup)
- Clean up partially written OS credentials when securing profiles fails. (secure-partial-write-cleanup)
- Fix Windows standalone and Scoop executable startup failures by bundling Python 3.15's stable ABI compatibility DLL. Validate packaged startup before publishing releases. (windows-python-abi-dll)


## v3.6.4 (2026-12-01)

### Other Changes

- Run server-independent and recorded SLS E2E tests without the decommissioned server. (sls-local-e2e)


## v3.6.3 (2026-12-01)

### Bug Fixes

- Update Python packages. (deps-renovate-python)
- Increase the local Prefect server startup timeout for `slcli migrate` from 30 to 120 seconds to avoid spurious startup failures on slow machines. (increase-startup-timeout-seconds)


## v3.6.2 (2026-12-01)

### Other Changes

- Build and release with NI's default Python version from `ni/python-actions/setup-python` instead of the newest Python, and run unit tests across every supported Python version. (use-ni-setup-python)


## v3.6.1 (2026-12-01)

### Bug Fixes

- Update dependency cyclonedx-bom to v8. (deps-renovate-major-python)


## v3.6.0 (2026-12-01)

### Features

- Add workspace resolution and destination system dependency discovery for migration assets. (asset-migration-workspace-resolution)


## v3.5.1 (2026-12-01)

### Bug Fixes

- Update Python runtime dependencies. (deps-renovate-python-runtime-dependencies)

### Other Changes

- Fix Renovate `gitIgnoredAuthors` so Renovate keeps rebasing dependency PRs after the fragment bot commits, and remove the unused fallback fragment step and its helper script. (renovate-towncrier-bot)


## v3.5.0 (2026-12-01)

### Features

- Add foundational Asset Service discovery support for migrations. (asset-migration-discovery)


## v3.4.3 (2026-11-30)

### Bug Fixes

- Update softprops/action-gh-release action to v3.0.4. (deps-renovate-github-actions)


## v3.4.2 (2026-11-30)

### Other Changes

- Migration E2E tapes can record and replay binary downloads and multipart uploads, such as feed packages, storing the bytes in files beside the tape. (e2e-replay-files)


## v3.4.1 (2026-11-24)

### Other Changes

- Migration E2E tests can record and replay HTTP tapes per side; pre-submit replays the source server. (e2e-replay)


## v3.4.0 (2026-11-23)

### Features

- Transfer discovered SLS files and their properties to the mapped destination workspaces in parallel with Test Monitor migration, in batches of up to 256 MiB per workspace, using the pre-allocated destination file IDs. Each batch skips files whose planned IDs already exist on the destination, so resumed runs do not re-upload them. A failed upload is retried once, and a file that still fails is reported without stopping the others.
  Create migrated test results with intended file IDs and annotate unresolved source IDs. Because the destination always keeps the intended file IDs, no post-transfer reference repair is needed.
  Mark results COMPLETE once Test Monitor migration succeeds, so a later file transfer failure does not leave them INCOMPLETE. Ambiguous file annotations fail only the affected file rather than stopping unrelated transfers.
  Save complete discovery before uploading any files so resumed runs reuse the same pre-allocated file IDs. (transfer-files)

### Bug Fixes

- Do not migrate results when file discovery is incomplete. Failed file discovery is retried on resume before a file ID map can be used to create results. (retry-incomplete-file-discovery)


## v3.3.9 (2026-11-20)

### Bug Fixes

- Skip symlink validation tests on Windows when the required privilege is unavailable. (mcp-skills-symlink-tests)

### Other Changes

- Ignore dot-prefixed directories by default, while keeping `.github/` available to the repository. (gitignore-update)


## v3.3.8 (2026-11-19)

### Bug Fixes

- Update Python runtime dependencies. (deps-renovate-python-runtime-dependencies)


## v3.3.7 (2026-11-19)

### Bug Fixes

- Update dependency watchdog to v7. (deps-renovate-major-python-runtime-dependencies)


## v3.3.6 (2026-11-19)

### Bug Fixes

- Update GitHub Actions. (deps-renovate-github-actions)


## v3.3.5 (2026-11-19)

### Bug Fixes

- Update dependency urllib3 to v2.8.0 [SECURITY]. (deps-renovate-pypi-urllib3-vulnerability)


## v3.3.4 (2026-11-18)

### Bug Fixes

- Update Python packages. (deps-renovate-python)


## v3.3.3 (2026-11-18)

### Bug Fixes

- Update dependency msgpack to v1.2.4 [SECURITY]. (deps-renovate-pypi-msgpack-vulnerability)


## v3.3.2 (2026-11-18)

### Bug Fixes

- Update dependency node to v26. (deps-major-github-actions)


## v3.3.1 (2026-11-18)

### Documentation

- Update contributor setup instructions to use the Poetry version configured by CI. (contributor-poetry-version)


## v3.3.0 (2026-11-17)

### Features

- Add SLS file discovery to the migration discovery flow, reporting files and failed workspaces alongside Test Monitor results. (discover-files)


## v3.2.1 (2026-11-14)

### Bug Fixes

- Increase the default workspace list limit to 100. (workspace-list-default-100)


## v3.2.0 (2026-11-13)

### Features

- Create missing destination workspaces during migration workspace synchronization. (synchronize-destination-workspaces)


## v3.1.1 (2026-11-12)

### Other Changes

- `slcli migrate` migrates Test Monitor products, terminal results, and their steps into mapped destination workspaces, reporting part-number conflicts and failed items. (migration-testmonitor-results)


## v3.1.0 (2026-11-11)

### Features

- Add support for Python 3.15 and run CI on Python 3.15. (python-3-15-support)

### Bug Fixes

- Update GitHub Actions. (deps-renovate-github-actions)


## v3.0.2 (2026-11-11)

### Bug Fixes

- Allow migration discovery to read test results containing null property values. (migration-null-result-properties)

### Other Changes

- Configure the SLS E2E server through a repository variable and use the SLCLI-Test workspace. (sls-e2e-server)


## v3.0.1 (2026-11-10)

### Other Changes

- Map migration workspaces to existing destination workspaces with \--destination-profile\ (behind the unreleased \migration\ extra). (migration-workspace-mapping)


## v3.0.0 (2026-11-09)

### Breaking Changes

- Standardize destructive confirmation on --yes/-y while retaining existing --force aliases. Non-interactive destructive commands now require explicit consent, including comment and example deletion; example --dry-run remains prompt-free. Non-interactive table output now stops after one display page instead of draining client-side pages; use JSON with an explicit --take for automation. Pagination notices go to stderr when output is non-interactive. (cli-confirmation-contract)


## v2.5.7 (2026-11-02)

### Bug Fixes

- Keep `slcli info` working when the optional service probe cache cannot be saved. (#263)


## v2.5.6 (2026-10-29)

### Bug Fixes

- Reject non-positive result counts, preserve workspace records across capped or disabled-only pages, and collect the full requested tag JSON result set across continuation tokens. (cli-pagination-correctness)


## v2.5.5 (2026-10-28)

### Bug Fixes

- A profile's `ssl-verify: false` setting now applies only to requests sent to that profile's hosts, including function, notebook, DataFrame, and DFF editor requests. (ssl-verify-request-url)


## v2.5.4 (2026-10-28)

### Other Changes

- Add Test Monitor discovery and migration orchestration workflows. (migration-testmonitor-discovery)


## v2.5.3 (2026-10-28)

### Bug Fixes

- Bound shared API requests with 10-second connect and 60-second read timeouts (explicit overrides remain supported), classify transport errors with network exit code 5, and encode workspace name filters correctly. Synchronous function execution allows its execution timeout plus 60 seconds for response reads, or an unlimited read wait for infinite executions. (cli-request-reliability)


## v2.5.2 (2026-10-27)

### Bug Fixes

- Update dependency setuptools to v84 [SECURITY]. (deps-renovate-pypi-setuptools-vulnerability)


## v2.5.1 (2026-10-27)

### Other Changes

- Fix the Windows Prefect listener ownership test to compare the actual listener process ID. (windows-prefect-listener)


## v2.5.0 (2026-10-27)

### Features

- Add `--no-ssl-verify` to `slcli login` and `slcli config add` (saved as `ssl-verify: false`) to disable TLS verification for that profile's own server and Web UI hosts without setting `SLCLI_SSL_VERIFY` globally. Verification stays enabled by default. (profile-ssl-verify)

### Other Changes

- Add profile-explicit SystemLink API access for migration discovery. (migration-profile-connections)


## v2.4.8 (2026-10-27)

### Bug Fixes

- Update GitHub Actions. (deps-renovate-github-actions)


## v2.4.7 (2026-10-27)

### Other Changes

- Isolate unit tests from the developer's slcli config and `SLCLI_*` environment variables. (unit-test-config-isolation)


## v2.4.6 (2026-10-27)

### Other Changes

- Add an owned local Prefect server runtime for migration workflows. (migration-prefect-runtime)


## v2.4.5 (2026-10-27)

### Bug Fixes

- Update dependency filelock to v4.2.4 [SECURITY]. (deps-renovate-pypi-filelock-vulnerability)


## v2.4.4 (2026-10-27)

### Bug Fixes

- Update dependency black to v26.10.1 [SECURITY]. (deps-renovate-pypi-black-vulnerability)
- Update Python packages. (deps-renovate-python)


## v2.4.3 (2026-10-27)

### Other Changes

- Use the systemlink-cli-maintainers team as the default CODEOWNERS entry. (codeowners-maintainers-team)


## v2.4.2 (2026-10-27)

### Bug Fixes

- Update dependency filelock to v4. (deps-major-python-runtime-dependencies)


## v2.4.1 (2026-10-27)

### Bug Fixes

- Update dependency idna to v3.20. (deps-renovate-python-runtime-dependencies)


## v2.4.0 (2026-10-19)

### Features

- Add runtime SystemLink language detection, translated sample UI, and locale-aware
  formatting to `slcli webapp new`, while enabling SystemLink shell theme
  synchronization by default. (webapp-localization-theme)


## v2.3.1 (2026-10-16)

### Bug Fixes

- Update dependency mcp to v2.2.0 [SECURITY]. (deps-renovate-pypi-mcp-vulnerability)

### Documentation

- Move the evaluation gating and pull request workflows into reusable Copilot skills. (convert-prompts-to-skills)


## v2.3.0 (2026-10-07)

### Features

- Support fingerprint-verified public CA imports with `config trust add --certificate`, scoped to a server origin. Distinguish live certificates from saved CA or leaf trust anchors, verify self-signed status, and apply explicit certificate trust consistently to webapp requests and supported Python versions. Reject cross-origin redirects when using managed trust. (ca-certificate-trust)

### Bug Fixes

- Canonicalize managed certificate trust origins with Requests-compatible IDNA while retaining compatibility with existing Unicode-keyed trust records, including in trust show and list output. Only report an active managed trust certificate in trust show when its matching PEM passes certificate and fingerprint validation. Limit slcli's partial-chain verification override to validated managed trust while preserving native verification defaults for environment-provided CA bundles. Apply the same managed trust policy to info --debug TLS diagnostics so trusted intermediate CAs and leaf certificates do not produce false chain-verification failures. (managed-trust-idn)


## v2.2.2 (2026-10-06)

### Bug Fixes

- Bound idle managed-client socket receive waits so shutdown completes promptly on Windows even when socket shutdown does not wake the reader. (managed-client-windows-shutdown)


## v2.2.1 (2026-10-06)

### Bug Fixes

- Prevent managed-client shutdown timeouts by interrupting active Salt socket reads before closing their descriptors. (managed-client-shutdown)


## v2.2.0 (2026-10-06)

### Features

- Add `slcli auth template update` to update policy template fields. (auth-template-update)


## v2.1.0 (2026-10-06)

### Features

- Add `slcli auth template create` to create reusable Authorization API policy templates from a JSON statements file, with user/service types, custom properties, and JSON output. (auth-template-create)

### Bug Fixes

- Allow the managed-client minion test enough time to shut down after an idle socket receive on macOS Intel. (macos-intel-minion-shutdown)


## v2.0.2 (2026-10-05)

### Bug Fixes

- Replace Windows managed-client state ACLs with protected current-user-only permissions, removing inherited and explicit grants. (managed-client-windows-state)


## v2.0.1 (2026-10-02)

### Bug Fixes

- Avoid Apple's aborting system libcrypto shim when selecting the managed-client RSA X9.31 provider on macOS, with Python 3.14 macOS crypto and authentication CI coverage. (macos-libcrypto)
- Stop retrying idle receive timeouts once a managed-client Salt channel is closed. (managed-client-shutdown)


## v2.0.0 (2026-10-02)

### Breaking Changes

- New logins store API keys and PKCE credentials in the operating system's credential store by default, with an explicit file-store option and a warned file fallback when OS storage is unavailable. Add `slcli config secure` for existing plaintext profiles.

  Remove legacy global keyring reads and `slcli config migrate`; users who relied only on those entries, or on older per-token PKCE credentials, must run `slcli login` again to configure a profile.

  Remove the `SYSTEMLINK_API_URL`, `SYSTEMLINK_API_KEY`, and `SYSTEMLINK_WEB_URL` environment aliases; use `SLCLI_API_URL`, `SLCLI_API_KEY`, and `SLCLI_WEB_URL` instead. Replace the `SYSTEMLINK_PLATFORM` override with `SLCLI_PLATFORM`.

  Credential replacement, logout, and profile deletion retain retryable cleanup records for written or partially written OS credentials when cleanup fails. Credential changes, profile switching, and background configuration updates share a cross-process lock. Recovery errors identify abandoned credential IDs. Use `slcli config cleanup` to retry interrupted cleanup without deleting active profiles. Atomic configuration saves preserve symlinked paths.

  To remove obsolete macOS Keychain items manually, run `security delete-generic-password -s systemlink-cli -a <ACCOUNT>` for each of `SYSTEMLINK_API_KEY`, `SYSTEMLINK_API_URL`, `SYSTEMLINK_WEB_URL`, and `SYSTEMLINK_CONFIG`. (credential-store)

### Other Changes

- Update restricted-output command tests for the credential-store migration and isolate their configuration. (restricted-stream-tests)


## v1.31.5 (2026-10-02)

### Bug Fixes

- Update GitHub Actions. (deps-renovate-github-actions)


## v1.31.4 (2026-10-02)

### Bug Fixes

- Update dependency pyjwt to v2.14.0 [SECURITY]. (deps-renovate-pypi-pyjwt-vulnerability)


## v1.31.3 (2026-10-01)

### Bug Fixes

- Prevent Windows encoding errors in status, table, and JSON output from making successful commands fail, including webapp generation, version checks, and skill checks. (#240)


## v1.31.2 (2026-09-23)

### Bug Fixes

- Raise the MCP extra's minimum versions of AnyIO, HTTPX2, and HTTPCore2 to include the Dependabot security fixes. (dependabot-mcp-security)


## v1.31.1 (2026-09-23)

### Bug Fixes

- Update dependency towncrier to v26. (deps-renovate-major-python)


## v1.31.0 (2026-09-22)

### Features

- Add an opt-in Python managed-client test minion with isolated Salt identity state, deterministic fixture handlers, and REST key-management support. (managed-client)

### Bug Fixes

- Persist asset identification records so managed-client asset removal can delete the matching record. (managed-client-asset-records)
- Support deterministic `ni_asset.remove_asset` and `ni_asset.refresh` jobs in the managed-client fixture. (managed-client-assets)
- Harden the managed-client test minion with bounded reconnects, verified destructive cleanup, real Salt-compatible RSA X9.31 lifecycle signatures, cross-platform protected state permissions, and standard CLI error handling. (managed-client-hardening)
- Show safe Salt job identifiers, functions, targets, and return statuses in managed-client lifecycle output. (managed-client-job-details)
- Keep managed-client pending-approval output on a single updating terminal line instead of repeatedly adding console log lines. (managed-client-pending-approval)
- Publish managed-client blackout state through Salt's authenticated grain cache update path. (managed-client-publish-grains)
- Accept no-argument single-function Salt jobs such as `nisysmgmt.restart` and publish the managed client's boot time for restart tracking. (managed-client-restart)
- Generate a fresh Salt request nonce for every managed-client job return instead of reusing the authentication nonce. (managed-client-return-nonce)


## v1.30.3 (2026-09-22)

### Bug Fixes

- Update dependency lxml to v6.1.3. (deps-renovate-python)
- Update dependency rich-click to v1.9.9. (deps-renovate-python-runtime-dependencies)


## v1.30.2 (2026-09-22)

### Bug Fixes

- Update dependency setuptools to v83 [SECURITY]. (deps-renovate-pypi-setuptools-vulnerability)


## v1.30.1 (2026-09-22)

### Bug Fixes

- Update GitHub Actions. (deps-renovate-github-actions)


## v1.30.0 (2026-09-22)

### Features

- Add `slcli config trust show` to inspect a server certificate without trusting it. (trust-show)


## v1.29.4 (2026-09-21)

### Bug Fixes

- Use the SystemLink Server Tag Rule Engine versioning endpoint to positively identify SLS installations and return exit code PERMISSION_DENIED when no authenticated service probe succeeds and service verification returns mixed unauthorized and not-found responses. (config-sls-api-key-verification)


## v1.29.3 (2026-09-17)

### Bug Fixes

- Use Web Server identity validation for PKCE logins while preserving SLE/SLS platform metadata during login and bearer health checks. Update generated Angular webapps to use TypeScript's current module resolution and source directory settings without deprecated compiler options. (webapp-typescript-config)


## v1.29.2 (2026-09-17)

### Documentation

- Expand the slcli agent skill with domain concepts, command-routing guidance, analysis recipes, and regression evaluations. (slcli-skill-guidance)


## v1.29.1 (2026-09-17)

### Bug Fixes

- Make the MCP Skills catalog test independent of Windows line-ending conversion. (windows-mcp-skills-catalog)


## v1.29.0 (2026-09-17)

### Features

- Expose the bundled slcli Agent Skill through the experimental MCP Skills extension. (mcp-skills-extension)


## v1.28.1 (2026-09-17)

### Bug Fixes

- Make the skill evaluation grader fixture platform-independent so Windows release builds can publish. (windows-release-test-fixture)


## v1.28.0 (2026-09-11)

### Features

- Add slcli skill eval workflow prompts, scripts, and docs for gated benchmarking. (slcli-skill-eval-workflow)


## v1.27.7 (2026-09-04)

### Other Changes

- Adopt the shared NI Python Renovate configuration. (migrate-python-renovate-config)


## v1.27.6 (2026-09-02)

### Bug Fixes

- Update Python runtime dependencies. (deps-python-runtime-dependencies)


## v1.27.5 (2026-09-02)

### Bug Fixes

- Update dependency isort to v9. (deps-isort-9-x)
- Update dependency mcp to v2.1.1. (deps-mcp-2-x-lockfile)


## v1.27.4 (2026-09-02)

### Bug Fixes

- Remove the duplicate shell header and unsupported Angular development options from generated webapp templates. (webapp-template-duplicate-header)


## v1.27.3 (2026-09-02)

### Features

- Add version checks and custom destination directories to the bundled AI skill installer. (skill-versioning)
- Add `slcli version check` to compare the installed version with PyPI and show the update command for Homebrew, Scoop, pipx, uv, or pip installations. Update the bundled agent skill to check both the CLI and skill versions as routine workflow and troubleshooting hygiene. (version-check)

### Bug Fixes

- Build SystemLink Server webapp URLs using the WebVI host route. (webapp-server-url)


## v1.27.2 (2026-09-01)

### Bug Fixes

- Expand the bundled SystemLink skill with a focused webapp deployment workflow and add the `-f` alias to `webapp list`. (focused-webapp-skill)


## v1.27.1 (2026-08-31)

### Bug Fixes

- Refresh bundled CLI guidance to match current command behavior, recommend focused webapp scaffolds, and hide the legacy webapp init command from help. (focused-webapp-skill)


## v1.27.0 (2026-08-28)

### Features

- Add external example fixture provisioning and deletion, including fixture assets and richer demo metadata. (#213)


## v1.26.3 (2026-08-27)

### Bug Fixes

- Prevent interactive pagination prompts from blocking captured CLI output and improve Windows E2E subprocess configuration handling. (windows-e2e-noninteractive)


## v1.26.2 (2026-08-27)

### Bug Fixes

- Run E2E tests against the SLE test tier and SLS base environment, while selecting only supported services and accepting empty collections. (sls-e2e-test-selection)


## v1.26.1 (2026-08-21)

### Bug Fixes

- Update Python, JavaScript, and GitHub Actions dependencies flagged in issue #79. (deps-issue-79)


## v1.26.0 (2026-08-21)

### Features

- Generate a runtime-only CycloneDX SBOM by default, removing development-marked components, and refresh compatible Angular and NI package dependencies for new Angular webapps. (webapp-sbom)


## v1.25.1 (2026-08-20)

### Bug Fixes

- Use the Web URL service probes during PKCE login and health checks so the active SystemLink platform is detected correctly. (pkce-platform-detection)


## v1.25.0 (2026-08-20)

### Features

- Add opt-in browser-based PKCE login for the Stratus Token Service, using direct bearer access tokens while preserving API-key login as the default. (pkce-login)


## v1.24.0 (2026-08-18)

### Features

- Make the MCP server self-describing with client guidance resources, workflow prompts, tool metadata, and the first typed workspace response. (mcp-client-guidance)

### Bug Fixes

- Update dependency mcp to v2.0.0, support its server and streamable HTTP APIs,
  and use modern MCP protocol discovery with a legacy handshake fallback. (deps-mcp-2-x-lockfile)


## v1.23.0 (2026-08-18)

### Features

- Add package resources to example fixtures, including deterministic dummy `.nipkg` generation, local package files, and explicit repository package URLs. (example-package-resources)


## v1.22.1 (2026-08-12)

### Bug Fixes

- Make `webapp new` reliably detect Node.js and npm on Windows and decode npm output without locale errors. (webapp-new-windows-bootstrap)


## v1.22.0 (2026-08-08)

### Features

- Support installing example fixtures from an arbitrary local `config.yaml` with `slcli example install --file`; referenced files are resolved relative to the fixture directory. (arbitrary-example-install)


## v1.21.0 (2026-08-08)

### Features

- Add the Nigel Systems and Products query fixture and extend example provisioning to support feeds, deployment states, tags, specifications, alarms, and populated DataFrame rows. (example-provisioner-resource-support)


## v1.20.0 (2026-08-07)

### Features

- Add alarm listing, inspection, acknowledgment, force-clear, deletion, transition, and terminal monitoring commands. (alarm-support)


## v1.19.0 (2026-08-07)

### Features

- Add a `--graph` option to render numeric tag history as a terminal sparkline. (tag-history-graph)


## v1.18.2 (2026-08-06)

### Bug Fixes

- Update dependency cyclonedx-bom to v7.3.1. (deps-cyclonedx-bom-7-x-lockfile)
- Update dependency mypy to v2.3.0. (deps-mypy-2-x-lockfile)


## v1.18.1 (2026-08-03)

### Bug Fixes

- Update GitHub Actions to v7. (deps-major-github-actions)
- Fix Windows release validation for self-signed certificate trust support. (windows-self-signed-trust)


## v1.18.0 (2026-08-03)

### Features

- Add explicit trust-store support for SystemLink servers using self-signed TLS certificates. (self-signed-certificate-trust)


## v1.17.4 (2026-07-28)

### Bug Fixes

- Add pipx-focused MCP dependency guidance and expose an install-time MCP extra (`systemlink-cli[mcp]`) so users can enable MCP support in one install. (mcp-pipx-install)


## v1.17.3 (2026-07-28)

### Bug Fixes

- Include the conflicting webapp ID and published URL when publishing a duplicate webapp name. (webapp-conflict-details)


## v1.17.2 (2026-07-21)

### Bug Fixes

- Prevent privileged workflows from checking out pull request-controlled code when generating dependency update fragments. (secure-bot-towncrier-checkout)


## v1.17.1 (2026-07-21)

### Bug Fixes

- Update dependency mypy to v2.2.0. (deps-mypy-2-x-lockfile)


## v1.17.0 (2026-07-16)

### Features

- Add `slcli system create` for registering virtual systems. (system-virtual-create)


## v1.16.3 (2026-07-13)

### Bug Fixes

- Upgrade transitive dependencies to resolve open security advisories. (deps-security-alerts)


## v1.16.2 (2026-07-13)

### Bug Fixes

- Update dependency pyinstaller to v6.21.0. (deps-pyinstaller-6-x-lockfile)
- Update dependency pytest to v9.1.1. (deps-pytest-9-x-lockfile)


## v1.16.1 (2026-07-13)

### Bug Fixes

- Update dependency lxml to v6.1.1. (deps-lxml-6-x-lockfile)
- Update dependency mcp to v1.28.1. (deps-mcp-1-x-lockfile)


## v1.16.0 (2026-07-10)

### Features

- Add OK feature-pack support and enable dashboard, list-detail, and admin hosted webapp templates. (webapp-template-support)


## v1.15.2 (2026-07-09)

### Bug Fixes

- Fix custom field export/create round-trips for linked-resource DFFs by accepting exported field type values and writing importable export payloads. (fix-customfield-linked-resource-roundtrip)


## v1.15.1 (2026-07-07)

### Bug Fixes

- Normalize webapp dry-run file paths so preview output uses forward slashes on Windows. (windows-webapp-dry-run-paths)


## v1.15.0 (2026-06-30)

### Features

- Improve the datasheet parsing skill with autonomous defaults, a bundled spec import example, and a reusable import helper. (#126)


## v1.14.5 (2026-06-30)

### Bug Fixes

- Update dependency black to v26.5.1. (deps-black-26-x-lockfile)


## v1.14.4 (2026-06-30)

### Bug Fixes

- Update Python runtime dependencies. (deps-python-runtime-dependencies)


## v1.14.3 (2026-06-30)

### Bug Fixes

- Fix dependency-bot Towncrier fragment handling for untracked newsfragments while preserving Renovate branch updates after the fragment workflow commits. (deps-debug-renovate-pipeline-failures)


## v1.14.2 (2026-06-30)

### Bug Fixes

- Reduce `slcli webapp new` scaffold install and build warnings by updating the generated Angular starter dependencies, bootstrap path, and default build budget. (webapp-scaffold-warnings)


## v1.14.1 (2026-06-30)

### Bug Fixes

- Raise the minimum supported versions of cryptography, PyJWT, and python-multipart to secure releases and refresh the lockfile. (deps-security-refresh)


## v1.14.0 (2026-06-30)

### Features

- Add `slcli webapp new` as the recommended hosted Angular bootstrap path with a bundled phase-1 blank template, optional Plugin Manager metadata, built-in SystemLink hosting conventions, and restored bundled `slcli` agent skill content that includes the hosted webapp guidance. (webapp-new-bootstrap)


## v1.13.21 (2026-06-24)

### Other Changes

- Add SCA scanning configuration (add-sca-scanning)


## v1.13.20 (2026-05-27)

### Bug Fixes

- Disable bundled AI skill installation, remove bundled skill files from packaged artifacts, and document that AI skills are currently unavailable. (skills-temporary-unavailable)


## v1.13.19 (2026-05-20)

### Bug Fixes

- Normalize SBOM RECORD path matching so release-time metadata extraction works on Windows runners. (windows-sbom-record-paths)


## v1.13.18 (2026-05-20)

### Bug Fixes

- Improve release SBOM generation by excluding dev dependencies and enriching CycloneDX metadata. (improve-sbom-quality)


## v1.13.17 (2026-05-19)

### Bug Fixes

- Separate config view from runtime info so `slcli config view` shows stored profile values while `slcli info` shows effective resolved values and override sources. (config-view-info-separation)


## v1.13.16 (2026-05-19)

### Bug Fixes

- Show the effective API URL, API key, and Web URL source in `slcli info` and `slcli config view`, and add preferred `SLCLI_API_*` / `SLCLI_WEB_URL` environment aliases alongside legacy `SYSTEMLINK_*` names. (auth-source-visibility)


## v1.13.15 (2026-05-18)

### Other Changes

- Improve CI handling of Towncrier fragments for dependency bot pull requests. (towncrier-ci-bot-prs)


## v1.13.14 (2026-05-18)

### Bug Fixes

- Update dependency python-multipart to v0.0.29. (deps-python-multipart-0-x-lockfile)


## v1.13.13 (2026-05-15)

### Bug Fixes

- Show server-provided API error messages instead of generic HTTP status errors. (improve-api-error-details)


## v1.13.12 (2026-05-15)

### Bug Fixes

- Update dependency rich to v15 (#146)


## v1.13.11 (2026-05-15)

### Bug Fixes

- Expand `slcli info --debug` to include TLS trust, proxy, and leaf certificate diagnostics. (#153)


## v1.13.10 (2026-05-14)

### Bug Fixes

- Add a debug flag to `slcli info` to print HTTP request and response details. (#152)


## v1.13.9 (2026-05-14)

### Documentation

- Improve `slcli routine` skill documentation and trigger guidance. (#146)

### Other Changes

- Automate Towncrier fragment handling for dependency bot pull requests. (dependency-bot-towncrier)


## v1.13.8 (2026-05-12)

### Documentation

- Update the SystemLink webapp skill documentation and reference guidance. (#149)


## v1.13.7 (2026-05-12)

### Documentation

- Document Grafana notebook output restrictions, restore the Data Table Analysis interface in
  the notebook skill reference, and clarify Data Space Analysis vector descriptors. (#148)


## v1.13.6 (2026-05-12)

### Documentation

- Enrich systemlink-notebook agent skill with Python client service-gap guidance and API ergonomics notes; move example command to Configure group. (#143)

### Other Changes

- Refresh the locked Python dependencies in `poetry.lock`. (#147)


## v1.13.5 (2026-05-05)

### Other Changes

- Improve top-level slcli help grouping, description consistency, and panel alignment. (#142)


## v1.13.4 (2026-05-05)

### Bug Fixes

- Harden custom field editor proxying and notebook download path handling. (#141)


## v1.13.3 (2026-05-05)

### Bug Fixes

- Harden login and config validation to reject malformed SystemLink URLs and API keys, and fail without saving unreachable or unauthorized profiles. (#140)


## v1.13.2 (2026-05-05)

### Documentation

- Update website to include info about new skills (#139)


## v1.13.1 (2026-05-04)

### Other Changes

- Refresh locked dependency versions in poetry.lock. (#137)


## v1.13.0 (2026-05-01)

### Features

- Add a new `state` command group for listing, inspecting, creating, importing, exporting, capturing, and reverting SystemLink software states. (#136)


## v1.12.0 (2026-04-29)

### Features

- Add a new `slcli dataframe` command group for DataFrame table discovery, schema inspection, row query and decimation, CSV export, append, and metadata lifecycle operations. (#134)


## v1.11.5 (2026-04-27)

### Bug Fixes

- Fix the Homebrew formula to install the staged slcli archive contents correctly. (#134)


## v1.11.4 (2026-04-27)

### Bug Fixes

- Fix Homebrew and Scoop release packaging and rerun behavior. (#133)


## v1.11.3 (2026-04-24)

### Other Changes

- Resolved the current security findings by upgrading vulnerable direct and transitive Python dependencies, replacing the stale external lint wrapper with a repo-local styleguide command, and hardening the web editor proxy against unsafe upstream URLs. (resolve-dependabot-security-alerts)


## v1.11.2 (2026-04-24)

### Documentation

- Update the NI package skill guidance for quoted TargetDir usage and build-counter package versions. (#125)


## v1.11.1 (2026-04-24)

### Documentation

- Improve notebook skill guidance with validation guardrails, Systems Grid output patterns, and notebook execution troubleshooting. (#123)


## v1.11.0 (2026-04-23)

### Features

- Prefer the materialized `search-systems` endpoint for system queries with automatic fallback to `query-systems`, and add JSON field selection options for `slcli system list`. (#121)


## v1.10.0 (2026-04-22)

### Features

- Add `slcli spec` commands for listing, querying, creating, updating, deleting, importing, and exporting SystemLink specifications, and restructure the bundled `slcli` skill into a compact entry point with on-demand reference docs for commands, datasheet workflows, and troubleshooting. (#120)


## v1.9.4 (2026-04-22)

### Bug Fixes

- Switch the repository from python-semantic-release to a Towncrier-based release flow that requires PR news fragments, computes the next version from fragment types, and rebuilds `CHANGELOG.md` during release automation.


## v0.42.0 (2026-03-03)

### Features

- Add CycloneDX SBOM generation to CI and release pipeline
  ([#76](https://github.com/ni-kismet/systemlink-cli/pull/76),
  [`2fe2ffb`](https://github.com/ni-kismet/systemlink-cli/commit/2fe2ffbcd9e4e8efe49a28f1990e00004635f78b))

- Add sbom job to release.yml that generates sbom.cdx.json using cyclonedx-py - Attach sbom.cdx.json
  to GitHub releases alongside platform binaries - Add SBOM generation step to ci.yml for artifact
  visibility on every build - cyclonedx-bom is already a dev dependency in pyproject.toml


## v0.41.0 (2026-03-03)

### Chores

- **release**: 0.41.0
  ([`5625a0b`](https://github.com/ni-kismet/systemlink-cli/commit/5625a0b44303458b14e153f1b2c2579dff347864))

### Features

- **system**: Add --include-* flags to system get for related resources
  ([#73](https://github.com/ni-kismet/systemlink-cli/pull/73),
  [`073772d`](https://github.com/ni-kismet/systemlink-cli/commit/073772dc6f2fb7b015bcf0dca1527ff238eb4bf4))

* feat(system): add --include-* flags to system get for related resources

Extend `system get` to fetch and display related resources from multiple SystemLink services in
  parallel:

- --include-assets: Assets from niapm/v1 - --include-alarms: Active alarm instances from nialarm/v1
  - --include-jobs: Recent jobs from nisysmgmt/v1 - --include-results: Test results from
  nitestmonitor/v2 - --include-states: System states from nisystemsstate/v1 - --include-workitems:
  Scheduled work items from niworkitem/v1 - --include-all: All of the above plus packages and feeds
  - --take/-t: Limit rows per section (default: 10) - --workitem-days: Time window half-width for
  work items (default: 30)

Related resources are fetched concurrently via ThreadPoolExecutor. Per-section fetch errors are
  handled gracefully (warning in table mode, error field in JSON mode).

Also cleans up .gitignore to use glob pattern for .playwright-cli/ and updates README with new usage
  examples.

* fix(system): parameterize filter queries, clarify --include-states help, remove duplicate error
  output

* feat(system): remove --include-states option (nisystemsstate lacks per-system filtering)

* docs(skill): remove --include-states from system get examples

* fix(system): correct filter syntax for assets/jobs/alarms/results/workitems fetch helpers

* fix(system): add returnCount=true to query-assets request

* fix(system): move returnCount to request body for query-assets


## v0.40.2 (2026-03-03)

### Bug Fixes

- Propagate profile workspace default to all command modules
  ([#75](https://github.com/ni-kismet/systemlink-cli/pull/75),
  [`d54b50a`](https://github.com/ni-kismet/systemlink-cli/commit/d54b50aeaede0c7d72d40ffa73f0bd9f633ec125))

* fix: propagate profile workspace default to all command modules

The config 'workspace' setting in profiles was stored but never applied across the majority of CLI
  commands. Only ~11 of ~54 workspace-aware call sites used the profile fallback.

Add get_effective_workspace() helper in workspace_utils.py that returns the explicit workspace value
  or falls back to get_default_workspace() from the active profile. Apply this helper across all
  workspace-aware commands in 14 click modules covering all four resolution paths:
  resolve_workspace_filter, resolve_workspace_id, get_workspace_id_with_fallback, and
  validate_workspace_access.

Design decisions: - List/filter operations: profile default applied unconditionally - Create
  operations: profile default applied when no workspace given - Update operations: profile default
  NOT applied (would silently move resources to another workspace without explicit user intent) -
  Import-from-file: profile default applied only when workspace is absent from both CLI flag and
  JSON file

Also add/update unit tests and autouse fixtures to prevent Also add/update unit tests and autouse
  fixtures to prevent Also add/upssertions.

* feat: add --workspace all sentinel to bypass profile default filter

### Chores

- **release**: 0.40.2
  ([`545f7da`](https://github.com/ni-kismet/systemlink-cli/commit/545f7da3ac0f5281def3c9e763db51a2f1c9ad8c))


## v0.40.1 (2026-03-03)

### Bug Fixes

- Clean up docs and routine error handling
  ([`6efa385`](https://github.com/ni-kismet/systemlink-cli/commit/6efa385ea581ba182af88a79cb2e015fd653e373))

### Chores

- **release**: 0.40.1
  ([`f4ade96`](https://github.com/ni-kismet/systemlink-cli/commit/f4ade960cb189d7cddadab57a55865f1914d0a7f))

### Documentation

- Add playwright-cli skill
  ([`6fe1aaa`](https://github.com/ni-kismet/systemlink-cli/commit/6fe1aaaa4a932b87f31ff63c16c1244527d627c5))


## v0.40.0 (2026-03-03)

### Chores

- **release**: 0.40.0
  ([`6c9683d`](https://github.com/ni-kismet/systemlink-cli/commit/6c9683d5af5801974eafbeb1e476a9cce06ef699))

### Features

- **workitem**: Add --system, --fixture, --dut resource flags to schedule command
  ([#74](https://github.com/ni-kismet/systemlink-cli/pull/74),
  [`5baa1d8`](https://github.com/ni-kismet/systemlink-cli/commit/5baa1d829dc6bf30ff64d84ad47d25a9d09eba75))

- Add repeatable --system, --fixture, --dut options to `workitem schedule` - Build
  resources.systems/fixtures/duts.selections payload from provided IDs - Update validation guard to
  accept resource-only scheduling (no time required) - Add 6 unit tests covering all resource flag
  combinations - Update README with resource scheduling examples - Update skill docs: asset type
  notes (FIXTURE = slot), workitem schedule entry - Add Recipe 11 to analysis-recipes.md for
  fixture/system scheduling workflow


## v0.39.0 (2026-03-02)

### Chores

- **release**: 0.39.0
  ([`9520944`](https://github.com/ni-kismet/systemlink-cli/commit/9520944fb0a4fbebf1edc862a32b022af9467734))

### Features

- **testmonitor**: Add product create, update, and delete commands
  ([#72](https://github.com/ni-kismet/systemlink-cli/pull/72),
  [`8d048b9`](https://github.com/ni-kismet/systemlink-cli/commit/8d048b94045d567bdc9b2e75023c5c07cc12eff0))

Add CRUD operations for Test Monitor products:

- product create: Create products with part number, name, family, workspace, keywords, and
  properties - product update: Update existing products with merge or replace mode - product delete:
  Delete single or multiple products with confirmation

Includes: - 12 new unit tests (944 total passing) - README documentation with usage examples -
  SKILL.md updated with new command reference - Proper error handling with ExitCodes - Readonly mode
  checking - JSON and table output formats


## v0.38.0 (2026-03-02)

### Chores

- **release**: 0.38.0
  ([`f62ee6b`](https://github.com/ni-kismet/systemlink-cli/commit/f62ee6baa9e4d12d035b7797110a919df6fc5c2e))

### Features

- Add workitem create-from-template command
  ([#71](https://github.com/ni-kismet/systemlink-cli/pull/71),
  [`af99155`](https://github.com/ni-kismet/systemlink-cli/commit/af99155a0d1be778bb49c8cab43823b7e645a07c))

* feat: add workitem create-from-template command

- New command that fetches a work item template by ID and pre-fills name, type, description,
  workspace, and partNumber from it - All fields can be overridden via CLI options: --name, --state,
  --description, --assigned-to, --workflow-id, --workspace, --part-number - Supports --format table
  (default) and json - 5 unit tests covering: happy path, field overrides, template not found, JSON
  output, and partNumbers seeding - Updated README.md and SKILL.md with usage examples

* review: add readonly-mode and failed-items tests; fix fragile part-number test


## v0.37.2 (2026-03-02)

### Bug Fixes

- Workitem test failure
  ([`15fee1e`](https://github.com/ni-kismet/systemlink-cli/commit/15fee1e4e05948fe91d9ca5a975995403bd5ae1b))

### Chores

- **release**: 0.37.2
  ([`43d0c30`](https://github.com/ni-kismet/systemlink-cli/commit/43d0c307f9c15a31aabf03ec2256e7e62ef61b20))


## v0.37.1 (2026-03-02)

### Bug Fixes

- Skills install
  ([`cd9792f`](https://github.com/ni-kismet/systemlink-cli/commit/cd9792f2b3c446765e5865734bdd8404a6d1dd90))

### Chores

- **release**: 0.37.1
  ([`db63ca3`](https://github.com/ni-kismet/systemlink-cli/commit/db63ca355189fd2f51b83af01c3c108dbf203d87))


## v0.37.0 (2026-03-02)

### Chores

- **release**: 0.37.0
  ([`9c472b8`](https://github.com/ni-kismet/systemlink-cli/commit/9c472b829a761eb2ca1ea2644508dad3df941774))

### Features

- Add workitem and reorganize workflow and template commands
  ([#70](https://github.com/ni-kismet/systemlink-cli/pull/70),
  [`f39b383`](https://github.com/ni-kismet/systemlink-cli/commit/f39b3838c0667a27c9c79c311ce5276b95519981))


## v0.36.0 (2026-02-27)

### Chores

- **release**: 0.36.0
  ([`e297430`](https://github.com/ni-kismet/systemlink-cli/commit/e2974302ae746596f3d06d99bd7bf1ae51c7ce2d))

### Features

- Add slcli skill install command for AI agent skills
  ([#69](https://github.com/ni-kismet/systemlink-cli/pull/69),
  [`64618ef`](https://github.com/ni-kismet/systemlink-cli/commit/64618ef477ba4dc6d5587ade1f88a0e78ba1ab42))

* feat: add skill install command

* review feedback


## v0.35.1 (2026-02-27)

### Bug Fixes

- Mcp dependencies
  ([`a51dd30`](https://github.com/ni-kismet/systemlink-cli/commit/a51dd30f7e72ce49d9a281798ca1f9e1c5016ec9))

### Chores

- **release**: 0.35.1
  ([`fd6490a`](https://github.com/ni-kismet/systemlink-cli/commit/fd6490a6b5e62174510e234fdc7104acd114cc64))


## v0.35.0 (2026-02-27)

### Chores

- **release**: 0.35.0
  ([`bb85ebe`](https://github.com/ni-kismet/systemlink-cli/commit/bb85ebecfc7d28afb51405524d08f8b86d0a63dc))

### Features

- Add MCP server for AI assistant integration
  ([#68](https://github.com/ni-kismet/systemlink-cli/pull/68),
  [`41cfc4a`](https://github.com/ni-kismet/systemlink-cli/commit/41cfc4a67feb1ab9d00bfccc3bd23bf5c8305b8d))

* feat: add mcp server support


## v0.34.0 (2026-02-26)

### Chores

- **release**: 0.34.0
  ([`9a19d1d`](https://github.com/ni-kismet/systemlink-cli/commit/9a19d1d9377169d218c7c4ce50d387d3f6b7d9ec))

### Features

- Add routine command group ([#67](https://github.com/ni-kismet/systemlink-cli/pull/67),
  [`070faa0`](https://github.com/ni-kismet/systemlink-cli/commit/070faa0b736079c957fa153cdbca3d56d3cc4456))

- Add slcli/routine_click.py with list, get, create, update, enable, disable, and delete subcommands
  for both v1 (notebook scheduling) and v2 (tag-event / alarm-action) Routines APIs - Support
  --format table/json, --take, --filter (name), --workspace, --enabled/--disabled filters, and
  interactive pagination for list - Register routine commands in main.py - Add 35 unit tests
  (tests/unit/test_routine_click.py) - Add E2E test suite (tests/e2e/test_routine_e2e.py) with
  lifecycle, filter, error-handling, and v1 tests; register 'routine' marker in
  tests/e2e/conftest.py - Fix webapp E2E cleanup: use try/finally so the webapp is always deleted
  even when an assertion fails mid-test - Document all commands and options in README.md - Add
  routine section with schemas and examples to skills/slcli/SKILL.md


## v0.33.0 (2026-02-26)

### Chores

- **release**: 0.33.0
  ([`9d25c50`](https://github.com/ni-kismet/systemlink-cli/commit/9d25c502b5c8cdad83784ac0d069145ecdaf9214))

### Features

- Add Exercise 7-1 example (Create and Schedule Test Plans)
  ([#66](https://github.com/ni-kismet/systemlink-cli/pull/66),
  [`98887d0`](https://github.com/ni-kismet/systemlink-cli/commit/98887d0bc00a0a5a579d1a5d052895b76a694a7f))

* feat: add exercise 7-1 example

* delete unnecessary docs


## v0.32.0 (2026-02-25)

### Chores

- **release**: 0.32.0
  ([`3233d98`](https://github.com/ni-kismet/systemlink-cli/commit/3233d98945f2d8914b775899f6ae7ce44d8bdb2b))

### Features

- Add comment support ([#65](https://github.com/ni-kismet/systemlink-cli/pull/65),
  [`0507b00`](https://github.com/ni-kismet/systemlink-cli/commit/0507b006096592a4d31b7aa4a361366ea9b958bd))


## v0.31.9 (2026-02-23)

### Bug Fixes

- Add exercise 5-1 example ([#64](https://github.com/ni-kismet/systemlink-cli/pull/64),
  [`f109ce8`](https://github.com/ni-kismet/systemlink-cli/commit/f109ce8df3975312626444f07c8c7acb76c60b8c))

### Chores

- **release**: 0.31.9
  ([`8ed0816`](https://github.com/ni-kismet/systemlink-cli/commit/8ed081616d412aa21d27eed20a8f2a3afdfae259))


## v0.31.8 (2026-02-19)

### Bug Fixes

- Tag datatype detection
  ([`f1f090a`](https://github.com/ni-kismet/systemlink-cli/commit/f1f090a3c8d8a11e0f3fac54f915500b48b249ba))

### Chores

- **release**: 0.31.8
  ([`c03881d`](https://github.com/ni-kismet/systemlink-cli/commit/c03881d794fd4318228a6030d2e375fbff9b9029))


## v0.31.7 (2026-02-19)

### Bug Fixes

- Tag commands without specifying workspace and help formatting
  ([`c4af1ce`](https://github.com/ni-kismet/systemlink-cli/commit/c4af1ce47b515649b5efd53e62f647818db39a8a))

### Chores

- **release**: 0.31.7
  ([`275473e`](https://github.com/ni-kismet/systemlink-cli/commit/275473e673732052ff49772cdceae6981c596635))


## v0.31.6 (2026-02-11)

### Bug Fixes

- Performance improvements, bug fixes, and a new Agent Skills definition for slcli
  ([#63](https://github.com/ni-kismet/systemlink-cli/pull/63),
  [`634fb92`](https://github.com/ni-kismet/systemlink-cli/commit/634fb92ee3f708e8296fa3e4d6efa695a07acf3c))

* chore: staged changes (create PR) — automated

* feat: add skill.md

* lint fix

* fix: Resolve PR feedback - LINQ operators, asset failure handling, testmonitor improvements,
  system list docs

### Chores

- **release**: 0.31.6
  ([`de1f5ef`](https://github.com/ni-kismet/systemlink-cli/commit/de1f5ef9d7801f4917775f16564e228be946dcf7))


## v0.31.5 (2026-02-11)

### Bug Fixes

- Lint fixes
  ([`f553428`](https://github.com/ni-kismet/systemlink-cli/commit/f55342878b06eeb943459fc6f90c077939a59be3))

### Chores

- **release**: 0.31.5
  ([`c4ad9e5`](https://github.com/ni-kismet/systemlink-cli/commit/c4ad9e5a4c8448c62a30a477708c77f8041a304e))


## v0.31.4 (2026-02-11)

### Bug Fixes

- Prevent real HTTP calls in unit tests
  ([`576b3c0`](https://github.com/ni-kismet/systemlink-cli/commit/576b3c091289ebea9bf5f7ac9b6474dd0a11e837))

- Patch get_workspace_map in all *_click modules that import it at module level - Add safety net
  patching of requests.get/post/put/delete globally - Update 3 tests that expect workspace names to
  provide their own mocks

This fixes slow unit test runs on macOS CI where network timeouts caused tests to take 70+ seconds
  instead of ~1 second.

### Chores

- **release**: 0.31.4
  ([`6ccbc5a`](https://github.com/ni-kismet/systemlink-cli/commit/6ccbc5ab37bd2726f8fca07fb48d939c1c262481))


## v0.31.3 (2026-02-11)

### Bug Fixes

- Prevent network calls in unit tests causing macOS CI slowdown
  ([`d63f82c`](https://github.com/ni-kismet/systemlink-cli/commit/d63f82cbcc759026942ae1fa52e6a12ca306fc89))

Root cause: get_workspace_display_name() in workspace_utils.py calls get_workspace_map() which makes
  real HTTP requests. Tests patched the function in module namespaces but workspace_utils imports it
  directly from utils, bypassing those patches.

On macOS CI, TCP connections to localhost:8000 timeout slowly (~75s) instead of failing immediately
  like on Linux, causing 1+ hour test runs.

Fix: Add autouse fixture in conftest.py to patch slcli.workspace_utils.get_workspace_map for all
  unit tests.

### Chores

- **release**: 0.31.3
  ([`92dfd46`](https://github.com/ni-kismet/systemlink-cli/commit/92dfd4603739844e9a71b16b81af87206b7ac208))


## v0.31.2 (2026-02-11)

### Bug Fixes

- Macos slow tests
  ([`5b25bab`](https://github.com/ni-kismet/systemlink-cli/commit/5b25bab201f215fa86d9d943bad20abd7a551b8d))

### Chores

- **release**: 0.31.2
  ([`17d9222`](https://github.com/ni-kismet/systemlink-cli/commit/17d9222d8e9e6642667381bd7e62201c2a267e33))


## v0.31.1 (2026-02-11)

### Bug Fixes

- Test slowdowns
  ([`18317fe`](https://github.com/ni-kismet/systemlink-cli/commit/18317fe168f6def4823261ecdeaf05e1722c756a))

### Chores

- **release**: 0.31.1
  ([`d29f29e`](https://github.com/ni-kismet/systemlink-cli/commit/d29f29e8e9bcfcef9ff9af4d3eca377ce74a9ec0))


## v0.31.0 (2026-02-11)

### Chores

- **release**: 0.31.0
  ([`c1cff7c`](https://github.com/ni-kismet/systemlink-cli/commit/c1cff7c67134a79e83a8c7ef702119eeb8e2ef47))

### Features

- Add system and asset commands ([#62](https://github.com/ni-kismet/systemlink-cli/pull/62),
  [`af15970`](https://github.com/ni-kismet/systemlink-cli/commit/af15970dbae8f8b88cd61c8426885c208376ecb0))

* feat: add asset commands - phase 1 - 3

* feat: add system commands

* fix: address PR review feedback

- Validate property filter keys against safe identifier pattern [A-Za-z0-9_.] - Reject property
  filters without KEY=VALUE format with INVALID_INPUT exit code - Add explanatory comments to all
  bare except clauses - Fix E2E tests to handle both list and dict responses from asset create - Fix
  --model-name assertion in asset create help test - Update asset proposal doc to reflect
  implemented create/update/delete commands - Add unit tests for property filter validation (missing
  =, unsafe key)

* fix: asset create payload and E2E response parsing

- Add default location with assetPresence=UNKNOWN to create payload (required by POST
  /niapm/v1/assets API) - Change model-number and vendor-number from str to int (API expects int32)
  - Fix E2E tests to handle {"assets": [...], "failed": [...]} response wrapper from the create API


## v0.30.0 (2026-02-10)

### Chores

- **release**: 0.30.0
  ([`a2eb2b1`](https://github.com/ni-kismet/systemlink-cli/commit/a2eb2b11a052242a8670ffa93006dfda99e52a84))

### Features

- Test Monitor Phase 2 + summary/grouping
  ([#54](https://github.com/ni-kismet/systemlink-cli/pull/54),
  [`facffc0`](https://github.com/ni-kismet/systemlink-cli/commit/facffc0fbbcebb72883e8ed2a247a5a517055bd7))

* phase 2 changes

* feat: testmonitor summary and grouping options

* Fix testmonitor summary grouping, pagination, and remove dead code (#55)

* Initial plan

* Address PR review comments: fix grouping, pagination, and unused code

Co-authored-by: fredvisser <1458528+fredvisser@users.noreply.github.com>

* Remove redundant parentheses and format code

Co-authored-by: fredvisser <1458528+fredvisser@users.noreply.github.com>

* add checks for excessive results

---------

Co-authored-by: copilot-swe-agent[bot] <198982749+Copilot@users.noreply.github.com> Co-authored-by:
  fredvisser <1458528+fredvisser@users.noreply.github.com>

* Add defensive status handling and truncation warnings to testmonitor summaries (#58)

* Initial plan

* Fix testmonitor status handling, extract group field mapping, add truncation warnings

Co-authored-by: fredvisser <1458528+fredvisser@users.noreply.github.com>

---------

Co-authored-by: copilot-swe-agent[bot] <198982749+Copilot@users.noreply.github.com> Co-authored-by:
  fredvisser <1458528+fredvisser@users.noreply.github.com>

---------

Co-authored-by: Copilot <198982749+Copilot@users.noreply.github.com>


## v0.29.0 (2026-02-10)

### Chores

- **release**: 0.29.0
  ([`44d5632`](https://github.com/ni-kismet/systemlink-cli/commit/44d563215cc62cd8e4cb3fbc4518c7123e16aeb8))

### Features

- Add readonly mode protection for mutation operations
  ([#56](https://github.com/ni-kismet/systemlink-cli/pull/56),
  [`48d6b0f`](https://github.com/ni-kismet/systemlink-cli/commit/48d6b0f9091514053b08a692dee9f894c6d8120a))

* feat: readonly mode

* Refine readonly mode documentation and remove interactive prompt (#57)

* Initial plan

* Address PR review comments on readonly mode documentation and testing

- Updated README.md to say "blocks all mutation operations" instead of "disables all delete/edit
  commands" - Removed interactive readonly prompt from config_click.py to avoid breaking
  non-interactive usage - Updated --readonly help text in main.py and config_click.py to list all
  blocked operations (create, update, delete, import, upload, publish, disable) - Updated utils.py
  error message to list all blocked verbs - Added assertions to
  test_readonly_mode_error_message_content to validate error message content

Co-authored-by: fredvisser <1458528+fredvisser@users.noreply.github.com>

---------

Co-authored-by: copilot-swe-agent[bot] <198982749+Copilot@users.noreply.github.com> Co-authored-by:
  fredvisser <1458528+fredvisser@users.noreply.github.com>

* cleaned up config commands

---------

Co-authored-by: Copilot <198982749+Copilot@users.noreply.github.com>


## v0.28.0 (2026-02-06)

### Chores

- **release**: 0.28.0
  ([`466c1b7`](https://github.com/ni-kismet/systemlink-cli/commit/466c1b7ee852e82d37c1851b224a477ca20a27f0))

### Features

- Add Test Monitor commands with product and result listing
  ([#52](https://github.com/ni-kismet/systemlink-cli/pull/52),
  [`bc61b5a`](https://github.com/ni-kismet/systemlink-cli/commit/bc61b5ad59c30f80c0ff7d678fbd34f8eb710dc2))

* feat: Add Test Monitor commands with product and result listing

- Add testmonitor CLI module with product list and result list commands - Implement interactive
  pagination for table output (25 items per page) - Support comprehensive filtering: name,
  part-number, family, workspace, custom filters - Support Dynamic LINQ filter expressions with
  substitution parameters - Support ordering by various fields with ascending/descending options -
  Implement result-specific filters: status, program-name, serial-number, operator, host-name,
  system-id - Support product filtering for test results queries - Format output as table (default)
  or JSON with proper workspace name resolution - Add 6 comprehensive unit tests with 83% coverage -
  Update README with usage examples and Dynamic LINQ documentation - Update DFF e2e tests to use new
  'customfield' command name

* Refactor Test Monitor commands: eliminate duplication and expand test coverage (#53)

* Initial plan

* refactor: Fix duplicate workspace_map fetch and extract pagination helper

- Fixed duplicate workspace_map fetching in list_products - Extracted interactive pagination logic
  into reusable _handle_interactive_pagination helper - Added explanatory comments to empty except
  clauses

Co-authored-by: fredvisser <1458528+fredvisser@users.noreply.github.com>

* test: Add comprehensive unit test coverage for testmonitor commands

- Add empty results scenario tests for products and results - Add order-by functionality tests - Add
  descending/ascending parameter tests - Add product-filter with product-substitution test - Add
  error handling scenario tests - Coverage increased from 85% to 91%

Co-authored-by: fredvisser <1458528+fredvisser@users.noreply.github.com>

---------

Co-authored-by: copilot-swe-agent[bot] <198982749+Copilot@users.noreply.github.com> Co-authored-by:
  fredvisser <1458528+fredvisser@users.noreply.github.com>

---------

Co-authored-by: Copilot <198982749+Copilot@users.noreply.github.com>


## v0.27.1 (2026-01-30)

### Bug Fixes

- Windows permissions test failure
  ([`9e3bfe9`](https://github.com/ni-kismet/systemlink-cli/commit/9e3bfe908d26203daa3f8d21619cde69817aff6d))

### Chores

- **release**: 0.27.1
  ([`4f6f161`](https://github.com/ni-kismet/systemlink-cli/commit/4f6f161685f63b59b4a6246eaaf1fdc6db649a87))


## v0.27.0 (2026-01-29)

### Chores

- **release**: 0.27.0
  ([`344ae3c`](https://github.com/ni-kismet/systemlink-cli/commit/344ae3caf3aacb5f8d1dc8a1316eef63b95105fc))

### Features

- Implement profile-based configuration management
  ([#51](https://github.com/ni-kismet/systemlink-cli/pull/51),
  [`fa1eab7`](https://github.com/ni-kismet/systemlink-cli/commit/fa1eab75b95f6312f1f19287d97b44ebe786a1d8))

* feat: implement profile-based configuration management

- Add profiles.py module for managing multiple named profiles - Add config CLI commands for profile
  management (list, view, use, delete, migrate) - Update login/logout commands to support --profile
  flag - Add global --profile flag to all commands - Update utils.py functions to check profiles
  before keyring - Fix platform.py get_platform_info() to use profile-aware functions - Update info
  command to display active profile information - Add comprehensive unit tests (22 for profiles, 12
  for config commands) - Update README with profile usage documentation - Maintain backwards
  compatibility with keyring-based auth

Implements kubectl-style multi-profile configuration system with AWS CLI naming conventions.

* fix: address PR review feedback

- Fix URL/workspace truncation with proper ellipsis in list-profiles - Add SYSTEMLINK_WEB_URL to
  environment variables documentation - Mask API keys in 'config view --format json' output (add
  --show-secrets flag) - Fix config path truncation to avoid double pipe character - Remove
  redundant platform variable assignment - Add explanatory comments to all bare except clauses -
  Improve security by preventing accidental API key exposure

Resolves all 15 review comments from copilot-pull-request-reviewer

* Fix PR review feedback round 2: type safety and UX consistency

- Fix type compatibility in list-profiles: convert Profile objects to Dict[str, Any] for
  output_formatted_list - Update return type annotation from 'list' to 'List[str]' for consistency -
  Add --take/-t option to list-profiles command for UX consistency (default=25) - Update add_profile
  docstring to clarify first profile becomes current even with set_current=False - Replace broad
  'except Exception:' with specific exceptions (FileNotFoundError, json.JSONDecodeError, KeyError,
  AttributeError) in profile loading functions

All tests pass (401/401). mypy and linting pass.

* lint fix

* Add migration prompt to login command

- Detect existing keyring credentials when no profiles exist - Prompt user to migrate credentials
  during first login - Offer interactive migration with option to delete keyring entries - Add 2 new
  unit tests for migration prompt scenarios - Update test_login_with_flags to mock keyring (prevent
  false positives)

Addresses minor observation from PR review: 'Consider adding a prompt on first slcli login if
  keyring credentials exist, suggesting migration.'

All 403 unit tests pass. Linting and type checking pass.

* automatically migrate

* lint fix


## v0.26.1 (2026-01-29)

### Bug Fixes

- Update to macos-15-intel runner
  ([`9352a4f`](https://github.com/ni-kismet/systemlink-cli/commit/9352a4f4240e4f9771bb07e1e4a22f8172cbe947))

### Chores

- **release**: 0.26.1
  ([`12bbae3`](https://github.com/ni-kismet/systemlink-cli/commit/12bbae3f8a2f59b6cf1b9c6bd2876445071ab694))


## v0.26.0 (2026-01-29)

### Chores

- **release**: 0.26.0
  ([`50db120`](https://github.com/ni-kismet/systemlink-cli/commit/50db12068b0652695ee1c561737183bb7449af4a))

### Features

- Add legacy mac support ([#50](https://github.com/ni-kismet/systemlink-cli/pull/50),
  [`c5eb9fd`](https://github.com/ni-kismet/systemlink-cli/commit/c5eb9fd12add4fb4bcfa61e67e252f6ca3657fcb))

* feat: add legacy mac support

* review feedback


## v0.25.0 (2026-01-27)

### Chores

- **release**: 0.25.0
  ([`2b40398`](https://github.com/ni-kismet/systemlink-cli/commit/2b403982604293a2b3f0b1871b30bfed539851ed))

### Features

- Simplify DFF editor and add edit functionality
  ([#48](https://github.com/ni-kismet/systemlink-cli/pull/48),
  [`5fbcaac`](https://github.com/ni-kismet/systemlink-cli/commit/5fbcaac9035e2ac11fddb8bc1501b87d2bcb6b84))

* feat: dff editor no longer copies files. Add edit dialog support

* fix: resolve PR review feedback

- Write config to temp directory instead of read-only install location - Remove unused initialFile
  config parameter (not consumed by frontend) - Remove config edit button since edit-config is not
  implemented - All tests passing, linting and type checking clean

* fix: resolve remaining PR review feedback

- Use TemporaryDirectory for config file cleanup - Serve slcli-config.json from temp directory via
  dedicated GET handler - Replace HTML innerHTML with safe DOM API calls in showEditDialog - Add
  aria-labels and title attributes to edit buttons for accessibility - Fix configIdx bug: use stored
  value instead of always using config[0] - All tests passing, linting and type checking clean

* lint fix

* lint fix


## v0.24.3 (2026-01-21)

### Bug Fixes

- Powershell completion script
  ([`772efd5`](https://github.com/ni-kismet/systemlink-cli/commit/772efd508f344290563bdbcff0d3648ec5a56d9d))

### Chores

- **release**: 0.24.3
  ([`bbe496e`](https://github.com/ni-kismet/systemlink-cli/commit/bbe496ed5a0b57e07fc1bf0faeb5ef8e0d8941ce))


## v0.24.2 (2026-01-09)

### Bug Fixes

- Move editorSecret to global scope to fix reference error in dff editor
  ([`cdcbb12`](https://github.com/ni-kismet/systemlink-cli/commit/cdcbb1276a446b3c68d6e516f53eec7c93bf7b2e))

### Chores

- **release**: 0.24.2
  ([`4b704b5`](https://github.com/ni-kismet/systemlink-cli/commit/4b704b50ddd02a9f2e4db71d55e6ae1e8bb3fb68))


## v0.24.1 (2026-01-09)

### Bug Fixes

- Dff editor installer fix ([#47](https://github.com/ni-kismet/systemlink-cli/pull/47),
  [`600fd08`](https://github.com/ni-kismet/systemlink-cli/commit/600fd08dd45f33ad3b06f0ff814a36f5c902fe39))

### Chores

- **release**: 0.24.1
  ([`0e1aed8`](https://github.com/ni-kismet/systemlink-cli/commit/0e1aed8f29230f81cb6267183cb5ff12351e55b9))


## v0.24.0 (2026-01-09)

### Chores

- **release**: 0.24.0
  ([`e9c01b1`](https://github.com/ni-kismet/systemlink-cli/commit/e9c01b157a91825c989796f260a86a315c935137))

- **deps**: Bump urllib3 from 2.6.0 to 2.6.3
  ([#46](https://github.com/ni-kismet/systemlink-cli/pull/46),
  [`9e24760`](https://github.com/ni-kismet/systemlink-cli/commit/9e24760a61143711e7842f3c52d585ab18d68776))

Bumps [urllib3](https://github.com/urllib3/urllib3) from 2.6.0 to 2.6.3. - [Release
  notes](https://github.com/urllib3/urllib3/releases) -
  [Changelog](https://github.com/urllib3/urllib3/blob/main/CHANGES.rst) -
  [Commits](https://github.com/urllib3/urllib3/compare/2.6.0...2.6.3)

--- updated-dependencies: - dependency-name: urllib3 dependency-version: 2.6.3 dependency-type:
  indirect ...

Signed-off-by: dependabot[bot] <support@github.com> Co-authored-by: dependabot[bot]
  <49699333+dependabot[bot]@users.noreply.github.com>

### Features

- Add role by name
  ([`63a1432`](https://github.com/ni-kismet/systemlink-cli/commit/63a1432d18fd091701f8bd651d7716f1a70716fc))


## v0.23.0 (2026-01-07)

### Chores

- **release**: 0.23.0
  ([`a0ec69a`](https://github.com/ni-kismet/systemlink-cli/commit/a0ec69af423ce299a260b248bb09c2ab33b74b7b))

### Features

- Add auth policy management commands + docs
  ([#43](https://github.com/ni-kismet/systemlink-cli/pull/43),
  [`018379d`](https://github.com/ni-kismet/systemlink-cli/commit/018379d08f100589fcfae6704257da8bf6f897f5))

* feat: add policy management commands

* docs: document auth policy management commands and examples

* feat: support workspace name/ID in --workspace-policies option

- Add workspace name resolution using resolve_workspace_id() - Update help text to clarify both name
  and ID are supported - Improve validation with better error messages - Update README examples to
  show workspace name usage - All tests passing (44 user tests)

* fix: Address PR review comments - DRY workspace policy parsing, fix test mocking, add error
  coverage (#44)

* Initial plan

* fix: Address PR review comments - extract helper, fix tests, add error coverage

Co-authored-by: fredvisser <1458528+fredvisser@users.noreply.github.com>

---------

Co-authored-by: copilot-swe-agent[bot] <198982749+Copilot@users.noreply.github.com> Co-authored-by:
  fredvisser <1458528+fredvisser@users.noreply.github.com>

---------

Co-authored-by: Copilot <198982749+Copilot@users.noreply.github.com>


## v0.22.2 (2026-01-06)

### Bug Fixes

- Lowercase boolean tags
  ([`460808b`](https://github.com/ni-kismet/systemlink-cli/commit/460808b755568a5ca5dc6496dba7c42a62b5994f))

### Chores

- **release**: 0.22.2
  ([`5038e2b`](https://github.com/ni-kismet/systemlink-cli/commit/5038e2bf0875b1b63627f8c6b9c2c5bbe7d709ec))


## v0.22.1 (2026-01-06)

### Bug Fixes

- Tag set-value for dates and uint64
  ([`2936df8`](https://github.com/ni-kismet/systemlink-cli/commit/2936df839fbf107b6443cce65a41749964da6fac))

### Chores

- **release**: 0.22.1
  ([`83bacca`](https://github.com/ni-kismet/systemlink-cli/commit/83bacca70842af0d44b0d17a93cecde020fbc4da))


## v0.22.0 (2026-01-06)

### Chores

- **release**: 0.22.0
  ([`8915234`](https://github.com/ni-kismet/systemlink-cli/commit/89152344a7da1035695741a707b22055083a5414))

### Features

- Add tag commands ([#41](https://github.com/ni-kismet/systemlink-cli/pull/41),
  [`38d015f`](https://github.com/ni-kismet/systemlink-cli/commit/38d015f3032e7fa6551bb6a89027eded5f0f345e))

* feat: add tag management commands


## v0.21.0 (2026-01-06)

### Chores

- **release**: 0.21.0
  ([`763a652`](https://github.com/ni-kismet/systemlink-cli/commit/763a6529e43bfca61650979633f29e2e437c1430))

### Features

- Add spec compliance notebook example ([#40](https://github.com/ni-kismet/systemlink-cli/pull/40),
  [`261621c`](https://github.com/ni-kismet/systemlink-cli/commit/261621c3a9131637440243610609cd43ff092edf))

* Add spec-compliance-notebooks example with notebook publishing support

- Create new example 'spec-compliance-notebooks' that publishes three Jupyter notebooks (Spec
  Compliance Calculation, Spec Analysis & Compliance Calculation, Specfile Extraction) to SystemLink
  with File Analysis interface - Move notebooks from Jupyter/ to
  spec-compliance-notebooks/notebooks/ - Enhance example_provisioner._create_file() to support
  notebook creation via file_path and notebook_interface properties - Add
  _create_notebook_from_file() helper to load .ipynb files from example directory and create
  notebooks with interface assignment - Update example_loader and schema to support 'file' resource
  type for notebooks - All unit tests pass; no regressions

* feat: add spec notebook example

* review feedback


## v0.20.1 (2025-12-30)

### Bug Fixes

- Include examples in PyInstaller build ([#39](https://github.com/ni-kismet/systemlink-cli/pull/39),
  [`92ab074`](https://github.com/ni-kismet/systemlink-cli/commit/92ab0747e0d3a4ecf81e96010d02b3ff00b32883))

### Chores

- **release**: 0.20.1
  ([`11dfdd8`](https://github.com/ni-kismet/systemlink-cli/commit/11dfdd8de47deb007a1917e8b9e8592d460448e7))


## v0.20.0 (2025-12-19)

### Chores

- **release**: 0.20.0
  ([`15f37ee`](https://github.com/ni-kismet/systemlink-cli/commit/15f37eed99c0c7b55518179ad96096e72b563930))

### Features

- Add example CLI workflow, schemas, and review guidance
  ([#38](https://github.com/ni-kismet/systemlink-cli/pull/38),
  [`cfdd750`](https://github.com/ni-kismet/systemlink-cli/commit/cfdd75000c545578bf537d036f101a87075d1000))

* Phase 1: Example configuration system - loader, CLI, and demo config

* Add support for new resource types: workflow, work_item, work_order, test_result, data_table,
  file. Create comprehensive demo-complete-workflow example showing full resource hierarchy (Tier
  0-3)

* doc cleanup and initial reviews

* prompt updates

* lint

* remove openapi schema

* readme and example list changes

* fix: Add missing get_base_url mocks and fix mypy type errors in tests

* fix: Add explanatory comments to bare except clauses in example_provisioner.py

- Added comments explaining why exceptions are silently handled in query/getter methods - These
  methods fail gracefully (returning None/empty list) when APIs are unavailable - Addresses Copilot
  PR review comments on 8 bare except clauses across getter methods


## v0.19.1 (2025-12-16)

### Bug Fixes

- Make file delete command consistent with other delete subcommands
  ([#36](https://github.com/ni-kismet/systemlink-cli/pull/36),
  [`f3c765d`](https://github.com/ni-kismet/systemlink-cli/commit/f3c765d499e714f4c4e346bf554367f912c91909))

- Change 'file delete' from positional argument to --id/-i flag - All delete subcommands now use
  consistent --id/-i flag pattern - Update tests to use new flag-based syntax - Update README
  documentation with new command syntax - All tests passing (34 file tests + linting + type
  checking)

### Chores

- **release**: 0.19.1
  ([`e67b303`](https://github.com/ni-kismet/systemlink-cli/commit/e67b3037347f69ecfc51f6abb48734f4a146d832))


## v0.19.0 (2025-12-16)

### Chores

- **release**: 0.19.0
  ([`99391c5`](https://github.com/ni-kismet/systemlink-cli/commit/99391c5bf0f88bf68495a783e5a9dad22466fd0d))

### Features

- Improve workspace list command with pagination and filtering
  ([`1524f82`](https://github.com/ni-kismet/systemlink-cli/commit/1524f8236eec16369c7312768c6f1ee423e740cc))

- Add _fetch_all_workspaces() helper with proper pagination using take=100 and skip - API's max take
  parameter is 100, use skip and totalCount for multi-page retrieval - Add --filter flag for
  case-insensitive substring matching on workspace names - Update disable_workspace and
  get_workspace to use pagination helper - Update _get_workspace_map to use the helper for
  consistency - Documentation updated with new filtering examples

Changes: - slcli/workspace_click.py: Added pagination helper and --filter option - README.md:
  Updated workspace list command examples with new features

Testing: - All 266 unit tests passing - mypy type checking clean - linting clean

### Testing

- Add comprehensive tests for workspace pagination and filtering
  ([`68adf16`](https://github.com/ni-kismet/systemlink-cli/commit/68adf16ea7956feda02f7359aca49816dbb42bc1))

- test_list_workspaces_with_filter: Test --filter flag with substring matching -
  test_list_workspaces_filter_json: Test --filter with JSON output format -
  test_list_workspaces_pagination: Test pagination with skip/totalCount handling -
  test_list_workspaces_filter_case_insensitive: Test case-insensitive filtering

All tests pass (270 total, +4 new tests) mypy: clean linting: clean


## v0.18.0 (2025-12-15)

### Chores

- **release**: 0.18.0
  ([`7a3a971`](https://github.com/ni-kismet/systemlink-cli/commit/7a3a971d6af6461caeeb4d829b7cb18ccf93a4eb))

### Features

- Resolve PR review comments for notebook interface support
  ([`94b39bd`](https://github.com/ni-kismet/systemlink-cli/commit/94b39bd032438a0bbb33f9566f251c7e740ffa01))

- Add interface validation in update command before adding to metadata - Validate interface early in
  create command to fail fast on invalid input - Simplify properties dict creation in list to avoid
  empty dicts - All tests passing (266 passed), mypy clean, lint clean

- Notebook interface support
  ([`f3938c8`](https://github.com/ni-kismet/systemlink-cli/commit/f3938c8a9daf6d7a1c6f8948a09e789644758538))


## v0.17.0 (2025-12-15)

### Chores

- **release**: 0.17.0
  ([`3f2694f`](https://github.com/ni-kismet/systemlink-cli/commit/3f2694fc53c6f5801d1affea1584d3a7737f5e98))

- Refresh CLI help text
  ([`aa9d8f3`](https://github.com/ni-kismet/systemlink-cli/commit/aa9d8f386d95e07ee2b4ddc6dfb07b77ac0295f6))

### Documentation

- **e2e**: Clarify statefulness patterns and parallel safety verification
  ([`de832b3`](https://github.com/ni-kismet/systemlink-cli/commit/de832b342b0c9dc39a0726342f317c9009307698))

- Add parallel e2e test execution guidance with pytest-xdist
  ([`b4d077a`](https://github.com/ni-kismet/systemlink-cli/commit/b4d077a817893acea64888bd7a5d3310c097d576))

- Comprehensive CLI consistency analysis and improvement proposals
  ([`95bafbb`](https://github.com/ni-kismet/systemlink-cli/commit/95bafbb240f10e4664ed690dc4e212a9198d698e))

- Analyzed all commands for consistency in flags, naming, and patterns - Identified 7 key areas with
  specific inconsistencies - Proposed prioritized recommendations with rationale - Outlined 3-phase
  implementation strategy (non-breaking, breaking, docs)

- Update README to match refreshed CLI help text
  ([`8c69cd1`](https://github.com/ni-kismet/systemlink-cli/commit/8c69cd17b399e1f55b92d4bc6c47d38fd14eaaa2))

### Features

- **cli**: Add template/workflow get; support name for export; unify workspace flags; remove -f from
  --file; update notebook help; README updates
  ([`4729569`](https://github.com/ni-kismet/systemlink-cli/commit/4729569b6b5d7648cc4fed40480ac58ea048251c))

### Testing

- Add unit coverage for main auth/info, templates/workflows get/init, notebook update/sync, file
  watch guard, webapp open; fix webapp open test; format + lint
  ([`927892c`](https://github.com/ni-kismet/systemlink-cli/commit/927892c5c1ca107f0fb24d903aec95090f99f272))

- **e2e**: Update workspace e2e for unified --workspace; docs: README for get/export and flags;
  chore: dev install pytest-xdist
  ([`4b75ecb`](https://github.com/ni-kismet/systemlink-cli/commit/4b75ecb6d7cebc3c29bf9e188656a7c7e010eede))


## v0.16.1 (2025-12-13)

### Bug Fixes

- Merge pull request #31 from ni-kismet/fix/feed-package-issues
  ([`b191d93`](https://github.com/ni-kismet/systemlink-cli/commit/b191d93fa9a1aca9393aeb25b1da1c1b40307f30))

Fix feed package upload issues and add E2E tests

### Chores

- **release**: 0.16.1
  ([`74b022a`](https://github.com/ni-kismet/systemlink-cli/commit/74b022aa615bdda5d5efdec108e21545ba161735))


## v0.16.0 (2025-12-12)

### Chores

- **release**: 0.16.0
  ([`81ff4e7`](https://github.com/ni-kismet/systemlink-cli/commit/81ff4e734cec511eb32c546d137565dbee8ad7cb))

### Features

- Mvp feed support
  ([`194cf91`](https://github.com/ni-kismet/systemlink-cli/commit/194cf91f268926a8f47f3ba59ed2242982a0546c))


## v0.15.0 (2025-12-12)

### Bug Fixes

- Address remaining PR review comments
  ([`4cadd1e`](https://github.com/ni-kismet/systemlink-cli/commit/4cadd1e6f3c18eb061e413cf8f8074c73800f13a))

- Fix SLE/SLS URL detection inconsistency in conftest.py - Extract _is_sle_url() helper using same
  patterns as platform.py - Only specific URL patterns (api.systemlink.io,
  *-api.lifecyclesolutions.ni.com) are classified as SLE, matching production detection logic

- Improve info command table formatting - Add detailed comment explaining why table_utils is not
  used (designed for list-style output, not key-value display) - Extract truncate() helper function
  for cleaner code - Use variables for magic numbers (max_value_width, content_width)

- Improve platform detection reliability and address PR feedback
  ([`69c0dc8`](https://github.com/ni-kismet/systemlink-cli/commit/69c0dc89b581dfdcdc3bc29a00d8a06210dd3dc4))

- Add SYSTEMLINK_PLATFORM env var for explicit platform specification - Update detection priority:
  explicit env var > keyring config > URL fallback - Add explicit platform field to e2e config
  template and CLI runner - Add explanatory comment for bare except clause in _get_keyring_config -
  Fix return type annotations (Optional[str]) in test_info_command.py - Update _make_cli_runner to
  pass SYSTEMLINK_PLATFORM when specified

This makes platform detection more reliable by preferring explicit specification over URL pattern
  matching, which is brittle since both SLE and SLS can be installed on arbitrary servers/DNS names.

- Exclude e2e tests from default pytest run
  ([`1e50650`](https://github.com/ni-kismet/systemlink-cli/commit/1e50650cef7362b0483ce14d23d63e718e99bc5f))

Configure pytest to only run unit tests by default: - Add --ignore=tests/e2e to addopts - Set
  testpaths to tests/unit - Add missing pytest markers (sls, sle, file)

E2E tests can still be run explicitly with: poetry run pytest tests/e2e/

- E2e tests for dual SLE/SLS configuration
  ([`8b2289a`](https://github.com/ni-kismet/systemlink-cli/commit/8b2289a33d4f0d2a410ea8ea2de637dea9d7d762))

- Fix credential lookup order: env vars now checked before keyring - Add dynamic platform detection
  from URL for runtime overrides - Fix URL patterns to correctly distinguish SLE cloud from SLS
  on-prem - Fix e2e test fixtures to use correct env var (SYSTEMLINK_API_URL) - Update tests to use
  configured_workspace fixture - Add confirmation input for notebook delete commands in tests -
  Update unit tests for new URL pattern detection

- Address PR review comments and merge with main
  ([`c0b2873`](https://github.com/ni-kismet/systemlink-cli/commit/c0b2873104629205cf85314e320755e7a5646774))

- Remove duplicate is_sls variable in notebook_click.py start command - Fix return type annotation
  in test_info_command.py (Optional[str]) - Add explanatory comment for bare except clause in
  platform.py - Merge with main branch (resolve conflict in conftest.py markers)

### Chores

- **release**: 0.15.0
  ([`0b397b4`](https://github.com/ni-kismet/systemlink-cli/commit/0b397b401e7ad8d315bc579851c0daebbf2e8214))

### Refactoring

- Address remaining PR review feedback
  ([`c4a7b3e`](https://github.com/ni-kismet/systemlink-cli/commit/c4a7b3e7b0d67c8829f227f2cc353429dccacdc0))

- Move 'os' import to module level in platform.py - Rename 'maybe' variable to 'config_url' in
  utils.py for clarity - Update URL encoding comments for accuracy (safe='') - Fix trailing space in
  error message - Remove duplicate API comments in notebook_click.py - Update SLE comment to 'cloud
  and hosted' for accuracy - Extract _build_create_execution_payload helper function - Extract
  _parse_execution_response helper function - Add explicit platform='SLE' to DFF test for clarity -
  Improve retry test assertions with exit code verification - Update configured_workspace fixture
  docstring for clarity


## v0.14.0 (2025-12-10)

### Bug Fixes

- Address PR review feedback
  ([`bbc50ec`](https://github.com/ni-kismet/systemlink-cli/commit/bbc50ec483cb2c1a160b6a6835cd271f63fadaa5))

- Fix --name/--properties priority: --name flag now takes precedence - Add test for --name +
  --properties combination - Update watchdog version constraint to ^6.0.0 - Fix README query filter
  syntax to use search-files format - Fix README --order-by example to use separate flags - Add
  --filter example to file list documentation - Add test for upload nonexistent file error handling
  - Handle duplicate filenames in move-to directory - Add comments to empty except clauses in E2E
  tests

### Chores

- **release**: 0.14.0
  ([`44eb88f`](https://github.com/ni-kismet/systemlink-cli/commit/44eb88f581bacb4c24ebfe4da84c12ea8e936ee7))

- **deps**: Bump urllib3 from 2.5.0 to 2.6.0
  ([`e055ea3`](https://github.com/ni-kismet/systemlink-cli/commit/e055ea329f5f2e8cbb266752bae35cdeb57ace71))

Bumps [urllib3](https://github.com/urllib3/urllib3) from 2.5.0 to 2.6.0. - [Release
  notes](https://github.com/urllib3/urllib3/releases) -
  [Changelog](https://github.com/urllib3/urllib3/blob/main/CHANGES.rst) -
  [Commits](https://github.com/urllib3/urllib3/compare/2.5.0...2.6.0)

--- updated-dependencies: - dependency-name: urllib3 dependency-version: 2.6.0 dependency-type:
  indirect ...

Signed-off-by: dependabot[bot] <support@github.com>

### Features

- Add file management commands
  ([`9e9f6b4`](https://github.com/ni-kismet/systemlink-cli/commit/9e9f6b474a22af26c8744d13015b9801eab36efd))

Add comprehensive file management CLI commands for SystemLink File Service:

Commands: - file list: List files with filtering by workspace, name, extension - file get: Get
  detailed metadata for a single file - file upload: Upload files with optional workspace and
  properties - file download: Download files with force overwrite option - file delete: Delete files
  with confirmation prompt - file query: Query files with search expressions - file update-metadata:
  Update file name and properties - file watch: Watch folder and auto-upload new files (requires
  watchdog)

Features: - Uses performant /search-files endpoint instead of /query-files-linq - Supports workspace
  filtering by name or ID (resolves names to IDs) - Full UUID display in table output (36 chars) -
  Dot file filtering in watch command (ignores .DS_Store etc) - Debounce support in watch command to
  handle file write completion - Move-to or delete-after-upload options in watch command

Tests: - 31 unit tests covering all file commands - 12 E2E tests against dev tier

Dependencies: - watchdog ~=6.0.0 (optional, for watch command)

- **notebook**: Add SLS support for notebook commands and fix e2e test fixtures
  ([`1a50ced`](https://github.com/ni-kismet/systemlink-cli/commit/1a50cedc5181111bd7e48279354a3ccf1f6db4a1))

- Add platform-aware notebook management APIs (SLS uses path-based endpoints) - Add platform-aware
  notebook execution APIs (SLS uses ninbexec/v2) - Fix URL encoding for SLS notebook paths (encode
  all characters including /) - Handle SLS response formats (list vs wrapped object) - Add SLS
  guards for unsupported operations (create, update, delete, retry) - Update e2e config to support
  both SLE and SLS servers simultaneously - Add platform-specific CLI runners and fixtures for e2e
  tests - Fix DFF tests to mock keyring with SLE platform for feature gating - Update
  test_utils.patch_keyring to return SLE platform by default

- Add platform detection and feature gating for SLE/SLS
  ([`3bf8c7c`](https://github.com/ni-kismet/systemlink-cli/commit/3bf8c7c573c9c9daaf766a3b0587b3a404f344f6))

Implements Issue #25 Phase 1 & 2:

## Platform Detection - Auto-detect platform during `slcli login` by probing /niworkorder endpoint -
  URL pattern matching as fallback (*.systemlink.io -> SLE) - Store platform in keyring config

## New Commands - `slcli info`: Shows current config, platform, and feature availability - Supports
  --format table|json

## Feature Gating - Gate SLE-only commands: dff, template, workflow, function - Graceful error
  messages for unavailable features on SLS - Commands still show in --help (not hidden)

## New Module: slcli/platform.py - Platform constants: PLATFORM_SLE, PLATFORM_SLS, PLATFORM_UNKNOWN
  - detect_platform(): Probes endpoints to identify platform - get_platform(): Get stored platform
  from keyring - has_feature(): Check feature availability - require_feature(): Exit gracefully if
  feature unavailable - get_platform_info(): Get full platform details for info command

## Tests - 32 new unit tests for platform detection and feature gating - 100% coverage on
  platform.py module - All 166 tests passing

### Refactoring

- Align CLI commands with best practices
  ([`db257af`](https://github.com/ni-kismet/systemlink-cli/commit/db257af570fce54c38280e295a63286d0f80a3b4))

- Add confirmation prompts to delete commands (notebook, templates, workflows, webapp) - Replace
  raise click.ClickException with sys.exit(ExitCodes.*) for proper exit codes - Hide function
  command from top-level help (still accessible) - Fix -fmt/-f conflict in function execute commands
  (remove -f from format to avoid conflict with --function-id) - Add ExitCodes import to
  workflows_click.py - Update tests to handle confirmation prompts and correct exit codes


## v0.13.0 (2025-12-09)

### Chores

- **release**: 0.13.0
  ([`e162785`](https://github.com/ni-kismet/systemlink-cli/commit/e162785d6763d7bfbe2e8fb857ac6fce55aba195))

### Features

- **user**: Add service account support
  ([`3c9602e`](https://github.com/ni-kismet/systemlink-cli/commit/3c9602e1362df176fcda9c6a9bae948ac733d738))

Add support for service accounts (type: service) to user management commands.

## Changes

### user create - Add --type option (user/service) with interactive prompt - Add --login and --phone
  options for regular users - Service accounts default lastName to 'ServiceAccount' - Validate that
  service accounts cannot have email/phone/niuaId/login

### user list - Add --type filter (all/user/service) to filter by account type - Add ID column to
  table output - Add Type column showing 'User' or 'Service' - Update --filter to search across
  firstName, lastName, and email

### user get - Show 'Service Account Details:' header for service accounts - Display account type in
  output

### user update - Validate that service accounts cannot be updated with email/phone/niuaId/login -
  Add --login, --phone, --niua-id options

## Testing - Add TestServiceAccounts class with 8 new tests - Update existing tests to include
  --type option - All 133 unit tests pass


## v0.12.2 (2025-10-06)

### Bug Fixes

- Add name filter to DFF list command
  ([`98bf939`](https://github.com/ni-kismet/systemlink-cli/commit/98bf939cd110a05c5acbb8784df4fdb3b413d97c))

### Chores

- **release**: 0.12.2
  ([`4149479`](https://github.com/ni-kismet/systemlink-cli/commit/4149479fabe1b8580807776483cd11ac3a24b040))


## v0.12.1 (2025-09-23)

### Bug Fixes

- Webapp list totals
  ([`382f7d8`](https://github.com/ni-kismet/systemlink-cli/commit/382f7d80e26f2ed9e114f3bda15a48d6140efa12))

### Chores

- **release**: 0.12.1
  ([`9d9e30b`](https://github.com/ni-kismet/systemlink-cli/commit/9d9e30bbddf5cbe0465c863c41789162ea6a0a01))


## v0.12.0 (2025-09-23)

### Chores

- **release**: 0.12.0
  ([`1587d87`](https://github.com/ni-kismet/systemlink-cli/commit/1587d8707066075c964bf91e23718e7f65c3d679))

### Features

- Add webapp commands
  ([`4c74f72`](https://github.com/ni-kismet/systemlink-cli/commit/4c74f72560a42e52c8c47391356fe28dd6674dbe))

Add webapp commands


## v0.11.3 (2025-09-22)

### Bug Fixes

- **e2e**: Remove duplicate pytest.fixture decorator
  ([`be9ed09`](https://github.com/ni-kismet/systemlink-cli/commit/be9ed094c3321302d3253c3c04c180f5ba607248))

### Chores

- **release**: 0.11.3
  ([`1857c3a`](https://github.com/ni-kismet/systemlink-cli/commit/1857c3a32d3d9e6e083369cc1a59748b1d177603))

- **types**: Add types-requests and types-tabulate to dev deps for mypy in CI
  ([`191b970`](https://github.com/ni-kismet/systemlink-cli/commit/191b9700a65df02088a999217ba660f2779937b5))

- **lint**: Fix import ordering and docstring/format issues
  ([`f432ef6`](https://github.com/ni-kismet/systemlink-cli/commit/f432ef6e216f59938cdd93e0408f5fcf779dd1c5))


## v0.11.2 (2025-09-10)

### Bug Fixes

- Substate workflow generation
  ([`8b162d4`](https://github.com/ni-kismet/systemlink-cli/commit/8b162d44c6e37e046990fb019b6956a74c2e1140))

### Chores

- **release**: 0.11.2
  ([`f38a9b9`](https://github.com/ni-kismet/systemlink-cli/commit/f38a9b9a91db4d0298269e1c6e78158937796765))


## v0.11.1 (2025-09-10)

### Bug Fixes

- Import error
  ([`7ff4ee2`](https://github.com/ni-kismet/systemlink-cli/commit/7ff4ee2a86aac5c093ea62ab2b465ebbb83d5161))

### Chores

- **release**: 0.11.1
  ([`b4cbe50`](https://github.com/ni-kismet/systemlink-cli/commit/b4cbe50b41fd60f396ec70f39d982ed18f2209ea))


## v0.11.0 (2025-09-09)

### Chores

- **release**: 0.11.0
  ([`e009a28`](https://github.com/ni-kismet/systemlink-cli/commit/e009a28ffeff6d55c0fb18f79f79b8e1f2b2023e))

### Features

- Merge pull request #16 from ni-kismet/users/fvisser/system-cert-store
  ([`e979420`](https://github.com/ni-kismet/systemlink-cli/commit/e979420407ae9ee4484fcf9019c89e30d5c8f6e3))

System trust store integration, diagnostics, and resilient injection


## v0.10.0 (2025-09-03)

### Chores

- **release**: 0.10.0
  ([`ad49d5d`](https://github.com/ni-kismet/systemlink-cli/commit/ad49d5d07f8aba574b96927a6ce0358c6e8486f9))

### Features

- Notebook execution commands
  ([`19562f1`](https://github.com/ni-kismet/systemlink-cli/commit/19562f154168cc2403f708057fb46daa6671f1ef))


## v0.9.0 (2025-09-02)

### Chores

- **release**: 0.9.0
  ([`446252f`](https://github.com/ni-kismet/systemlink-cli/commit/446252fac98d71dcec5baf67c83fb867b9362e9e))

### Features

- Merge pull request #13 from ni-kismet/users/fvisser/workflow-mermaid
  ([`8e56902`](https://github.com/ni-kismet/systemlink-cli/commit/8e56902f909075cdfff2d69c4453c741058406f4))

Add workflow preview command

- Flag consistency
  ([`92cd016`](https://github.com/ni-kismet/systemlink-cli/commit/92cd016cee143b8a6946e17b9f8ed7c08a880223))


## v0.8.0 (2025-08-22)

### Chores

- **release**: 0.8.0
  ([`b764195`](https://github.com/ni-kismet/systemlink-cli/commit/b76419509f3f7b32724dcd29ba6892bbf5d57b1d))

### Features

- Review feedback
  ([`31719bc`](https://github.com/ni-kismet/systemlink-cli/commit/31719bcf1498b5c65b10ab376fec0c411734c33e))


## v0.7.6 (2025-08-04)

### Bug Fixes

- Minor help strings
  ([`aa4b836`](https://github.com/ni-kismet/systemlink-cli/commit/aa4b8368c0f81fd06601098b3d9756e5f8bdf2f1))

### Chores

- **release**: 0.7.6
  ([`c65b127`](https://github.com/ni-kismet/systemlink-cli/commit/c65b12713e428b18032bd76f9f28e12ad88375b0))


## v0.7.5 (2025-08-04)

### Bug Fixes

- Ascii title card
  ([`f051059`](https://github.com/ni-kismet/systemlink-cli/commit/f0510594f4ca8a015829c8dc1eea743194526bc2))

### Chores

- **release**: 0.7.5
  ([`6dc5c02`](https://github.com/ni-kismet/systemlink-cli/commit/6dc5c02899c478e321cc7d764efe83051c639804))


## v0.7.4 (2025-07-31)

### Bug Fixes

- Completion script for older bash environments
  ([`d101c4c`](https://github.com/ni-kismet/systemlink-cli/commit/d101c4cc8ccf577470a2d0da80bc400bf1c1972d))

### Chores

- **release**: 0.7.4
  ([`18e99c8`](https://github.com/ni-kismet/systemlink-cli/commit/18e99c804def868fafc387a40f1ef16b8cafaa33))


## v0.7.3 (2025-07-30)

### Bug Fixes

- Pagination issues across different services
  ([`33bc357`](https://github.com/ni-kismet/systemlink-cli/commit/33bc3575f0471189229186f52dcf375fa4192f4f))

### Chores

- **release**: 0.7.3
  ([`9c5a61e`](https://github.com/ni-kismet/systemlink-cli/commit/9c5a61e513f4942609a28c1909ea986fa968e253))


## v0.7.2 (2025-07-30)

### Bug Fixes

- E2e testing and minor exposed issues
  ([`ad0b9c6`](https://github.com/ni-kismet/systemlink-cli/commit/ad0b9c608763e97dc026c02cdc0c3190bd01c150))

### Chores

- **release**: 0.7.2
  ([`d725647`](https://github.com/ni-kismet/systemlink-cli/commit/d72564774434e2b35ccc85c27ca22d7dc77781e2))


## v0.7.1 (2025-07-29)

### Bug Fixes

- Refactor changes
  ([`cd54fd5`](https://github.com/ni-kismet/systemlink-cli/commit/cd54fd5f2a7bb13f4bf38a82257b74f617c74e29))

### Chores

- **release**: 0.7.1
  ([`b2a3e79`](https://github.com/ni-kismet/systemlink-cli/commit/b2a3e79f385d85ccf6f2934313ddbd77c26e0d54))


## v0.7.0 (2025-07-29)

### Chores

- **release**: 0.7.0
  ([`fd79504`](https://github.com/ni-kismet/systemlink-cli/commit/fd79504248fe4fb099bd530d41a0585af920d2b9))

### Features

- Add dff commands
  ([`657f22c`](https://github.com/ni-kismet/systemlink-cli/commit/657f22cdb957828459e5e0602b8f32af665d37d9))


## v0.6.0 (2025-07-28)

### Chores

- **release**: 0.6.0
  ([`0ec4be0`](https://github.com/ni-kismet/systemlink-cli/commit/0ec4be00093e337537ae5cde36535aeec645c887))

### Features

- Add terminal completion support
  ([`63e450b`](https://github.com/ni-kismet/systemlink-cli/commit/63e450bef1bc53833648f4c0a87540afca12e04b))


## v0.5.0 (2025-07-28)

### Chores

- **release**: 0.5.0
  ([`0a32ec4`](https://github.com/ni-kismet/systemlink-cli/commit/0a32ec405a012db7144a7e7380006df1241f0145))

### Features

- Add user management
  ([`1b383cd`](https://github.com/ni-kismet/systemlink-cli/commit/1b383cdf9ef8f9492650c981c72a51650afaaccd))


## v0.4.2 (2025-07-25)

### Bug Fixes

- Token
  ([`1df6b3a`](https://github.com/ni-kismet/systemlink-cli/commit/1df6b3a5f03f3715ecb29ed4ed144eed94251f90))

### Chores

- **release**: 0.4.2
  ([`e168798`](https://github.com/ni-kismet/systemlink-cli/commit/e168798594f6b069aab39132055572e1ceb95bd8))


## v0.4.1 (2025-07-25)

### Bug Fixes

- Tweak semantic release
  ([`f36aba3`](https://github.com/ni-kismet/systemlink-cli/commit/f36aba31b3727b41fd9f67ab44a4993677a7a3f9))

### Chores

- **release**: 0.4.1
  ([`0722281`](https://github.com/ni-kismet/systemlink-cli/commit/0722281b1721d0519e65e80b7c1d3144a742e216))


## v0.4.0 (2025-07-25)

### Bug Fixes

- Semantic versioning
  ([`49d0b1e`](https://github.com/ni-kismet/systemlink-cli/commit/49d0b1efd5907fa0154fc54edf6a83a7e86f171c))

### Chores

- **release**: 0.4.0
  ([`daaec03`](https://github.com/ni-kismet/systemlink-cli/commit/daaec03249a91044d32f9858569098d0bc4d5f07))

### Features

- Adding semantic release for automated version updates
  ([`c9904a7`](https://github.com/ni-kismet/systemlink-cli/commit/c9904a7f4c101560502dc9dd6d2ebc0026e36c7b))


## v0.3.1 (2025-07-25)


## v0.3.0 (2025-07-25)


## v0.2.3 (2025-07-24)


## v0.2.2 (2025-07-24)


## v0.2.1 (2025-07-24)


## v0.2.0 (2025-07-23)


## v0.1.2 (2025-07-21)


## v0.1.1 (2025-07-21)


## v0.1.0 (2025-07-21)
