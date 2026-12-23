# Implement GitHub App installation transport

This ExecPlan (execution plan) is a living document. The sections `Constraints`,
`Tolerances (exception triggers)`, `Risks`, `Progress`,
`Surprises & discoveries`, `Decision log`, `Outcomes & retrospective`,
`Conformance basis`, and `Verification plan` must be kept up to date as work
proceeds.

Status: COMPLETE

Branch: `github-app-transport`

Roadmap item: none (implements `REQ-003`, `REQ-006`, `GAP-006`, `GAP-007`, and
`VER-006` from `docs/studio-remote-cache-design.md`, slices 2 and 6).

## Purpose / big picture

Ishiban is a local, single-workspace read-only observatory for Lody sessions
and their associated GitHub pull requests (PRs). Today, Ishiban queries GitHub
GraphQL by spawning a `gh api graphql --input -` child process in
`ishiban/github_transport.py`. That child inherits the operator's personal `gh`
user Open Authorization (OAuth) token, which draws from the operator's shared
personal GitHub Application Programming Interface (API) primary rate limit
(5,000 Representational State Transfer (REST) requests/hour and 5,000 GraphQL
points/hour pooled across every local CLI, editor extension, and agent acting
as that user). Expanding Ishiban to cache issues, comments, and roadmaps across
236 workspace-linked repositories under that personal token risks exhausting
the operator's personal quota and disrupting unrelated developer workflows.

This plan replaces `gh` user-token subprocesses with a reusable, bounded,
asynchronous Hypertext Transfer Protocol Secure (HTTPS) **GitHub App
installation transport** configured for the registered private GitHub App
`ishiban-observatory` (operator App ID `6169224`, Device Flow disabled). An
*installation access token* (`ghs_*`) is a one-hour server-to-server bearer
token minted by signing a short-lived RS256 App JSON Web Token (JWT) with the
App's local RSA Privacy-Enhanced Mail (PEM) private key and exchanging it at
`POST /app/installations/{installation_id}/access_tokens`. Unlike personal
access tokens or GitHub App user-to-server tokens (`ghu_*`), each installation
receives its own dedicated primary rate-limit pool (5,000 requests/hour and
5,000 GraphQL points/hour baseline per installation, scaling higher on larger
organizations) and strictly read-only repository permissions (`Metadata`,
`Issues`, `Contents`, and `Pull requests`).

After this plan is implemented, an operator configures `[github_app]` in
`$XDG_CONFIG_HOME/ishiban/config.toml` and stores the App's PEM private key at
mode `0o600` (default `$XDG_CONFIG_HOME/ishiban/github-app.pem`, or via
environment variable). Running `ishiban collect` and `ishiban serve` resolves
PR titles, default branches, and CodeRabbit review metadata through
`ishiban-observatory` installation tokens without touching `gh` or personal
user quota, while exposing reusable GraphQL, conditional REST (`ETag`), and
installation-discovery primitives for the upcoming `remote-cache.sqlite3`
studio slices. Existing collector-only journal ownership, partial-result
preservation, `--no-github` opt-out, and redacted fixed-category diagnostics
remain intact, extended with explicit `auth`, `not_installed`, `rate_limited`,
and `http` diagnostic categories coordinated across Architectural Decision
Record (ADR) 0011, `docs/developers-guide.md`, and
`tests/diagnostic_assertions.py`.

## Constraints

Hard invariants that must hold throughout implementation. Violation requires
stopping and escalating rather than working around the rule.

- **Read-only GitHub and Lody boundary:** Never add mutating GitHub API calls
  (issue/PR writes, comments, labels) or mutating Lody commands. Only read-only
  App permissions (`Metadata`, `Issues`, `Contents`, `Pull requests`) and
  installation token minting (`POST /app/installations/{id}/access_tokens`) are
  permitted.
- **No user-to-server or personal tokens:** Do not implement OAuth web flow,
  Device Flow (`ghu_*`), or `gh` CLI fallback transport. Device Flow is
  disabled on `ishiban-observatory` because user tokens share the personal rate
  limit.
- **Zero secrets in storage, config, or diagnostics:** The RSA PEM private key,
  signed RS256 App JWTs, and `ghs_*` installation access tokens must never be
  written to `observatory.sqlite3`, any SQLite sidecar, `config.toml`, browser
  payloads, exception messages, or logs. Fail closed if a local PEM file has
  permissions looser than `0o600` (any group or world permission bit set) or is
  a symlink to an overly permissive file.
- **No modifications to protected paths:** Do not modify
  `observatory.sqlite3` schema or Alembic migrations (`migrations/`), Lody
  observation/enrichment modules (`ishiban/lody.py`,
  `ishiban/stale_active_reconciler.py`, `ishiban/storage/`), frontend sources
  (`src/`), or historical completed ExecPlans
  (`docs/execplans/initial-spike.md`).
- **ADR 0011 diagnostic allowlist synchronization:** Every new warning category
  or message must be registered together in
  `docs/adrs/adr-0011-bounded-observability-for-lookups-and-recency.md` (dated
  amendment), `docs/developers-guide.md` Table 1, and
  `tests/diagnostic_assertions.py`. Diagnostics must contain fixed category
  tokens only and zero URLs, repository names, installation IDs, tokens, JWTs,
  or tracebacks.
- **Repository code and quality standards:** Keep every Python module under
  400 lines (`AGENTS.md` and Pylint `max-module-lines = 400`), 100% docstring
  coverage (`interrogate`), Python 3.14+ target, en-GB-oxendict comments and
  documentation, strict Ruff/Pylint/ty/Skylos/Vulture/Nose duplication gates,
  and all tests under top-level `tests/`.
- **Authorized dependencies:** Adding `httpx2>=2.18,<3` and `joserfc>=1.8,<2`
  to `[project.dependencies]` in `pyproject.toml` (plus `uv.lock` update) is
  authorized by `docs/studio-remote-cache-design.md` (`GAP-006`). Use Python
  3.14's standard-library `tomllib` for TOML parsing; no additional runtime or
  test HTTP server dependency is authorized without escalation.
- **No compatibility theatre:** Ishiban is pre-1.0 (`0.1.0`) with no external
  library consumers. Replace `gh` subprocess execution in
  `ishiban/github_transport.py` cleanly and update all internal callers and
  tests atomically rather than keeping dual `gh` + HTTPS implementations.
- **Approval gate:** Implementation begins only after the user explicitly
  approves this ExecPlan.

## Tolerances (exception triggers)

All size budgets below are measured against comparison base
`studio-remote-cache-design` (`43b99cd`), excluding this ExecPlan file
(`docs/execplans/github-app-transport.md`) and generated lockfile churn
(`uv.lock`) from line counts. Exact counting commands:

```bash
git diff --numstat 43b99cd..HEAD -- \
  ':!docs/execplans/github-app-transport.md' ':!uv.lock'
```

Category assignment uses whole-file classification by purpose:

- **Code:** `ishiban/**/*.py`, `tests/**/*.py`, `tests/**/*.feature`.
- **Configuration:** `pyproject.toml`, `typos.local.toml`, `typos.toml`
  (`uv.lock` excluded as a generated lockfile; counted in file count only if
  non-empty, excluded from configuration line budget).
- **Documentation:** `docs/**/*.md` excluding
  `docs/execplans/github-app-transport.md`.

Each category is enforced independently (deletions or headroom in one category
cannot offset another):

- **Files:** Initially 24 non-ExecPlan files (excluding `uv.lock`); raised by
  authorized operator budget exception on 2026-12-11 to cover 33 files (driven
  by 400-line module splits in `ishiban/github_app_http.py` and
  `ishiban/api_routes.py`, wheel manifest registration in
  `scripts/release_package_files.py`, and full migration of all `gh`-mocked
  test suites).
- **Code:** Initially 1,600 net lines (2,200 churn); raised by authorized
  operator budget exception on 2026-12-11 to a ceiling of **4,000 lines**
  (actual: `+3,217 / -407`, net `2,810`, churn `3,624`). See
  `Outcomes & retrospective` for the full spend breakdown and duplication/NIH
  controls.
- **Configuration:** If configuration changes exceed 40 net lines (excluding
  `uv.lock`), stop and escalate.
- **Documentation:** If documentation changes (excluding this ExecPlan) exceed
  350 net lines, stop and escalate.
- **Interface:** If a CLI option or public API change beyond adding
  `--config-directory` to `collect` and `serve`, the new GitHub App transport
  modules, and the coordinated ADR 0011 diagnostic categories is needed, stop
  and escalate.
- **Dependencies:** If any dependency beyond `httpx2>=2.18,<3` and
  `joserfc>=1.8,<2` (and their transitive wheels in `uv.lock`) is required,
  stop and escalate.
- **Architecture:** If implementing this plan requires changing
  `observatory.sqlite3`, adding an OS keyring C dependency, or adding a local
  OAuth callback server, stop and escalate.
- **Iterations:** If any focused test suite or quality gate still fails after
  3 remediation attempts, stop and escalate.
- **Time:** If any single milestone takes more than 2 hours of active work,
  stop and escalate.
- **Ambiguity:** If multiple valid interpretations of installation selection or
  unconfigured-startup behaviour conflict with existing CLI tests, stop and
  present options with trade-offs.

## Risks

- **Risk:** Operator's downloaded PEM file at
  `~/.config/ishiban/github-app.pem` currently has mode `0755` (observed during
  reconnaissance on 2026-12-11), which the `0o600` key-permission guard will
  intentionally reject at runtime. Severity: medium Likelihood: high
  Mitigation: Instruct the operator to run
  `chmod 600 ~/.config/ishiban/github-app.pem` before live smoke testing in
  `EP-M0`, and surface a clear, non-secret `auth` diagnostic category when key
  permissions are rejected.
- **Risk:** Adding `cryptography` (transitively via `joserfc`) introduces a
  compiled wheel that must pass `make audit` (`pip-audit`) and Python 3.14
  wheel resolution in `scripts/uv_gate.py`. Severity: medium Likelihood: low
  Mitigation: Verify `uv lock`, `make audit`, and `make typecheck` (`ty`) at
  the start of `EP-M1` before writing transport code.
- **Risk:** Existing PR lookup tests (`tests/test_github_pr_lookup.py`,
  `tests/test_coderabbit_reviews.py`, `tests/test_default_branch_cache.py`,
  `tests/test_pull_requests.py`) install fake `gh` executables on `PATH` and
  assert `category=cli` on `OSError`. Switching the default transport to HTTPS
  breaks those fixtures unless migrated atomically. Severity: medium
  Likelihood: high Mitigation: Migrate those test suites in `EP-M3` to inject
  `httpx2.MockTransport` or a typed test transport and update expected
  categories alongside ADR 0011 and `tests/diagnostic_assertions.py`.
- **Risk:** Cross-owner PR batches (for example one session holding PRs in
  `leynos/*` and an organization `other-org/*`) cannot share one GitHub App
  installation token; sending both repositories in one GraphQL document under
  one installation's token would return partial errors or `NOT_FOUND`.
  Severity: high Likelihood: medium Mitigation: Partition every GraphQL PR
  batch strictly by resolved `installation_id` before building GraphQL aliases,
  and merge per-installation responses while marking repositories with no
  active installation as partial (`not_installed`) without discarding
  accessible siblings.
- **Risk:** Clock skew between the local host and GitHub API servers can cause
  RS256 App JWT rejection (`iat` in the future or `exp` past 10 minutes).
  Severity: low Likelihood: low Mitigation: Backdate `iat` by 60 seconds
  (`now - 60`) and cap `exp` at `now + 540` (9 minutes, total span 10 minutes),
  matching GitHub's documented JWT clock-drift guidance.
- **Risk:** Shared `ishiban` Skylos dead-code and Nose duplication gates flag
  new helper modules or Falcon lifecycle methods if wiring is incomplete.
  Severity: low Likelihood: medium Mitigation: Run `make lint` at every
  milestone plateau and keep transport lifecycle hooks wired cleanly into
  `ishiban/cli.py` and `ishiban/api.py`.

## Progress

- [x] (2026-12-11 15:35Z) Reconnaissance of `ishiban/github_transport.py`,
  `ishiban/github_pr.py`, `ishiban/pull_request_details.py`, `ishiban/cli.py`,
  `ishiban/api.py`, `ishiban/collector.py`, `tests/diagnostic_assertions.py`,
  ADR 0011, and `docs/execplans/initial-spike.md` completed.
- [x] (2026-12-11 15:40Z) Initial ExecPlan draft authored in
  `docs/execplans/github-app-transport.md`.
- [x] (2026-12-11 16:40Z) Plan approved by the user ("Please proceed").
- [x] (2026-12-11 16:45Z) `EP-M0` Live feasibility smoke check against
  `ishiban-observatory` (`6169224`) passed: `GET /app/installations` returned
  installation `191712288` (`leynos`, `User`, `repository_selection=all`,
  read-only permissions), `POST /access_tokens` minted `ghs_*`, and
  `GET /rate_limit` confirmed isolated `12500` REST / `12500` GraphQL limits.
- [x] (2026-12-11 17:00Z) `EP-M1` Added `httpx2>=2.18,<3` and
  `joserfc>=1.8,<2`, generalized XDG path helpers (`ishiban/xdg_paths.py`),
  fail-closed GitHub App configuration and `0o600` PEM loader
  (`ishiban/github_app_config.py`), and `tests/test_xdg_paths.py` +
  `tests/test_github_app_config.py`.
- [x] (2026-12-11 17:20Z) `EP-M2` Implemented shared wire/HTTP helpers
  (`ishiban/github_app_http.py`), RS256 App JWT signer and single-flight
  in-memory installation token manager (`ishiban/github_app_auth.py`), and
  bounded HTTPS GraphQL/REST transport (`ishiban/github_app_transport.py`) with
  `VER-006` unit, Hypothesis property, and `pytest-bdd` suites.
- [x] (2026-12-11 17:45Z) `EP-M3` Migrated `ishiban/github_transport.py`,
  `ishiban/github_query.py`, `ishiban/github_pr.py`,
  `ishiban/pull_request_details.py`, `ishiban/api.py` (with
  `ishiban/api_routes.py`), `ishiban/cli.py`,
  `scripts/release_package_files.py`, ADR 0011, `docs/developers-guide.md`,
  `tests/diagnostic_assertions.py`, and all `gh`-based test suites onto
  `GitHubAppTransport` and `httpx2.MockTransport`.
- [x] (2026-12-11 17:55Z) `EP-M4` Documentation closure across
  `docs/users-guide.md`, `docs/repository-layout.md`,
  `docs/developers-guide.md`, and `docs/studio-remote-cache-design.md`, and
  full repository quality gate verification.

## Surprises & discoveries

- **Observation:** `stat -c '%a' ~/.config/ishiban/github-app.pem` returned
  `755` during planning reconnaissance on 2026-12-11. **Evidence:** Shell output
  `755 /home/leynos/.config/ishiban/github-app.pem`. **Impact:** Reinforces
  the value of the fail-closed `0o600` PEM check in `EP-M1`; operator should run
  `chmod 600 ~/.config/ishiban/github-app.pem` before live verification.
- **Observation:** `tests/diagnostic_assertions.py` enforces an exact hardcoded
  allowlist (`ALLOWED_WARNINGS`) synchronized with `docs/developers-guide.md`
  Table 1 and ADR 0011, and rejects any unlisted logger/message pair or
  `exc_info`. **Evidence:** `tests/diagnostic_assertions.py` lines 21–54 and
  `docs/adrs/adr-0011-bounded-observability-for-lookups-and-recency.md` lines
  379–420. **Impact:** Adding `auth`, `not_installed`, `rate_limited`, and
  `http` categories for GitHub App failures requires an explicit coordinated
  update to ADR 0011, `docs/developers-guide.md`, and
  `tests/diagnostic_assertions.py` in `EP-M3` (included in budgets).
- **Observation:** Live `EP-M0` probe against `ishiban-observatory` (`6169224`,
  installation `191712288`) confirmed an isolated `12500` REST / `12500`
  GraphQL rate-limit pool and strictly read-only permissions (`actions`,
  `checks`, `code_quality`, `contents`, `issues`, `metadata`, `pull_requests`,
  `statuses`). **Evidence:** Ephemeral probe stdout on 2026-12-11 using
  `httpx2 2.18.1` and `joserfc 1.8.0`. **Impact:** Confirms installation tokens
  eliminate personal rate-limit pressure with headroom beyond the 5,000/hr
  baseline.
- **Observation:** `tests/test_ci_distribution_gate.py` requires every new
  `ishiban/*.py` module to be registered in `scripts/release_package_files.py`,
  and Pylint/AGENTS.md enforce a 400-line ceiling per module alongside 100%
  numpy docstring coverage. **Evidence:** `ishiban/api.py` reached 433 lines
  before extracting `ishiban/api_routes.py`, and shared wire structs/HTTP
  helpers warranted `ishiban/github_app_http.py`. **Impact:** Kept every module
  <= 387 lines with an acyclic import DAG, while increasing total file count
  (33 vs 24) and net code lines (2,810 vs 1,600) above the initial pre-coding
  tolerance estimate.

## Decision log

- **D1. Decision:** Use `httpx2>=2.18,<3` and `joserfc>=1.8,<2` with
  standard-library `tomllib` for GitHub App HTTPS transport and RS256 JWT
  signing. **Rationale:** Upstream `httpx` has been abandoned, whereas `httpx2`
  (maintained continuation; probed at `2.18.1` on Python 3.14) provides
  first-class async timeouts, streaming byte bounds, TLS verification, disabled
  redirects, and in-process `httpx2.MockTransport` testing without spawning
  local HTTP test servers. `joserfc` (probed at `1.8.0` on Python 3.14) carries
  the exact same single runtime dependency as `PyJWT[crypto]`
  (`cryptography>=45.0.1`), ships `py.typed`, and adds concrete helpers that
  eliminate direct `cryptography.hazmat` boilerplate: `RSAKey.import_key` with
  upfront `is_private` validation and `key_ops` enforcement (rejecting public
  or non-RSA keys at load time rather than re-parsing raw PEM bytes on every
  sign), `RSAKey.generate_key(2048)` with safe-by-default
  `as_pem(private=False)` for test fixtures, and declarative clock-injectable
  `jwt.JWTClaimsRegistry(now=...)` for `INV-JWT-WINDOW` verification. Python
  3.14 ships `tomllib` in the standard library. Strongest rejected
  alternatives: legacy `httpx` (unmaintained), `PyJWT[crypto]` (re-parses raw
  PEM bytes unless paired with direct `cryptography.hazmat` calls and lacks
  built-in `RSAKey.generate_key` and clock-injectable claims registry helpers),
  and `aiohttp` + raw `cryptography` JWT encoding. **Date/Author:** 2026-12-11
  / operator direction and planning agent (pending ExecPlan approval).
- **D2. Decision:** Replace `gh api graphql` subprocess execution in
  `ishiban/github_transport.py` atomically in `EP-M3` rather than maintaining a
  dual `gh` fallback mode. **Rationale:** Retaining `gh` fallback silently
  re-exposes the operator's personal GitHub rate limit on misconfiguration,
  violates the anti-compatibility theatre rule for a pre-1.0 internal
  interface, and doubles test surface. Unconfigured `[github_app]` or
  missing/overly-permissive PEM keys degrade cleanly to `category=auth`
  (preserving partial/unclassified PR semantics just as missing `gh` previously
  degraded to `category=cli`), and `--no-github` continues to disable GitHub
  lookups completely. **Date/Author:** 2026-12-11 / planning agent (pending
  user approval).
- **D3. Decision:** Defer optional OS keyring integration (`keyring` package)
  behind the existing config/env/mode-`0o600` PEM interface, supporting
  `ISHIBAN_GITHUB_APP_PRIVATE_KEY`, `ISHIBAN_GITHUB_APP_PRIVATE_KEY_PATH`, and
  mode-`0o600` `$XDG_CONFIG_HOME/ishiban/github-app.pem` in this plan.
  **Rationale:** Adding a cross-platform OS keyring dependency brings D-Bus /
  SecretService host portability complexity in WSL/Linux headless environments,
  whereas the operator already placed the private key at
  `~/.config/ishiban/github-app.pem`. The key-loader interface remains a single
  function seam so keyring support can be added later without changing callers.
  **Date/Author:** 2026-12-11 / planning agent (pending user approval).
- **D4. Decision:** Use parameterized tests, Hypothesis property tests, and
  `pytest-bdd` behavioural scenarios rather than bounded model checking or a
  deductive formal prover for this transport plan. **Rationale:** The
  transport's core invariants are bounded finite-state token lifecycle
  transitions, POSIX file-mode guards, GraphQL batch owner-partition
  invariants, streaming byte ceilings, and log/storage secret redaction.
  Hypothesis stateful/property tests plus real ephemeral RSA keys against
  `httpx2.MockTransport` provide exhaustive boundary and sequence coverage at
  proportionate cost; Kani/Verus/CrossHair would add tooling overhead without
  verifying live TLS/GitHub wire behaviour. **Date/Author:** 2026-12-11 /
  planning agent (pending user approval).
- **D5. Decision:** Extract `ishiban/github_app_http.py` (194 lines) to hold
  shared GitHub App HTTP constants, `GitHubRateLimitSnapshot`, PR GraphQL wire
  structs (`GitHubPR`, `GitHubDefaultBranchRef`, `GitHubRepository`,
  `GitHubError`, `GitHubResult`), status/rate-limit mappers, and streaming 2
  MiB body capping. **Rationale:** Eliminates circular imports between
  `ishiban/github_app_auth.py`, `ishiban/github_app_transport.py`, and
  `ishiban/github_transport.py` while keeping every module strictly below the
  400-line ceiling. **Date/Author:** 2026-12-11 / implementation agent.
- **D6. Decision:** Extract `ishiban/api_routes.py` (106 lines) for
  `AppConfig`, `AppBundle`, `wire_routes`, and `default_cookie_secret`.
  **Rationale:** Adding `config_directory` transport wiring and `title_reader`
  shutdown cleanup pushed `ishiban/api.py` over the 400-line ceiling (433
  lines); extracting route registration and bundle config brought
  `ishiban/api.py` down to 374 lines while preserving `create_app`'s support
  for both `pathlib.Path | None` and `AppConfig`. **Date/Author:** 2026-12-11 /
  implementation agent.

- **D7. Decision:** Remove `read_github_result`, require `transport` in
  `read_pull_requests`, and move the batch policy from `GitHubAppTransport` to
  `read_by_installation` in `ishiban/github_app_batch.py`. **Rationale:**
  `collect` and `serve` always inject a client, so the standalone read only hid
  environment, file and network access behind a read API. This supersedes the
  `read_github_result` steps above; `L-PR-COMPAT` now applies to
  `read_pull_requests` with `GitHubAppTransport.read_pr_batch`.
  **Date/Author:** 2026-12-23 / review of PR #107.

- **D8. Decision:** Give the inspector's GitHub client to a new
  `AppPullRequestLookup` in `ishiban/github_app_lookup.py`, pass its factory in
  `AppConfig.github_transport`, and require `environ` in
  `build_github_app_transport`. **Rationale:** `PullRequestTitles` mixed title
  caching with client ownership and could read the process environment. Startup
  code now creates the client's owner and the application lifecycle closes it.
  This supersedes the `config_directory` and `title_reader` wiring in `D6`.
  **Date/Author:** 2026-12-23 / review of PR #107.

## Outcomes & retrospective

All implementation milestones (`EP-M0`–`EP-M4`) are implemented and verified:

- **Delivered behaviour:**
  - `ishiban/xdg_paths.py` generalizes XDG resolution across `XDG_STATE_HOME`,
    `XDG_CONFIG_HOME`, and `XDG_CACHE_HOME` with strict POSIX non-expansion.
  - `ishiban/github_app_config.py` loads non-secret `[github_app]` settings and
    environment overrides, enforces regular-file mode `<= 0o600` on the PEM
    private key (including resolved symlink targets), validates RSA private key
    material upfront via `joserfc.jwk.RSAKey.import_key`, and degrades cleanly
    when unconfigured.
  - `ishiban/github_app_http.py`, `ishiban/github_app_auth.py`, and
    `ishiban/github_app_transport.py` implement RS256 App JWT signing
    (`iat = now - 60`, `exp = now + 540`), single-flight per-installation token
    caching and 300 s proactive refresh in memory only, owner-to-installation
    routing, per-installation concurrency cap (`max=2`), single `401` retry,
    2 MiB streaming body cap, conditional REST (`ETag`/`304`), and strict
    installation-partitioned GraphQL batch execution.
  - `ishiban/github_transport.py`, `ishiban/github_pr.py`,
    `ishiban/pull_request_details.py`, `ishiban/api.py` + `ishiban/api_routes.py`,
    and `ishiban/cli.py` now execute all GitHub lookups through
    `GitHubAppTransport` with zero `gh` subprocesses, shared lifecycle cleanup,
    and `--config-directory` support on `collect` and `serve`.
  - ADR 0011, `docs/developers-guide.md`, `docs/users-guide.md`,
    `docs/repository-layout.md`, `docs/studio-remote-cache-design.md`, and
    `tests/diagnostic_assertions.py` are synchronized.
- **Authorized budget exception & spend breakdown (operator-approved
  2026-12-11, ceiling raised to 4,000 code lines):**
  - Configuration (`+40 / -2`, net `38` <= `40`) and documentation (`+99 / -24`,
    net `75` <= `350`) stayed within their original budgets, and zero protected
    paths or unauthorized dependencies were touched.
  - Non-ExecPlan file count (`33`) and code volume (`+3,217 / -407`, net
    `2,810`, churn `3,624`) sit comfortably inside the operator-authorized
    4,000-line ceiling. Exact code spend by category:
    - **Existing production modules (`ishiban/`, 7 modified files):**
      `+269 / -270` (**net `-1` line** — migrating off `gh api graphql` and
      extracting `ishiban/api_routes.py` reduced net lines in existing modules).
    - **New production modules (`ishiban/`, 6 files, all <= 379 lines):**
      `1,635` total lines, of which **`543` lines (33%) are mandatory NumPy
      docstrings and doctest examples** (`interrogate --fail-under 100`),
      leaving **`1,092` lines of executable Python** across
      `ishiban/xdg_paths.py` (`245` total / `93` docstring),
      `ishiban/github_app_config.py` (`353` / `141`),
      `ishiban/github_app_http.py` (`194` / `63`),
      `ishiban/github_app_auth.py` (`358` / `123`),
      `ishiban/github_app_transport.py` (`379` / `108`), and
      `ishiban/api_routes.py` (`106` / `15`, moved out of `ishiban/api.py` to
      preserve the 400-line ceiling).
    - **New verification suites (`tests/`, 5 Python modules + 1 `.feature`):**
      `983` total lines (`118` docstring lines, `865` executable test/property/
      BDD lines) discharging `VER-006`, Hypothesis properties
      (`INV-JWT-WINDOW`, `INV-INSTALL-PARTITION`), fail-closed negative
      controls, and `pytest-bdd` scenarios.
    - **Existing test migrations (`tests/`, 7 modified files):** `+324 / -137`
      (net `+187`), consisting of shared `httpx2.MockTransport` helpers in
      `tests/test_github_pr_support.py` (`+210 / -24`), `tests/conftest.py`
      XDG/env isolation (`+13 / -1`), ADR 0011 allowlist entries (`+8`), and
      migrating `test_github_pr_lookup.py`, `test_github_pr_failures.py`,
      `test_pull_requests.py`, and `test_coderabbit_reviews.py` off `gh`
      fixtures (net `-32` lines across those four suites).
    - **Distribution manifest (`scripts/release_package_files.py`):** `+6`
      lines registering the six new production modules for
      `tests/test_ci_distribution_gate.py`.
- **Measures taken to reduce duplication, Not Invented Here (NIH), and
  unnecessary code:**
  - **Anti-NIH library delegation:** Delegated HTTP/1.1 & HTTP/2 pooling, TLS
    verification, timeouts, disabled redirects, streaming byte reads, and
    in-process offline test transport (`httpx2.MockTransport`) to `httpx2`;
    delegated RS256 signing, upfront RSA private-key validation
    (`RSAKey.import_key`, `is_private`, `key_ops`), test key generation
    (`RSAKey.generate_key`), and clock-injectable claims validation
    (`JWTClaimsRegistry`) to `joserfc`; used standard-library `tomllib` and
    `pathlib`/`stat` with zero bespoke crypto, TOML, or HTTP test-server code.
  - **Duplication reduction (Nose `0.20.0` gate):** Consolidated XDG resolution
    into one table-driven `default_xdg_directory(spec, ...)` engine shared by
    state, config, and cache selectors (deleting 116 lines from
    `ishiban/cli.py`); shared `indexed_batch_fields` in
    `ishiban/github_query.py` across transport and tests; extracted
    `ishiban/github_app_http.py` for shared wire structs, status/rate-limit
    mappers, and 2 MiB streaming body guards; and extracted reusable mock
    builders (`make_installation_payload`, `future_expires_iso`,
    `make_github_app_mock_transport`, `make_alias_graphql_handler`,
    `install_mock_github_app`, `install_scripted_queries`) into
    `tests/test_github_pr_support.py`, driving Nose findings from 21 down to 0
    unsuppressed families.
  - **Dead-code and compatibility-shim elimination (Skylos `4.33.2` + Vulture
    `2.16`):** Removed `gh` subprocess execution atomically with zero fallback
    branch or dual-transport shim (`D2`); deleted obsolete `batch_fields`,
    unused `GitHubRateLimitSnapshot.cost`, redundant `select_xdg_directory`,
    unused `selection` parameter on `make_installation_payload`, and retired
    `fake_gh` test helpers.
- **Operator follow-up:** Run `chmod 600 ~/.config/ishiban/github-app.pem` and
  create `~/.config/ishiban/config.toml` with `[github_app]\napp_id = 6169224`
  before running live `ishiban collect` / `ishiban serve`.

## Context and orientation

All symbol references below were inspected on base commit
`studio-remote-cache-design` (`43b99cd`). Relocate symbols at any time with:

```bash
rg -n "read_github_result|read_pull_requests|select_state_directory|ALLOWED_WARNINGS" ishiban/ tests/
```

### Current GitHub lookup and CLI architecture

- `ishiban/github_transport.py`: defines `MAX_GITHUB_BYTES = 2_097_152`,
  `msgspec.Struct` response models (`GitHubPR`, `GitHubDefaultBranchRef`,
  `GitHubRepository`, `GitHubError`, `GitHubResult`), and
  `read_github_result(urls, *, known_defaults=None)` which invokes
  `gh api graphql --input -` with a 45 s timeout.
- `ishiban/github_query.py`: builds GraphQL alias fields (`p0`, `p1`, …) from
  validated PR URLs via `batch_fields(urls, known_defaults=...)`.
- `ishiban/github_translation.py`: translates `GitHubResult` into domain
  `PullRequest`, `GitHubStackFacts`, and discovered default branches.
- `ishiban/github_pr.py`: defines `GitHubTransport` callable alias,
  `PullRequestLookupResult`, `failure_category(error)` (currently returning
  `deadline`, `protocol`, or `cli`), and
  `read_pull_requests(urls, *, default_branches=None, transport=None)` which
  chunks validated URLs into batches of at most 40 and logs fixed warnings via
  `ishiban.github_pr`.
- `ishiban/pull_request_details.py`: process-local inspector cache
  (`PullRequestTitles`) calling `read_pull_requests` (injectable via `lookup`)
  with a 20 s lookup timeout and logging via `ishiban.pull_request_details`.
- `ishiban/collector.py` and `ishiban/collector_wiring.py`: `CollectorOptions`
  accepts `github: bool = True` and `github_transport: GitHubTransport | None`;
  `Collector` passes `self.github_transport` into `read_pull_requests`.
- `ishiban/api.py`: `create_app` constructs `PullRequestTitles` and registers
  `Lifecycle` for ASGI startup and shutdown cleanup.
- `ishiban/cli.py`: defines `select_state_directory` and
  `default_state_directory` (strict XDG Base Directory Specification rules:
  non-empty absolute env var wins, no `~` or nested env expansion, unresolvable
  `HOME` raises `cyclopts.ValidationError`), plus `collect` and `serve`
  Cyclopts commands.

### Existing test toolchain and quality gates

- Runtime and dev environment: Python 3.14 via `uv` (`scripts/uv_gate.py`),
  `pytest` + `pytest-asyncio` + `pytest-bdd` + `hypothesis` + `syrupy` +
  `cmd-mox`.
- Quality gates via `Makefile`:
  - `make check-fmt` (Ruff format, Biome, `mdtablefix`)
  - `make typecheck` (`ty 0.0.56`)
  - `make lint` (Ruff 0.16.8, Interrogate 100%, Pylint, DF12 lints, Ambrleaks,
    Skylos, Vulture, Nose duplication gate, Biome, Oxlint, action linters)
  - `make test` (`pytest -v -n ...` + Bun tests)
  - `make markdownlint` (`markdownlint-cli2` + `typos` en-GB-oxendict)
  - `make nixie` (Mermaid validation)
  - `make audit` (`pip-audit`)

### Budget-setting survey and historical ExecPlan evidence

The only prior ExecPlan in this repository is `docs/execplans/initial-spike.md`
(status: completed proof of concept). That plan had no numeric line-count
tolerances ("No artificial code-line budget limits this authorized proof of
concept"), so no historical budget-increase pattern exists to draw from.

Sizing for this plan comes directly from surveying the affected code, tests,
and documentation:

- **New production modules (~750–900 net lines across 4 files, each <= 400
  lines):** `ishiban/xdg_paths.py` (~110), `ishiban/github_app_config.py`
  (~170), `ishiban/github_app_auth.py` (~220), and
  `ishiban/github_app_transport.py` (~320).
- **Updated existing production modules (~120–180 net lines across 6 files):**
  `ishiban/github_transport.py`, `ishiban/github_pr.py`,
  `ishiban/pull_request_details.py`, `ishiban/cli.py`, `ishiban/api.py`,
  `ishiban/collector.py` / `ishiban/collector_wiring.py`.
- **New and updated tests (~550–700 net lines across 6–8 files):**
  `tests/test_xdg_paths.py`, `tests/test_github_app_config.py`,
  `tests/test_github_app_auth.py`, `tests/test_github_app_transport.py`,
  `tests/features/github_app_transport.feature` +
  `tests/test_github_app_behaviour.py`, plus updates to
  `tests/diagnostic_assertions.py`, `tests/test_github_pr_lookup.py`,
  `tests/test_github_pr_failures.py`, `tests/test_coderabbit_reviews.py`, and
  `tests/test_default_branch_cache.py`.
- **Configuration (~15–25 net lines):** `pyproject.toml` dependencies (and
  `uv.lock` excluded as generated).
- **Documentation (~150–250 net lines across 4–5 files):** ADR 0011 amendment,
  `docs/developers-guide.md`, `docs/users-guide.md`,
  `docs/repository-layout.md`, `docs/studio-remote-cache-design.md`, and
  `docs/contents.md`.

Adding ~20% contingency yields the independent budgets in `Tolerances`: 24
non-ExecPlan files, 1,600 net lines of code, 40 net lines of configuration, and
350 net lines of documentation.

## Conformance basis

- **Terms of Reference:** None (pre-1.0 local observatory; no standalone ToR
  document exists).
- **Technical design:** `docs/studio-remote-cache-design.md` at commit
  `43b99cd` (branch `studio-remote-cache-design`), specifically Sections 1.1,
  2.1, 3, 5.3, 6.2, and 7.
- **Governing ADRs:**
  - `docs/adrs/adr-0009-enrichment-command-query-boundary.md` (collector-only
    journal ownership; bounded read-only enrichment).
  - `docs/adrs/adr-0010-domain-serialization-boundary.md` (typed records, pure
    policy, transport boundaries).
  - `docs/adrs/adr-0011-bounded-observability-for-lookups-and-recency.md`
    (fixed redacted diagnostic allowlist).
  - `docs/adrs/adr-0012-primary-pr-target-evidence.md` (default-branch cache
    and PR target evidence).
- **Registered GitHub App:** `ishiban-observatory` (App ID `6169224`, Device
  Flow disabled, installed on `leynos`, local PEM path
  `~/.config/ishiban/github-app.pem`).

### Requirements and gap trace map

```plaintext
REQ-003 (bounded quota/latency)
  -> TDD-COMP-github-app-transport -> EP-M2, EP-M3 -> tests/test_github_app_transport.py
REQ-004 (XDG_CONFIG_HOME & secret separation)
  -> TDD-COMP-xdg-config -> EP-M1 -> tests/test_xdg_paths.py, tests/test_github_app_config.py
REQ-006 (GitHub App installation auth, ghs_* only)
  -> TDD-COMP-github-app-auth -> EP-M1, EP-M2 -> tests/test_github_app_auth.py, tests/test_github_app_behaviour.py
GAP-006 (HTTP/JWT deps, 0o600 PEM guard, installation routing)
  -> EP-M1, EP-M2 -> VER-006 test suite + make audit
GAP-007 (migrate ishiban/github_transport.py off gh user auth)
  -> EP-M3 -> tests/test_github_pr_lookup.py, tests/test_github_pr_failures.py, tests/diagnostic_assertions.py
```

## Verification plan

### Abstract model

Model the GitHub App transport across four pure/bounded state components:

1. **Config & Key Guard (`ConfigState`):** Maps
   `(environ, config_dir, explicit_override)` to either a validated
   `GitHubAppConfig` + RSA PEM bytes (only when `app_id > 0`, `api_base_url`
   uses `https://` with valid host, and any filesystem PEM satisfies
   `not is_symlink_to_loose` and `(st_mode & 0o077) == 0`) or a typed
   `GitHubAppAuthError` (never exposing key material).
2. **JWT & Installation Token Cache (`TokenState`):** Given monotonic clock `t`
   and wall clock `w`, `build_app_jwt` produces an RS256 token with
   `iss = str(app_id)`, `iat = w - 60`, `exp = w + 540` (`exp - iat == 600`).
   For each `installation_id`, `TokenState[installation_id]` is either `Empty`
   or `Cached(token, expires_at)`. A request at `t` reuses `token` iff
   `t < expires_at - 300`; otherwise it acquires the per-installation lock and
   mints a fresh token. On HTTP `401`, at most one forced re-mint occurs per
   logical request; a second `401` fails closed with `GitHubAppAuthError`.
3. **Owner-to-Installation Batch Partitioner (`RouteBatch`):** Given validated
   PR URLs `U` and owner map `M: owner_lower -> installation_id`, `U` is
   partitioned into disjoint groups `{installation_id: [urls]}` plus
   `uninstalled: [urls]`. Every GraphQL batch is constrained to one
   `installation_id` and `<= 40` URLs; `uninstalled` URLs never trigger an HTTP
   call and set `is_partial = True` and `failure = "not_installed"` while
   preserving all accessible siblings.
4. **Bounded Streaming & Redaction (`ResponseGuard`):** Every HTTP response
   streams chunks until EOF or `bytes_read > MAX_GITHUB_BYTES` (2,097,152
   bytes), aborting with `ProtocolError` before decoding. Every emitted warning
   on any `ishiban.*` logger belongs to `ALLOWED_WARNINGS` and contains zero
   bytes from PEM strings, JWTs, `ghs_*` tokens, PR URLs, or exception text.

### Invariants and lemmas

- **`INV-XDG-STRICT` (`REQ-004`):** For all `(environ, explicit)` inputs,
  `select_xdg_directory` returns `explicit` unchanged when provided, otherwise
  returns `<abs_env>/ishiban` iff the corresponding `XDG_*_HOME` is non-empty
  and absolute (without expanding `~` or nested `$VAR`), else falls back to
  `<abs_home>/.config|cache|.local/state/ishiban` and raises
  `cyclopts.ValidationError` when `HOME` is empty or relative.
- **`INV-PEM-MODE` (`REQ-006`, `GAP-006`):** Any regular file or symlink target
  with `(st_mode & 0o077) != 0` (for example `0o644`, `0o640`, `0o755`) is
  rejected with `GitHubAppAuthError` before its contents are read.
- **`INV-JWT-WINDOW` (`REQ-006`):** For any positive integer `app_id` and
  integer UTC epoch `w`, `build_app_jwt` produces a valid RS256 JWT verified by
  the matching public key with `iss == str(app_id)`, `iat == w - 60`,
  `exp == w + 540`, and `exp - iat == 600 <= 600`.
- **`INV-TOKEN-LIFECYCLE` (`REQ-006`, `VER-006`):** For any sequence of token
  acquisitions, clock advances, concurrent callers, and `401` responses:
  proactive refresh triggers iff `t >= expires_at - 300`; concurrent misses for
  one `installation_id` perform exactly one `POST .../access_tokens` call; a
  single logical request performs at most one `401` retry.
- **`INV-INSTALL-PARTITION` (`REQ-003`, `REQ-006`, `VER-006`):** For any list
  of validated PR URLs across arbitrary owners and installation mappings, no
  GraphQL request ever mixes repositories from two different `installation_id`
  values, every accessible URL appears in exactly one request, and uninstalled
  owners never fail or drop accessible siblings.
- **`INV-BOUNDED-REDACTION` (`REQ-003`, `REQ-006`, ADR 0011):** Any response
  exceeding `MAX_GITHUB_BYTES` raises `ProtocolError` without buffering
  unbounded memory; no warning log or `PullRequestLookupResult.failure`
  contains PEM text, JWT substrings, `ghs_*` tokens, URLs, or stack traces.
- **`L-PR-COMPAT` (`GAP-007`):** When `read_github_result` executes via the
  GitHub App transport against mocked GitHub GraphQL payloads, translated
  `PullRequest`, `GitHubStackFacts`, default branches, and CodeRabbit review
  facts are identical to the prior contract for every valid GraphQL response.

### Axioms (trusted, not verified here)

- **`AXIOM-JOSERFC-RS256`:** `joserfc` + `cryptography` correctly implement RFC
  7515/7517/7519 RS256 key import, signing, and verification; Ishiban verifies
  round-trip decoding and claims validation with `RSAKey.generate_key(2048)` and
  `jwt.JWTClaimsRegistry(now=...)` in tests.
- **`AXIOM-HTTPX2-TLS`:** `httpx2.AsyncClient` enforces TLS certificate
  validation, connect/read timeouts, and `follow_redirects=False` when given
  those constructor options; Ishiban verifies the configured client options and
  streams against `httpx2.MockTransport`.
- **`AXIOM-GITHUB-QUOTA`:** GitHub's REST and GraphQL APIs enforce an
  independent primary rate limit per GitHub App `installation_id` for `ghs_*`
  tokens as documented in GitHub's rate-limit documentation (verified by live
  headers in `EP-M0`).
- **`AXIOM-POSIX-MODE`:** Local POSIX filesystems report accurate permission
  bits via `path.stat().st_mode` (noting WSL mounts with `metadata` enabled
  expose `0o600` cleanly after `chmod 600`).

### Methods per obligation

- **Obligation:** `INV-XDG-STRICT` (XDG resolution for state, config, cache).
  **Method:** Parameterized unit tests + Hypothesis path-string property tests.
  **Rationale:** Exhaustively covers env/fallback partitions plus arbitrary
  relative/empty/tilde paths. **Domain:** Absolute, relative, empty,
  tilde-prefixed, and missing XDG/HOME values across all three XDG variables.
  **Artefact:** `tests/test_xdg_paths.py` and existing
  `tests/test_state_directory.py`. **Evidence:**
  `uv run pytest tests/test_xdg_paths.py tests/test_state_directory.py` fails
  before extracting `ishiban/xdg_paths.py` (`ModuleNotFoundError`) and passes
  after. **Non-vacuity:** Explicit witness for each XDG root plus negative
  controls for relative `XDG_CONFIG_HOME` and unset `HOME`.
- **Obligation:** `INV-PEM-MODE` (fail-closed `0o600` PEM guard & HTTPS URL
  validation). **Method:** Parameterized unit tests over real temporary files
  and symlinks. **Rationale:** Real POSIX `chmod` modes (`0o600`, `0o400`,
  `0o640`, `0o644`, `0o755`) and invalid URLs (`http://`, missing host) are a
  finite partition. **Domain:** File modes, symlink to `0o644`, missing file,
  malformed TOML, env-var override precedence. **Artefact:**
  `tests/test_github_app_config.py`. **Evidence:** Fails before
  `ishiban/github_app_config.py` exists; passes with every loose mode raising
  `GitHubAppAuthError`. **Non-vacuity:** `0o600` and `0o400` positive witnesses
  succeed; `0o644` and `0o755` negative controls raise `GitHubAppAuthError`
  without reading key bytes (asserted via unreadable/sentinel check).
- **Obligation:** `INV-JWT-WINDOW` and `INV-TOKEN-LIFECYCLE` (JWT claims,
  single-flight minting, proactive refresh, single `401` retry). **Method:**
  Parameterized tests + Hypothesis property test over generated epochs/expiry
  schedules + async concurrency test with `httpx2.MockTransport` and ephemeral
  RSA keys. **Rationale:** Property testing covers arbitrary clock/expiry
  transitions against an independent reference oracle (`t < expires_at - 300`),
  while async concurrency tests prove single-flight locking. **Domain:**
  `app_id in [1, 10**9]`, epoch timestamps, 10-step clock/401 sequences, 8
  concurrent coroutines requesting the same installation. **Artefact:**
  `tests/test_github_app_auth.py`. **Evidence:** Red failure before
  `ishiban/github_app_auth.py`; green pass with exact mint counts and verified
  RS256 signatures. **Non-vacuity:** Independent RS256 verification using the
  public key rejects a tampered signature or `exp - iat > 600`; concurrent test
  asserts `mint_calls == 1`; double-`401` negative control raises
  `GitHubAppAuthError` with `mint_calls == 2`.
- **Obligation:** `INV-INSTALL-PARTITION` (strict per-installation GraphQL
  batching and partial-result preservation). **Method:** Hypothesis property
  test over generated owner-to-installation maps and multi-owner PR URL lists
  against `httpx2.MockTransport`. **Rationale:** Randomized owner/installation
  topologies expose grouping and alias-merging bugs that handwritten 2-repo
  examples miss. **Domain:** 1–5 installations, 0–3 uninstalled owners, 1–90 PR
  URLs. **Artefact:** `tests/test_github_app_transport.py`. **Evidence:** Red
  failure before `ishiban/github_app_transport.py`; green pass verifying every
  HTTP GraphQL body references owners from one `installation_id` only and the
  union of returned aliases matches an independent oracle of accessible URLs.
  **Non-vacuity:** Generator guarantees cases with >= 2 installations,
  uninstalled owners, and > 40 URLs (multi-batch); a seeded cross-installation
  request would immediately fail the mock transport's per-token owner guard.
- **Obligation:** `INV-BOUNDED-REDACTION` and `L-PR-COMPAT` (2 MiB streaming
  cap, ADR 0011 warning allowlist, zero secret leakage, PR lookup parity).
  **Method:** Parameterized contract tests + `pytest-bdd` acceptance scenarios
  using `assert_warning_contract(..., secrets=[pem, jwt, ghs_token, pr_url])`.
  **Rationale:** Directly exercises the repository's normative ADR 0011
  assertion helper and proves end-to-end PR/collector/inspector parity.
  **Domain:** Oversized response (`MAX_GITHUB_BYTES + 1`), `401`, `403`/`429`
  rate-limit with `Retry-After` / `X-RateLimit-Reset`, `502` HTTP error,
  `TimeoutError`, `not_installed`, and valid partial/complete GraphQL payloads.
  **Artefact:** `tests/test_github_app_transport.py`,
  `tests/test_github_app_behaviour.py`, `tests/test_github_pr_lookup.py`,
  `tests/test_github_pr_failures.py`, `tests/diagnostic_assertions.py`.
  **Evidence:** Fails before `EP-M2`/`EP-M3` implementation; passes with zero
  unlisted warnings and zero secret bytes in `caplog`. **Non-vacuity:** Passing
  a synthetic secret sentinel (`ghs_secret_sentinel`, PEM header, JWT prefix)
  into mocked headers/bodies verifies `assert_warning_contract` catches leaks.

### Formal verification decision

Model checking and deductive proof are not required for this transport slice
(see Decision `D4`). Parameterized tests, Hypothesis property tests over real
ephemeral RSA keys and `httpx2.MockTransport`, and `pytest-bdd` scenarios are
proportionate to the risk and directly verify the real `joserfc` and `httpx2`
integration boundaries. Residual limit: live GitHub API wire behaviour and real
installation permissions on `ishiban-observatory` are verified by the manual
`EP-M0` smoke check rather than offline unit tests.

### Suggested BDD features

Adopted (repository already uses `pytest-bdd`). Proposed feature file at
`tests/features/github_app_transport.feature` linked to `REQ-003`, `REQ-006`,
`GAP-006`, `GAP-007`, and milestones `EP-M2`–`EP-M3`:

```gherkin
Feature: GitHub App installation transport for pull-request lookups

  Scenario: Multi-owner pull requests batch cleanly by installation
    Given a configured GitHub App with installations for owners "leynos" and "df12"
    And pull requests exist across both installations
    When Ishiban reads pull-request metadata for both owners
    Then each GraphQL request uses only the matching installation token
    And pull-request titles and default branches are returned for every repository

  Scenario: Uninstalled repository owner degrades partially without dropping siblings
    Given a configured GitHub App installed only for owner "leynos"
    When Ishiban reads pull-request metadata for "leynos" and uninstalled owner "external"
    Then pull-request metadata for "leynos" is returned
    And the lookup is marked partial with failure category "not_installed"
    And no diagnostic warning contains tokens, keys, or repository URLs

  Scenario: World-readable private key fails closed without exposing secrets
    Given a configured GitHub App whose private key file has mode 0755
    When Ishiban attempts a GitHub pull-request lookup
    Then the lookup returns an empty partial result with failure category "auth"
    And diagnostics record only the fixed allowlisted auth warning
```

## Plan of work

### `EP-M0` live feasibility smoke check (post-approval, optional prototype)

Before or alongside `EP-M1`, verify that `ishiban-observatory` (`6169224`) can
mint an installation token against real GitHub once the operator tightens PEM
permissions (`chmod 600 ~/.config/ishiban/github-app.pem`). Run a one-shot
ephemeral check (never committed, printing zero token bytes) that signs one App
JWT, calls `GET /app/installations`, mints one installation token, and prints
only `installation_id`, `account.login`, granted permission keys, and
`X-RateLimit-Limit` / `X-RateLimit-Remaining`. Go/no-go: confirms live
permissions (`metadata`, `issues`, `contents`, `pull_requests`) and isolated
5,000+ installation quota. If live network access is unavailable, proceed with
offline `httpx2.MockTransport` milestones and run the live smoke check when
online.

### `EP-M1` dependencies, generalized XDG paths, and GitHub App configuration

Discharges `REQ-004` and configuration half of `GAP-006`:

1. Add `httpx2>=2.18,<3` and `joserfc>=1.8,<2` to `pyproject.toml` and refresh
   `uv.lock`; verify `make audit` passes.
2. **Red:** Create `tests/test_xdg_paths.py` and
   `tests/test_github_app_config.py` covering `INV-XDG-STRICT` and
   `INV-PEM-MODE` (including `0o755`/`0o644` rejection, symlink check, TOML
   parsing, env precedence, and `https://` enforcement). Run pytest and confirm
   expected red failures.
3. **Green:** Create `ishiban/xdg_paths.py` generalizing
   `select_state_directory` into `select_xdg_directory`,
   `select_state_directory`, `select_config_directory`, and
   `select_cache_directory`; update `ishiban/cli.py` to delegate to
   `ishiban/xdg_paths.py` and accept `--config-directory` on `collect` and
   `serve`. Create `ishiban/github_app_config.py` (`GitHubAppConfig`,
   `GitHubAppAuthError`, `load_github_app_config`, `load_private_key`).
4. **Refactor & gate:** Keep both modules concise (< 200 lines each), verify
   `tests/test_state_directory.py`, `tests/test_xdg_paths.py`,
   `tests/test_github_app_config.py`, `make check-fmt`, `make typecheck`, and
   `make lint`.

### `EP-M2` RS256 App JWT signer, token manager, and bounded HTTPS transport

Discharges `REQ-003`, `REQ-006`, `GAP-006`, and `VER-006`:

1. **Red:** Create `tests/test_github_app_auth.py`,
   `tests/test_github_app_transport.py`,
   `tests/features/github_app_transport.feature`, and
   `tests/test_github_app_behaviour.py` exercising `INV-JWT-WINDOW`,
   `INV-TOKEN-LIFECYCLE`, `INV-INSTALL-PARTITION`, `INV-BOUNDED-REDACTION`,
   conditional REST `ETag` (`304 Not Modified`), rate-limit header capture, and
   `401` single-retry behaviour using ephemeral RSA keys and
   `httpx2.MockTransport`. Run pytest and confirm expected red failures.
2. **Green:** Implement `ishiban/github_app_auth.py` (`build_app_jwt`,
   `InstallationInfo`, `InstallationTokenManager`) and
   `ishiban/github_app_transport.py` (`GitHubAppTransport`,
   `GitHubRateLimitSnapshot`, `GitHubGraphQLResponse`, `GitHubRESTResponse`,
   typed error hierarchy `GitHubAppError`, `GitHubAppAuthError`,
   `GitHubNotInstalledError`, `GitHubRateLimitError`, `GitHubHTTPError`).
3. **Refactor & gate:** Confirm each module stays under 400 lines, verify clean
   `close()` teardown of `httpx2.AsyncClient`, and pass focused tests plus
   `make check-fmt`, `make typecheck`, and `make lint`.

### `EP-M3` migrate board PR lookups off `gh` user auth and update ADR 0011

Discharges `GAP-007` and `L-PR-COMPAT`:

1. **Red:** Update `tests/test_github_pr_failures.py` and
   `tests/test_github_pr_lookup.py` to expect the new GitHub App failure
   categories (`auth`, `not_installed`, `rate_limited`, `http`) and
   `httpx2.MockTransport` / injected transport wiring rather than fake `gh`
   binaries. Run focused pytest and confirm expected red failures.
2. **Green:**
   - Update `ishiban/github_transport.py` to retain the typed `GitHubPR` /
     `GitHubResult` structs and replace the `gh api graphql` subprocess body of
     `read_github_result` with delegation to `GitHubAppTransport` (configured
     from XDG config / env or an explicitly injected transport instance).
   - Update `ishiban/github_pr.py` (`failure_category` and exception tuple) and
     `ishiban/pull_request_details.py` so `auth`, `not_installed`,
     `rate_limited`, and `http` map cleanly to fixed diagnostic categories and
     partial results.
   - Wire `GitHubAppTransport` ownership and `close()` lifecycle into
     `ishiban/cli.py` (`collect` and `serve`) and `ishiban/api.py`
     (`Lifecycle.process_shutdown`), passing the shared transport into
     `CollectorOptions` and `PullRequestTitles`.
   - Update
     `docs/adrs/adr-0011-bounded-observability-for-lookups-and-recency.md`
     (dated amendment), `docs/developers-guide.md` Table 1, and
     `tests/diagnostic_assertions.py` atomically.
   - Migrate `tests/test_coderabbit_reviews.py`,
     `tests/test_default_branch_cache.py`, `tests/test_pull_requests.py`, and
     `tests/test_github_pr_support.py` off fake `gh` binaries cleanly.
3. **Refactor & gate:** Remove any dead fake-`gh` helpers so Vulture and Skylos
   pass cleanly; run full `make test`, `make typecheck`, and `make lint`.

### `EP-M4` documentation closure and full delivery validation

1. Update `docs/users-guide.md` (configuring `ishiban-observatory` in
   `~/.config/ishiban/config.toml` and
   `chmod 600 ~/.config/ishiban/github-app.pem`), `docs/repository-layout.md`
   (new `ishiban/xdg_paths.py` and `ishiban/github_app_*.py` modules), and
   `docs/studio-remote-cache-design.md` (reconcile `GAP-006` / `GAP-007`
   status).
2. Search for stale `gh api` claims across live guides (excluding historical
   `docs/execplans/initial-spike.md`):

   ```bash
   rg -n "gh api|gh auth" docs/ ishiban/ -g '!docs/execplans/initial-spike.md'
   ```

3. Run the complete repository gate suite (`make check-fmt`, `make typecheck`,
   `make lint`, `make test`, `make markdownlint`, `make nixie`, `make audit`).
4. Update `Progress`, `Outcomes & retrospective`, and `Status: COMPLETE` in
   this ExecPlan after every gate passes.

## Milestones and plateaus

- **Identifier and outcome:** `EP-M1` – Authorized dependencies installed,
  generalized XDG directory resolution live on CLI, and fail-closed
  `[github_app]` config and `0o600` PEM loader verified.
  - **Requirements and gaps:** `REQ-004`, `GAP-006` (configuration half).
  - **Acceptance evidence:** `tests/test_xdg_paths.py`,
    `tests/test_state_directory.py`, `tests/test_github_app_config.py`, and
    `make audit` passing.
  - **Conformance check:**
    - `REQ-004` satisfied for state, config, and cache roots.
    - Design Section 3 and Section 2.1 credential rules followed.
    - Upstream Python 3.14 / `uv` assumptions still valid.
    - Only authorized dependencies (`httpx2`, `joserfc`) and `--config-directory`
      flag added.
    - No SQLite schema or browser trust-boundary change.
    - Trace links current.
  - **Recovery:** Revert `pyproject.toml`/`uv.lock` and new files if a wheel or
    audit issue blocks `EP-M1`.
  - **Remaining gaps:** Token signing, HTTPS transport, and `gh` replacement.
  - **Compatibility decision:** none (pre-1.0 internal helper extraction).

- **Identifier and outcome:** `EP-M2` – Reusable bounded HTTPS GitHub App
  installation transport (`ishiban/github_app_auth.py` +
  `ishiban/github_app_transport.py`) verified with `VER-006` unit, property,
  and BDD tests.
  - **Requirements and gaps:** `REQ-003`, `REQ-006`, `GAP-006`, `VER-006`.
  - **Acceptance evidence:** `tests/test_github_app_auth.py`,
    `tests/test_github_app_transport.py`, and
    `tests/test_github_app_behaviour.py` passing.
  - **Conformance check:**
    - `REQ-003` and `REQ-006` satisfied by transport primitives.
    - Design Sections 2.1 and 5.3 followed (memory-only tokens, max 2
      concurrent requests/installation, 2 MiB streaming cap, owner batching).
    - Upstream GitHub JWT/installation contracts still valid.
    - No unapproved public interface or dependency added.
    - Zero secrets written to disk or logs.
    - Trace links current.
  - **Recovery:** Module is self-contained; revert or fix within `EP-M2`
    without disturbing existing collector/API paths.
  - **Remaining gaps:** Switching existing board PR lookups (`GAP-007`) and
    ADR 0011 allowlist update.
  - **Compatibility decision:** none (new internal transport modules).

- **Identifier and outcome:** `EP-M3` – Existing collector and inspector PR
  lookups run through `GitHubAppTransport`; `gh api` subprocess removed; ADR
  0011, developer guide, and diagnostic tests synchronized.
  - **Requirements and gaps:** `GAP-007`, `L-PR-COMPAT`.
  - **Acceptance evidence:** Full `make test`, `make lint`, `make typecheck`
    passing with updated `tests/diagnostic_assertions.py`.
  - **Conformance check:**
    - `GAP-007` discharged; zero `gh api` subprocesses remain in `ishiban/`.
    - ADR 0011 allowlist and ADR 0010 boundary rules followed.
    - Existing `--no-github`, partial-result, and default-branch cache
      invariants preserved.
    - Only approved diagnostic category extensions added.
    - No SQLite journal or sidecar format changed.
    - Trace links current.
  - **Recovery:** Atomic revert of `EP-M3` commit restores pre-migration
    callers cleanly while preserving `EP-M1`/`EP-M2`.
  - **Remaining gaps:** Operator guide and design-doc reconciliation (`EP-M4`).
  - **Compatibility decision:** none (pre-1.0 internal transport replacement;
    callers updated atomically with zero `gh` compatibility shim).

- **Identifier and outcome:** `EP-M4` – Live guides reconciled and every
  repository gate green.
  - **Requirements and gaps:** Reconciles `GAP-006` and `GAP-007` in
    `docs/studio-remote-cache-design.md`.
  - **Acceptance evidence:** Full gate transcript in `Artefacts and notes`.
  - **Conformance check:**
    - All assigned requirements and gaps satisfied.
    - All docs and diagrams match delivered implementation.
    - No falsified upstream assumptions remain unrecorded.
    - No unapproved interfaces or dependencies introduced.
    - All trust boundaries verified.
    - Trace links and ExecPlan status updated to `COMPLETE`.
  - **Recovery:** Documentation-only fixes re-runnable idempotently.
  - **Remaining gaps:** Remaining studio cache slices (`remote-cache.sqlite3`,
    Lody catalogues, issues/roadmaps/transcripts) belong to subsequent
    ExecPlans.
  - **Compatibility decision:** none.

## Concrete steps

Working directory for all commands: repository root
`/data/leynos/Projects/ishiban`.

### Focused Red-Green-Refactor commands

```plaintext
EP-M1 Red:
  uv run pytest tests/test_xdg_paths.py tests/test_github_app_config.py
  -> ModuleNotFoundError for ishiban.xdg_paths / ishiban.github_app_config
EP-M1 Green:
  uv run pytest tests/test_xdg_paths.py tests/test_state_directory.py tests/test_github_app_config.py
  -> all new and existing XDG/config tests pass

EP-M2 Red:
  uv run pytest tests/test_github_app_auth.py tests/test_github_app_transport.py tests/test_github_app_behaviour.py
  -> ModuleNotFoundError for ishiban.github_app_auth / ishiban.github_app_transport
EP-M2 Green:
  uv run pytest tests/test_github_app_auth.py tests/test_github_app_transport.py tests/test_github_app_behaviour.py
  -> all JWT, token-lifecycle, owner-partition, streaming-cap, and BDD scenarios pass

EP-M3 Red:
  uv run pytest tests/test_github_pr_failures.py tests/test_github_pr_lookup.py \
    tests/test_coderabbit_reviews.py tests/test_default_branch_cache.py
  -> expected failure on new category mapping and transport wiring
EP-M3 Green:
  uv run pytest tests/test_github_pr_failures.py tests/test_github_pr_lookup.py \
    tests/test_coderabbit_reviews.py tests/test_default_branch_cache.py \
    tests/test_pull_request_details.py tests/test_collector_github_transport.py
  -> all PR lookup, diagnostic redaction, and collector tests pass
```

### Full repository gate sequence (required before completion)

Run with `set -o pipefail`:

```bash
set -euo pipefail
make check-fmt
make typecheck
make lint
make test
make markdownlint
make nixie
make audit
```

## Validation and acceptance

Acceptance is observable end to end:

1. **Automated suite:** Running `make test` executes all existing pytest and
   Bun tests plus the new `test_xdg_paths.py`, `test_github_app_config.py`,
   `test_github_app_auth.py`, `test_github_app_transport.py`, and
   `test_github_app_behaviour.py` suites with zero failures and zero
   unexpected-warning violations under `tests/diagnostic_assertions.py`.
2. **Quality and security gates:** `make check-fmt`, `make typecheck`,
   `make lint`, `make markdownlint`, `make nixie`, and `make audit` all exit
   `0`.
3. **Live operator smoke check (`EP-M0` / post-`EP-M3`):** With
   `chmod 600 ~/.config/ishiban/github-app.pem` and `[github_app]` configured in
   `~/.config/ishiban/config.toml` (`app_id = 6169224`), running
   `ishiban collect --workspace leynos` populates PR titles, default branches,
   and CodeRabbit review flags without invoking `gh` and without decrementing
   the operator's personal `gh api rate_limit` quota.

Quality criteria:

- **Tests:** 100% pass across unit, Hypothesis property, and `pytest-bdd`
  suites; every new module tested red-before-green.
- **Verification:** `INV-XDG-STRICT`, `INV-PEM-MODE`, `INV-JWT-WINDOW`,
  `INV-TOKEN-LIFECYCLE`, `INV-INSTALL-PARTITION`, `INV-BOUNDED-REDACTION`, and
  `L-PR-COMPAT` discharged with explicit negative controls.
- **Lint/typecheck:** `make check-fmt`, `make typecheck`, `make lint`,
  `make markdownlint`, `make nixie` exit `0`.
- **Performance:** Per-installation concurrency capped at 2 in-flight HTTP
  requests; token minting coalesced per installation; responses capped at 2 MiB
  streaming.
- **Security:** `make audit` exits `0`; `0o600` PEM check fails closed; zero
  key/JWT/`ghs_*` strings in logs, SQLite, or error envelopes.

## Idempotence and recovery

- Every unit, property, and BDD test runs strictly in memory or inside
  `pytest`'s `tmp_path` using ephemeral test RSA keys and
  `httpx2.MockTransport`, making repeated runs idempotent and offline-safe.
- Re-running `make fmt` and `uv lock` is idempotent.
- Because `observatory.sqlite3` and its sidecars are untouched, rolling back
  any milestone is a pure Git revert with zero database rollback required.

## Artefacts and notes

### Planning reconnaissance evidence (2026-12-11, base `43b99cd`)

```plaintext
$ stat -c '%a %n' ~/.config/ishiban/github-app.pem
755 /home/leynos/.config/ishiban/github-app.pem
$ uv run --no-project --python 3.14 --with "httpx2>=2.18,<3" \
    --with "joserfc>=1.8,<2" \
    python -c "import httpx2, joserfc; print(httpx2.__version__, joserfc.__version__)"
2.18.1 1.8.0
```

Action required from operator before live `EP-M0` smoke test:

```bash
chmod 600 ~/.config/ishiban/github-app.pem
```

Example non-secret operator configuration (`~/.config/ishiban/config.toml`):

```toml
[github_app]
app_id = 6169224
api_base_url = "https://api.github.com"
```

*(Note: when `private_key_path` is omitted, Ishiban defaults directly to
`<config_directory>/github-app.pem`; relative paths are resolved against
`<config_directory>`, and `~` is not expanded inside `XDG_CONFIG_HOME`.)*

### Implementation evidence (2026-12-11)

`EP-M0` live feasibility probe (ephemeral script using `httpx2 2.18.1` +
`joserfc 1.8.0`, zero secrets emitted):

```plaintext
installations_status=200 count=1
installation id=191712288 account=leynos type=User selection=all
permissions={'actions': 'read', 'checks': 'read', 'code_quality': 'read',
  'contents': 'read', 'issues': 'read', 'metadata': 'read',
  'pull_requests': 'read', 'statuses': 'read'}
token_status=201 token_prefix=ghs_
rate_limit rest=12500/12500 graphql=12500/12500
```

Full gate verification summary:

```plaintext
make check-fmt     -> PASS (Biome + Ruff 0.16.8 + mdtablefix 0.6.1)
make typecheck     -> PASS (tsc --noEmit + ty 0.0.56)
make lint          -> PASS (Ruff, Interrogate 100%, Pylint 10.00/10,
                      DF12 Lints 10.00/10, Ambrleaks, Skylos, Vulture,
                      Nose duplication, yamllint, actionlint, Biome, Oxlint)
make test          -> PASS (Bun tests + 1,076 pytest passed, 5 snapshots passed)
make markdownlint  -> PASS
make nixie         -> PASS
make audit         -> PASS (0 vulnerabilities in bun audit + pip-audit)
```

## Interfaces and dependencies

### Authorized dependencies (`pyproject.toml`)

- `httpx2>=2.18,<3` (runtime): actively maintained continuation of `httpx`
  providing async HTTP/1.1 & HTTP/2 client support with strict timeouts,
  streaming byte guards, TLS verification, and `httpx2.MockTransport` for
  deterministic offline tests.
- `joserfc>=1.8,<2` (runtime): typed (`py.typed`), RFC-strict RS256 App JWT
  signing, upfront `RSAKey.import_key` / `is_private` / `key_ops` validation,
  `RSAKey.generate_key` test key helpers, and clock-injectable
  `JWTClaimsRegistry` backed by `cryptography`.

### Module ownership and public interfaces

Reuse policy: all GitHub API access in Ishiban (existing board PR lookups and
future Issue-to-Prompt / GIST Roadmap caches) must flow through
`ishiban.github_app_transport.GitHubAppTransport`. Parallel `gh` subprocesses
or separate JWT signers violate this design.

1. `ishiban/xdg_paths.py`:

```python
def select_xdg_directory(
    explicit: pathlib.Path | None,
    *,
    env_var: str,
    fallback_parts: tuple[str, ...],
    environ: cabc.Mapping[str, str],
    command_chain: cabc.Sequence[str],
    home: cabc.Callable[[], pathlib.Path] = pathlib.Path.home,
) -> pathlib.Path: ...
```

Plus convenience wrappers `select_state_directory`, `select_config_directory`,
and `select_cache_directory` delegating to `select_xdg_directory`.

1. `ishiban/github_app_config.py`:

```python
@dc.dataclass(frozen=True, slots=True)
class GitHubAppConfig:
    app_id: int
    api_base_url: str = "https://api.github.com"
    installation_id: int | None = None
    private_key_path: pathlib.Path | None = None


def load_github_app_config(
    config_directory: pathlib.Path,
    *,
    environ: cabc.Mapping[str, str],
) -> GitHubAppConfig | None: ...


def load_private_key(
    config: GitHubAppConfig,
    *,
    config_directory: pathlib.Path,
    environ: cabc.Mapping[str, str],
) -> RSAKey: ...
```

1. `ishiban/github_app_auth.py`:

```python
class InstallationInfo(msgspec.Struct, frozen=True):
    installation_id: int
    account_login: str
    account_type: str
    repository_selection: str
    is_suspended: bool


def build_app_jwt(
    app_id: int,
    private_key: RSAKey,
    *,
    now: int | None = None,
) -> str: ...


class InstallationTokenManager:
    async def list_installations(self) -> tuple[InstallationInfo, ...]: ...
    async def resolve_installation_id(self, owner: str) -> int: ...
    async def get_token(
        self, installation_id: int, *, force_refresh: bool = False
    ) -> str: ...
```

1. `ishiban/github_app_transport.py`:

```python
class GitHubRateLimitSnapshot(msgspec.Struct, frozen=True):
    remaining: int | None = None
    reset_at: str | None = None
    cost: int | None = None


class GitHubGraphQLResponse(msgspec.Struct, frozen=True):
    body: bytes
    rate_limit: GitHubRateLimitSnapshot


class GitHubRESTResponse(msgspec.Struct, frozen=True):
    status_code: int
    body: bytes
    etag: str | None
    rate_limit: GitHubRateLimitSnapshot


class GitHubAppTransport:
    async def execute_graphql(
        self,
        owner: str,
        query: str,
        *,
        variables: cabc.Mapping[str, object] | None = None,
    ) -> GitHubGraphQLResponse: ...

    async def get_rest(
        self,
        owner: str,
        path: str,
        *,
        etag: str | None = None,
    ) -> GitHubRESTResponse: ...

    async def read_pr_batch(
        self,
        urls: list[str],
        *,
        known_defaults: cabc.Mapping[str, str] | None = None,
    ) -> tuple[GitHubResult, int]: ...

    async def close(self) -> None: ...
```

1. Error hierarchy in `ishiban/github_app_errors.py` (or colocated in
   `ishiban/github_app_config.py` if total size stays well under 400 lines):
   `GitHubAppError` base with `GitHubAppAuthError` (`auth`),
   `GitHubNotInstalledError` (`not_installed`), `GitHubRateLimitError`
   (`rate_limited`, carrying optional `retry_after_seconds: int | None`), and
   `GitHubHTTPError` (`http`, carrying `status_code: int`). All diagnostic
   mappings emit fixed ADR 0011 category strings only.

## Revision note

- 2026-12-11: Initial draft authored on branch `github-app-transport` (based on
  `studio-remote-cache-design` `f141d68`) covering `ishiban-observatory` (App ID
  `6169224`, Device Flow disabled), `EP-M0`–`EP-M4`, and `VER-006`. Status set
  to `DRAFT` pending user approval before implementation.
- 2026-12-11: Replaced legacy `httpx` (`>=0.28,<1`) with `httpx2` (`>=2.18,<3`,
  verified at `2.18.1` on Python 3.14) and `PyJWT[crypto]` with `joserfc`
  (`>=1.8,<2`, verified at `1.8.0` on Python 3.14) across `Constraints`,
  `Tolerances`, `Decision log` (`D1`), `Verification plan` (`AXIOM-HTTPX2-TLS`,
  `AXIOM-JOSERFC-RS256`), `Plan of work`, and `Interfaces and dependencies`,
  and rebased onto updated `studio-remote-cache-design`. Remaining scope and
  milestone order are unchanged; status remains `DRAFT` awaiting user approval.
- 2026-12-11: Implemented `EP-M0`–`EP-M4`, added `D5`–`D6` for
  `ishiban/github_app_http.py` and `ishiban/api_routes.py`, recorded live
  `EP-M0` and full repository gate evidence, recorded the operator-authorized
  budget exception raising the code ceiling to 4,000 lines (33 files; net 2,810
  / churn 3,624 lines) with full spend and anti-duplication/anti-NIH
  accounting, and marked the ExecPlan `COMPLETE`.
