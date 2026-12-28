# Implement GitHub Issue-to-Prompt Studio

This ExecPlan (execution plan) is a living document. The sections `Constraints`,
`Tolerances (exception triggers)`, `Risks`, `Progress`,
`Surprises & discoveries`, `Decision log`, `Outcomes & retrospective`,
`Conformance basis`, and `Verification plan` must be kept up to date as work
proceeds.

Status: COMPLETE

Branch: `issue-to-prompt-studio`

Roadmap item: none (implements Capability 01, `REQ-001` through `REQ-006`,
`GAP-003`, `GAP-004`, remaining `GAP-006` cache binding, and `VER-001` through
`VER-006` from `docs/studio-remote-cache-design.md`, slices 1, 3, and 4).

## Purpose / big picture

Today, drafting a Lody agent prompt from a GitHub issue requires opening the
issue in a browser, running the `issue-to-prompt.js` userscript (which scrapes
rendered GitHub HTML back into Markdown), manually remembering repository
skills and Lody machine or role flags, and pasting the prompt into a terminal
`lody session create` command. Ishiban already observes Lody sessions on its
board and authenticates to GitHub over Hypertext Transfer Protocol Secure
(HTTPS) via the `ishiban-observatory` GitHub App installation transport
(`ishiban/github_app_*.py`), yet it has neither a disposable remote-data cache
nor a studio interface for turning GitHub issues into ready-to-run agent
prompts.

This plan delivers the **GitHub Issue → Prompt Studio** page (Capability 01 from
`reference/studio-mockups/issue-to-prompt.html` and
`docs/studio-remote-cache-design.md`) end to end while keeping Ishiban strictly
read-only (`GAP-005` defers mutating `lody session create` HTTP dispatch until
a dedicated write-boundary Architectural Decision Record (ADR) amends ADR 009).
After this plan is implemented, an operator can:

1. Start `ishiban serve` (optionally passing `--cache-directory <path>` in
   addition to `--state-directory` and `--config-directory`) and switch between
   the existing **Observatory** (`/`) and **Issue → Prompt Studio**
   (`/studio/issues`) in the top navigation bar without disrupting live
   observatory streams or synthetic demo isolation.
2. Browse and filter cached open GitHub issues across all repositories linked to
   the observed Lody workspace (`lody github list`), backed by a disposable
   Write-Ahead Logging (WAL) SQLite cache at
   `$XDG_CACHE_HOME/ishiban/remote-cache.sqlite3` and authenticated through
   `ishiban-observatory` installation access tokens (`ghs_*`). Repositories
   outside active installations display `not_installed` clearly without failing
   accessible siblings.
3. Select one issue or bundle multiple issues into a single prompt, inspect the
   issue brief, labels, detected Goal-Idea-Step-Task (GIST) roadmap anchors,
   and any CodeRabbit combined agent prompt extracted deterministically from
   raw comment Markdown (preserving `issue-to-prompt.js` v1.9.4 extraction and
   boilerplate-stripping rules).
4. Choose a workflow recipe (`ExecPlan + Implement`, `TDD Bug Fix`,
   `Stacked PR`, `Design Spike`, or `Codex / Issue-to-Prompt`), toggle skill
   and context chips (updating only the leading skill sentence so manual edits
   in the prompt editor are never overwritten), inspect live character and
   token estimates, and copy the compiled prompt.
5. Configure Lody dispatch flags against live cached workspace catalogues
   (`agent-role`, `machine` including online status and quota, `agent-config`,
   `project`, `mcp`, and existing parent sessions) under real `lody 0.118.1`
   precedence rules (`--worktree` enabled only for `--local-project`, and
   `--agent-role` overriding `--machine` / `--agent-config` / `--model`), then
   copy the exact shell-safe `lody session create ... --prompt-file - --json`
   invocation.

## Constraints

Hard invariants that must hold throughout implementation. Violation requires
stopping and escalating rather than working around the rule.

- **Read-only boundary (`REQ-005`, `GAP-005`, ADR 009, `AGENTS.md`):** Never
  implement HTTP `POST` task dispatch, `lody session create` execution, issue
  mutation, or journal writes in `ishiban serve`. The studio right rail builds
  and copies a validated CLI command and displays an explicit read-only
  boundary notice referencing `GAP-005`.
- **Collector-only observation journal (`REQ-001`, `REQ-005`, ADR 009):** Do
  not modify `observatory.sqlite3` schema, Alembic migrations (`migrations/`),
  `ishiban/collector*.py`, `ishiban/storage/journal_writer.py`,
  `ishiban/storage/activity_cache.py`, or `ishiban/storage/annotations.py`. All
  cached remote GitHub and Lody catalogue rows live exclusively in
  `$XDG_CACHE_HOME/ishiban/remote-cache.sqlite3`.
- **Disposable cache isolation (`REQ-001`, `VER-001`):** Deleting
  `$XDG_CACHE_HOME/ishiban/` must leave `observatory.sqlite3`,
  `.activity.sqlite3`, `.annotations.sqlite3`, `workspace.json`, and
  `interface-state.key` byte-unchanged; reopening the server must recreate a
  clean `remote-cache.sqlite3` at `schema_version = 1`.
- **Zero secrets in storage, responses, or logs (`REQ-006`, `VER-006`):**
  Private PEM keys, RS256 App JSON Web Tokens (JWTs), and `ghs_*` installation
  tokens must never be persisted to `remote-cache.sqlite3`, returned in Studio
  HTTP responses, or logged. `github_app_installations` stores non-secret
  routing and rate-limit metadata only.
- **Anti-NIH and anti-duplication reuse:** Reuse existing repository building
  blocks directly rather than duplicating them:
  - `ishiban.storage.database.create_engine` for WAL, `busy_timeout=5000`,
    `foreign_keys=ON`, and explicit SQLite transactions.
  - `ishiban.lody.read_json_object(..., allow_transport_logs=True)` for
    bounded Lody CLI execution and `[<workspaceId>] Remote Streams transport`
    line skipping (`GAP-003`).
  - `ishiban.xdg_paths.select_cache_directory` for `$XDG_CACHE_HOME/ishiban`.
  - `ishiban.github_app_transport.GitHubAppTransport` (`execute_graphql`,
    `get_rest`, `list_installations`) for bounded HTTPS GitHub App access.
- **No new runtime dependencies:** Python already ships `sqlalchemy`,
  `aiosqlite`, `msgspec`, `httpx2`, `joserfc`, `falcon`, and `cyclopts`;
  frontend already ships React 19, Effect v4 (`4.1.2`), Tailwind v4, daisyUI
  v5, Radix primitives, and `fast-check`. Adding any new Python or npm
  dependency requires stopping and escalating.
- **ADR 0011 diagnostic allowlist synchronization:** Every new warning logged
  by the remote cache or Studio adapters must be registered atomically across
  `docs/adrs/adr-0011-bounded-observability-for-lookups-and-recency.md` (dated
  amendment), `docs/developers-guide.md` Table 1, and
  `tests/diagnostic_assertions.py`, using fixed redacted category tokens only.
- **Preserved observatory board behaviour (`AGENTS.md`):** On `/`, the board
  retains its docked initially hidden inspector, horizontal scrolling while
  open, `12rem` sticky first column across every density, inert empty cells,
  `data-cursor` attribute, and synthetic Demo isolation.
- **Repository code and quality standards:** Keep every Python and TypeScript
  code file <= 400 lines (`AGENTS.md` and Pylint `max-module-lines = 400`),
  100% Python docstring coverage (`interrogate`), Python 3.14+ target, Effect
  v4 schemas at browser fetch boundaries, semantic keyboard-accessible HTML,
  en-GB-oxendict spelling in comments and prose, and all gates green
  (`make build-web`, `make check-fmt`, `make typecheck`, `make lint`,
  `make test`, `make markdownlint`, `make nixie`, `make audit`).
- **Handoff:** The user requested completion of the implementation in progress
  on 2026-12-12. The original size estimates are reconciled below.

## Tolerances (exception triggers)

All size budgets below are measured against comparison base
`github-app-transport` (`9b0c5f7`), excluding this ExecPlan file
(`docs/execplans/issue-to-prompt-studio.md`) from file-count and line budgets.
Exact counting command:

```bash
git diff --numstat 9b0c5f7..HEAD -- \
  ':!docs/execplans/issue-to-prompt-studio.md'
```

Category assignment uses whole-file classification by purpose:

- **Code:** `ishiban/**/*.py`, `scripts/**/*.py`, `src/**/*.ts`,
  `src/**/*.tsx`, `src/**/*.css`, `tests/**/*.py`, `tests/**/*.feature`,
  `tests/**/*.ts`, `tests/**/*.tsx`.
- **Configuration:** `pyproject.toml`, `package.json`, `typos.local.toml`,
  `typos.toml`.
- **Documentation:** `docs/**/*.md` excluding
  `docs/execplans/issue-to-prompt-studio.md`.

Historical budget calibration (recorded in `Context and orientation`): the
preceding `github-app-transport` ExecPlan initially budgeted 1,600 net code
lines / 24 files and required an operator-authorized raise to 4,000 lines (33
files; actual net 2,810 / churn 3,624) because mandatory 100% NumPy docstrings
accounted for 33% of new Python modules, 400-line module caps required clean
decompositions, and `VER-006` property/BDD tests added ~983 lines. Because this
plan spans both backend (disposable SQLite cache + Lody catalogues + GitHub
issue sync + pure prompt extractor + Falcon Studio routes) and frontend (three-
pane React Issue Studio + Effect v4 schemas + prompt/CLI builders + component
and `fast-check` tests), its initial budgets include explicit per-subsystem
headroom so realistic work does not trigger spurious escalations:

- **Files:** If implementation modifies or adds more than 48 non-ExecPlan
  files, stop and escalate.
- **Code:** If net lines of code exceed 5,200 lines (or churn exceeds 6,000
  lines), stop and escalate. Planned spend allocation:
  - Backend production (`ishiban/` + `scripts/release_package_files.py`, ~10
    new modules + 6 modified): ~2,000 net lines (including ~33% NumPy
    docstrings).
  - Backend verification (`tests/`, unit + SQLite contract + Hypothesis
    stateful/property + `pytest-bdd`): ~1,400 net lines.
  - Frontend production (`src/`, Effect schemas + pure prompt/CLI modules +
    three-pane Studio UI + semantic CSS): ~1,100 net lines.
  - Frontend verification (`tests/`, Testing Library accessibility +
    `fast-check` properties + demo isolation): ~700 net lines.
- **Configuration:** If configuration changes exceed 120 net lines (for
  example reviewed Nose duplication allowlist entries in `pyproject.toml` or
  narrow `typos.local.toml` entries), stop and escalate.
- **Documentation:** If documentation changes (excluding this ExecPlan) exceed
  350 net lines, stop and escalate.
- **Interface:** If a CLI flag beyond `--cache-directory` on `ishiban serve`, a
  new route outside `/api/v1/studio/*` and `/studio/issues`, or any mutating
  Lody/GitHub endpoint is needed, stop and escalate.
- **Dependencies:** If any new Python or npm runtime/dev dependency is
  required, stop and escalate.
- **Architecture:** If implementing this plan requires changing
  `observatory.sqlite3`, adding FTS5 virtual tables, or bypassing
  `GitHubAppTransport`, stop and escalate.
- **Iterations:** If any focused test suite or quality gate still fails after
  3 remediation attempts, stop and escalate.
- **Time:** If any single milestone takes more than 2 hours of active work,
  stop and escalate.
- **Ambiguity:** If live `EP-M0` probes reveal a `lody 0.118.1` JSON envelope
  or GitHub GraphQL pagination edge case that contradicts
  `docs/studio-remote-cache-design.md`, stop and document the options before
  implementing decoders.

## Risks

- **Risk:** `lody {agent-role,machine,agent-config,project,mcp} list --json`
  envelope shapes or pagination fields on `lody 0.118.1` may include optional
  or nullable fields not fully enumerated in the design summary. Severity:
  medium Likelihood: medium Mitigation: Run `EP-M0` read-only live probes of
  all six `lody` list commands and GitHub App GraphQL `repository.issues` /
  `comments` before writing any `msgspec` decoder, and tolerate additive
  unknown fields with `msgspec.Struct(forbid_unknown_fields=False)` while
  strictly validating `ok` and `workspaceId`.
- **Risk:** A workspace with 236 linked repositories (`leynos`) could trigger
  slow cold refreshes or secondary rate limits if the Studio tries to fetch
  issues for all 236 repositories eagerly on page open. Severity: high
  Likelihood: high Mitigation: Sync `github_app_installations` +
  `workspace_repositories` first, fetch issues **on demand for the selected
  repository** (or bounded batch of at most 10 repositories per explicit
  workspace refresh under `GitHubAppTransport`'s per-installation semaphore
  `max=2`), and serve cached rows immediately with stale-while-error fallback.
- **Risk:** `'selected'` GitHub App installations require calling
  `GET /installation/repositories` (paginated) to know which repositories are
  accessible; assuming `repository_selection == 'all'` for every installation
  would falsely mark inaccessible repos as `'accessible'`. Severity: medium
  Likelihood: medium Mitigation: Explicitly branch on `repository_selection`
  during installation sync: `'all'` maps every linked repo owned by
  `account_login` as `'accessible'`, whereas `'selected'` paginates
  `GET /installation/repositories` (bounded to 20 pages / 2,000 repos) and
  marks unlisted repos `'not_installed'`.
- **Risk:** Adding client-side view navigation (`/studio/issues`) in
  `src/main.tsx` could break existing board layout or task-annotation browser
  tests (`tests/board-layout.browser.test.ts`,
  `tests/task-annotations.browser.test.ts`). Severity: medium Likelihood: low
  Mitigation: Keep `/` rendering the identical Observatory layout and
  `data-cursor` attributes by default, preserve all existing
  `<nav className="data-mode">` controls and labels, and run the full
  `make test` suite (including Bun and pytest) at `EP-M5`.
- **Risk:** Porting `issue-to-prompt.js` v1.9.4's CodeRabbit extraction from
  HTML DOM queries to raw GitHub Markdown could misread nested `<details>`
  blocks, 4-backtick fences, or CRLF line endings. Severity: medium Likelihood:
  medium Mitigation: Implement a dedicated pure Markdown scanner in
  `ishiban/issue_prompt.py` with golden fixtures derived from real CodeRabbit
  comments and `issue-to-prompt.js` lines 40–101, plus Hypothesis property
  tests covering arbitrary Markdown wrappers, CRLF normalization, and
  boilerplate-stripping precedence.
- **Risk:** Shared `ishiban` quality gates (`max-module-lines = 400`,
  Interrogate 100%, Pylint/DF12 `max-args = 4`, Skylos, Vulture, Nose
  duplication, Oxlint DF12 rules, and `test_ci_distribution_gate.py`) will
  reject oversized modules, unregistered package files, or duplicated test
  scaffolding. Severity: low Likelihood: high Mitigation: Keep every module
  scoped below 350 lines from the start, register every new `ishiban/**/*.py`
  module in `scripts/release_package_files.py`, share mock fixtures cleanly,
  and run `make lint` at every milestone plateau.

## Progress

- [x] (2026-12-11 20:10Z) Surveyed `docs/studio-remote-cache-design.md`,
  `reference/studio-mockups/issue-to-prompt.html`,
  `ishiban-reference/issue-to-prompt.js` v1.9.4, `ishiban/lody.py`,
  `ishiban/storage/database.py`, `ishiban/api_routes.py`, `src/main.tsx`,
  `src/index.html`, `src/ui/board-theme.css`, ADR 009, ADR 011, and historical
  ExecPlan budgets (`initial-spike.md`, `github-app-transport.md`).
- [x] (2026-12-11 20:12Z) Created stacked branch `issue-to-prompt-studio` on
  top of `github-app-transport` (`9b0c5f7`) via `gh stack add`.
- [x] (2026-12-11 20:18Z) Authored pre-implementation ExecPlan in
  `docs/execplans/issue-to-prompt-studio.md` and indexed it in
  `docs/contents.md`.
- [x] 2026-12-12. User requested completion of the work in progress.
- [x] `EP-M0` Prototyping / feasibility probe of live `lody 0.118.1` catalogue
  commands and `ishiban-observatory` GraphQL issue/comment responses.
- [x] `EP-M1` Disposable `remote-cache.sqlite3` store (`12` `STRICT` tables,
  `cache_meta.github_app_id`, LRU eviction, corrupt-cache auto-reset) and
  `VER-001`–`VER-003` verification suite.
- [x] `EP-M2` Bounded Lody workspace catalogue readers (`github`, `machine`,
  `agent-config`, `agent-role`, `project`, `mcp`) reusing
  `ishiban.lody.read_json_object(..., allow_transport_logs=True)` and `VER-005`
  / `GAP-003` verification suite.
- [x] `EP-M3` Pure Markdown CodeRabbit prompt extractor
      (`ishiban/issue_prompt.py`,
  `VER-004`) and GitHub App installation/issue/comment read-through sync
  (`ishiban/studio_github.py`, completing `GAP-006` and `VER-006`).
- [x] `EP-M4` Read-only Falcon Studio API (`/api/v1/studio/*`),
      `--cache-directory`
  CLI option on `ishiban serve`, ADR 0011 diagnostic allowlist update,
  `scripts/release_package_files.py` registration, and `pytest-bdd` suite.
- [x] `EP-M5` React Issue-to-Prompt Studio page (`/studio/issues`), Effect v4
  schemas, prompt composer & `lody 0.118.1` CLI builder (`GAP-004`), Bun +
  Testing Library + `fast-check` tests, `make build-web`, documentation
  closure, and full repository quality gates.

## Surprises & discoveries

- **Observation:** `ishiban/lody.py` already implements
  `read_json_object(command, ..., allow_transport_logs=True)` with
  `TRANSPORT_LINE = re.compile(rb"\[[A-Za-z0-9_-]+\] Remote Streams transport (?:attached|detached)")`
  and `CatalogueFramer`, skipping leading and trailing Lody Remote Streams
  chatter while enforcing byte and timeout bounds. **Evidence:**
  `ishiban/lody.py` lines 30–180. **Impact:** Discharges `GAP-003` without
  writing a second JSON framing adapter; `EP-M0` only needs to verify that real
  `lody 0.118.1` chatter lines match `TRANSPORT_LINE`.
- **Observation:** `ishiban/storage/database.py:create_engine` already creates
  `sqlite+aiosqlite` async engines with `PRAGMA journal_mode=WAL`,
  `PRAGMA busy_timeout=5000`, `PRAGMA foreign_keys=ON`, and explicit `BEGIN`
  transactions. **Evidence:** `ishiban/storage/database.py` lines 23–62.
  **Impact:** `remote-cache.sqlite3` can reuse `create_engine` directly instead
  of duplicating SQLite engine configuration.
- **Observation:** `ishiban/api_routes.py:wire_routes` already serves static
  assets with
  `app.add_static_route("/", cfg.assets, fallback_filename="index.html")`, and
  `src/index.html` loads `/styles.css` and `/app.js` via root-relative paths.
  **Evidence:** `ishiban/api_routes.py` line 95 and `src/index.html` lines
  8–12. **Impact:** Browser SPA routing to `/studio/issues` works on hard
  reload with zero new Falcon HTML route handlers.
- **Observation:** `tests/documentation_examples.py` enforces that every fenced
  code block in `docs/users-guide.md` carries a `<!-- tested-example: ... -->`
  marker. **Evidence:** `tests/documentation_examples.py` line 101 (observed
  during `github-app-transport` delivery). **Impact:** Any new user-guide
  documentation for the Issue Studio or `--cache-directory` must use inline
  prose or a registered tested example.

## Decision log

- 2026-12-12. Serialize App binding before concurrent issue reads. A concurrent
  test reproduced a SQLite lock during two metadata writes. Repeated runs
  passed with one binding per service. A busy cache is preserved. Only a
  corrupt header, corrupt database or incompatible version triggers disposal.
- 2026-12-12. Keep session creation copy-only. The browser uses the existing
  snapshot for parent choices, with no session history or dispatch endpoint.
  Keep the primary issue stable while bundling to preserve command settings.

- **D1. Decision:** Scope this branch strictly to the **read-only** GitHub
  Issue-to-Prompt Studio (browsing, filtering, bundling, CodeRabbit prompt
  extraction, interactive prompt editing/copying, and validated copyable
  `lody session create` CLI preview) and keep live HTTP `POST` dispatch out of
  scope until a dedicated write-boundary ADR amends ADR 009 (`GAP-005`).
  **Rationale:** `AGENTS.md`, ADR 009, and `docs/studio-remote-cache-design.md`
  (`REQ-005`, `GAP-005`) explicitly prohibit task dispatch and session mutation
  without an accepted governance ADR. Shipping the complete read-only studio
  delivers immediate operator value (replacing `issue-to-prompt.js` HTML
  scraping with isolated GitHub App reads and live Lody catalogue validation)
  without violating any repository invariant. **Date/Author:** 2026-12-11 /
  planning agent.
- **D2. Decision:** Initialize only the 12 `STRICT` tables actively used by
  Capability 01 (`cache_meta`, `sync_watermarks`, `github_app_installations`,
  `github_repositories`, `workspace_repositories`, `github_issues`,
  `github_issue_comments`, `lody_machines`, `lody_agent_configs`,
  `lody_agent_roles`, `lody_projects`, `lody_mcp_servers`) in
  `remote-cache.sqlite3` at `schema_version = 1`, using the exact DDL from
  `docs/studio-remote-cache-design.md` §4.2. **Rationale:** Creating unused
  roadmap and transcript tables before Capabilities 02 and 03 exist would add
  dead DDL with no production readers or writers. Section 6.3 explicitly notes
  that `remote-cache.sqlite3` is disposable and later slices may add their
  tables cleanly by bumping `cache_meta.schema_version` (or via idempotent
  `CREATE TABLE IF NOT EXISTS`). **Date/Author:** 2026-12-11 / planning agent.
- **D3. Decision:** Reuse `ishiban.storage.database.create_engine`,
  `ishiban.lody.read_json_object(..., allow_transport_logs=True)`,
  `ishiban.xdg_paths.select_cache_directory`, and
  `ishiban.github_app_transport.GitHubAppTransport` directly across all new
  studio modules. **Rationale:** Eliminates Not Invented Here (NIH) and Nose
  duplication risk while inheriting battle-tested process reaping, WAL
  transactions, POSIX XDG rules, and RS256/installation-token bounds.
  **Date/Author:** 2026-12-11 / planning agent.
- **D4. Decision:** Split prompt processing cleanly across the trust boundary:
  Python (`ishiban/issue_prompt.py`) owns deterministic raw-Markdown CodeRabbit
  combined prompt extraction, boilerplate stripping, and GIST anchor detection
  (cached once in `github_issues`), while browser TypeScript
  (`src/ui/issue-studio/prompt-composer.ts` and `cli-builder.ts`) owns
  interactive recipe rendering, multi-issue bundling, non-destructive skill
  sentence updates, and `lody 0.118.1` CLI preview generation. **Rationale:**
  Extracting CodeRabbit prompts on sync makes them instantly available in
  cached ledger/detail responses without re-parsing large comment bodies on
  every render. Local skill toggles avoid a network round trip and preserve the
  text after the skill sentence (matching
  `issue-to-prompt.js:updatePromptSkillInstructions`). Both layers are pure and
  independently property-tested (`Hypothesis` in Python, `fast-check` in
  TypeScript). **Date/Author:** 2026-12-11 / planning agent.
- **D5. Decision:** Add client-side view switching in `src/ui/application.tsx`
  using History API path `/studio/issues` (with `/` remaining the Observatory),
  backed by Falcon's existing `fallback_filename="index.html"`, and provide an
  isolated synthetic Issue Studio demo dataset when `Demo` mode is active.
  **Rationale:** Supports native anchor links (including middle-click and page
  reload on `/studio/issues`), introduces zero new npm routing dependencies,
  preserves every existing Observatory selector and browser test on `/`, and
  honours `AGENTS.md`'s rule keeping synthetic demo data separate from live
  subscriptions and on-demand reads. **Date/Author:** 2026-12-11 / planning
  agent.
- **D6. Decision:** Expose query-parameterized issue detail
  (`GET /api/v1/studio/issue?repo=<owner/repo>&number=<int>`) alongside
  `GET /api/v1/studio/repositories`, `GET /api/v1/studio/issues`, and
  `GET /api/v1/studio/lody-catalogues`, with an explicit `?refresh=1` query
  flag and process-local single-flight coalescing per
  `(resource_kind, scope_key)`. **Rationale:** Mirrors Ishiban's established
  opaque-identity query-route convention (`GET /api/v1/session-detail`,
  `GET /api/v1/session-pull-requests`), avoids URL-encoded slash ambiguity in
  Falcon path templates for `owner/repo`, and guarantees rapid reloads never
  fan out duplicate GitHub HTTPS requests or Lody children. **Date/Author:**
  2026-12-11 / planning agent.

- 2026-12-28. Require a repository record before accepting issue writes,
  including an empty list. Without that row the writer cannot establish
  visibility or access.
- 2026-12-28. Commit issue detail, comments and the success watermark in one
  transaction. Revocation can then purge all three without a late success
  marker surviving.
- 2026-12-28. Require GitHub to confirm absence before returning 404 for a
  linked issue. A purge between commit and readback leaves the read unavailable
  and returns 503.
- 2026-12-28. Defer the remaining SQL and module separation to
  [PR #176](https://github.com/leynos/ishiban/pull/176), governed by ADR 0021
  in that branch. This change preserves the read-through exception.

## Outcomes & retrospective

The Studio is available at `/studio/issues`. The main route keeps the existing
board. The service reuses the GitHub App transport, Lody byte framer, XDG
helpers and async SQLite engine. The page coordinator in `issue-studio.tsx`
imports `Ledger` from `issue-ledger.tsx`. No new dependencies or journal
migrations were needed.

The inherited work already exceeded the estimate once tests were included. The
implementation retained the scoped tests, consolidated HTTP and command
fixtures, and split out response projection to keep every module within 400
lines. The original estimates above remain visible for calibration.

The following figures describe the earlier delivery snapshot before review
repairs. The comparison from `a3bdf70` excludes this plan and covers 50 files.
Code grew by 6,924 lines with 6,994 lines of churn. The backend and packaging
account for 3,773 net lines, browser code for 1,111 and tests for 2,040.
Configuration grew by 83 lines and documentation by 85. The original `9b0c5f7`
comparison also includes intervening GitHub App startup and tooltip changes. It
spans 58 files with 7,229 net code lines, 7,409 lines of code churn, 83 net
configuration lines and 95 net documentation lines. Both comparisons exceed the
planned code and file budgets. The last two files are the local and generated
spelling rules for Lody's literal `--catalog` option.

The complete local test gate passed with 1,106 Python tests, 266 Bun tests and
38 opt-in browser cases skipped by default. The build, formatting, type
checking, lint, Markdown, spelling, diagram and dependency audit gates also
passed. The audit covered published dependencies and skipped the local
unpublished Ishiban package.

The packaged page loaded 13 open issues from `leynos/ishiban` and exposed the
installation quota. The isolated journal digest was unchanged. Stopping the
server during a catalogue read exercised the three-second Uvicorn shutdown
deadline and cancelled the pending request. The read completed normally when
allowed to finish.

## Conformance basis

All symbol references and contracts below were inspected on base commit
`github-app-transport` (`9b0c5f7`).

| Artefact             | Source or path                                                                                                                   | Revision or version                                                                                                | Role                                                                                                                  |
| -------------------- | -------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------- |
| Base branch          | `github-app-transport`                                                                                                           | `9b0c5f7`                                                                                                          | Implemented `GitHubAppTransport`, `xdg_paths.py`, and current React board                                             |
| Remote cache design  | `docs/studio-remote-cache-design.md`                                                                                             | Updated on `9b0c5f7`                                                                                               | Authoritative SQLite DDL (§4.2), TTLs/bounds (Table 5), `REQ-001`–`REQ-006`, `GAP-003`–`GAP-006`, `VER-001`–`VER-006` |
| Studio HTML mockup   | `reference/studio-mockups/issue-to-prompt.html`                                                                                  | Committed on `43b99cd`                                                                                             | Visual and interactive requirements for Capability 01                                                                 |
| Reference userscript | `/data/leynos/Projects/ishiban-reference/issue-to-prompt.js`                                                                     | `1.9.4`                                                                                                            | Canonical CodeRabbit prompt extraction, boilerplate stripping, skill options, and preamble/post-implementation text   |
| Governing ADRs       | `docs/adrs/adr-0009-enrichment-command-query-boundary.md`, `docs/adrs/adr-0011-bounded-observability-for-lookups-and-recency.md` | [2026-12-27 amendment](../adrs/adr-0009-enrichment-command-query-boundary.md#2026-12-27-studio-read-through-cache) | Read-only boundary, collector-only journal, and fixed redacted warning allowlist                                      |
| Coding standards     | `AGENTS.md`, `docs/developers-guide.md`, `docs/documentation-style-guide.md`                                                     | Current on `9b0c5f7`                                                                                               | 400-line cap, 100% docstrings, Effect v4 / Tailwind v4 / daisyUI v5, en-GB-oxendict                                   |
| Local Lody CLI       | `lody`                                                                                                                           | `0.118.1`                                                                                                          | Target workspace catalogue and `lody session create` flag contract                                                    |

### Requirement and gap traceability

```plaintext
REQ-001 (Disposable XDG cache) + VER-001/002/003 -> EP-M1 -> tests/test_remote_cache.py, tests/test_remote_cache_properties.py
REQ-002/003 + GAP-003 + VER-005 (Lody catalogues) -> EP-M2 -> tests/test_studio_lody.py
REQ-002 + VER-004 (CodeRabbit Markdown extractor) -> EP-M3 -> tests/test_issue_prompt.py
REQ-003/006 + GAP-006 (cache_meta.github_app_id & purge) + VER-006 -> EP-M3 -> tests/test_studio_github.py
REQ-004/005 + ADR 0011 (Read-only API & --cache-directory) -> EP-M4 -> tests/test_studio_api.py, tests/test_issue_studio_behaviour.py
GAP-004 + Capability 01 UI (React Studio + lody 0.118.1 CLI rules) -> EP-M5 -> tests/issue-studio*.test.ts(x)
GAP-005 (Mutating dispatch) -> Explicitly deferred (read-only boundary notice in UI)
```

## Context and orientation

Relocate every modified symbol at any time with:

```bash
rg -n "create_engine|read_json_object|select_cache_directory|GitHubAppTransport|wire_routes|Application" ishiban/ src/
```

### Existing repository baseline (`9b0c5f7`)

- **XDG paths (`ishiban/xdg_paths.py`):** Already exports
  `select_state_directory`, `select_config_directory`, and
  `select_cache_directory` with strict POSIX non-expansion and
  `cyclopts.ValidationError` reporting. `ishiban/cli.py` currently uses
  `select_state_directory` and `select_config_directory`, but has not yet added
  `--cache-directory` to `serve`.
- **GitHub App HTTPS transport (`ishiban/github_app_*.py`):**
  `GitHubAppTransport` (`ishiban/github_app_transport.py`) already owns
  `list_installations()`, `execute_graphql(owner, query, variables=...)`,
  `get_rest(owner, path, etag=...)`, `read_pr_batch(...)`, and `close()`,
  enforcing per-installation concurrency `max=2`, single `401` retry, 2 MiB
  streaming body caps, and memory-only `ghs_*` token caching.
  `build_github_app_transport(config_directory)` in
  `ishiban/github_transport.py` returns `None` when `[github_app]` is
  unconfigured or raises `GitHubAppAuthError` on invalid/permissive keys.
- **Lody bounded subprocess reader (`ishiban/lody.py`):** Already exports
  `read_json_object(command, max_bytes=..., deadline_seconds=..., allow_transport_logs=True)`
  skipping `TRANSPORT_LINE` prelude/epilogue chatter while counting raw pipe
  bytes and reaping children cleanly via `ishiban/lody_process_cleanup.py`.
- **SQLite engine & Falcon API (`ishiban/storage/database.py`,
  `ishiban/api.py`, `ishiban/api_routes.py`):** `create_engine` configures async
  `sqlite+aiosqlite` WAL + `busy_timeout=5000` + `foreign_keys=ON`. `AppConfig`
  (`ishiban/api_routes.py`) holds `assets`, `workspace_slug`, `cookie_secret`,
  and `config_directory`; `Lifecycle` (`ishiban/api.py`) owns `process_startup`
  and `process_shutdown` for `Store` and bounded readers.
- **Browser application (`src/main.tsx`, `src/styles.css`, `src/ui/`):**
  `src/main.tsx` mounts `<Application />` with a top
  `<nav className="data-mode">` bar switching `Live · leynos` and
  `Demo data · 120 repositories`, rendering `<Board />` (defined across
  `src/ui/board*.tsx`). `scripts/build-web.mjs` compiles `src/styles.css` with
  Tailwind v4 (`ishiban-paper` daisyUI v5 theme in `src/ui/board-theme.css`)
  and bundles `src/main.tsx` into `ishiban/web/`.
- **Historical ExecPlan budget evidence:**
  - `docs/execplans/initial-spike.md` (unbounded POC) delivered the complete
    initial backend + React observatory across multiple milestones without an
    artificial line ceiling.
  - `docs/execplans/github-app-transport.md` initially budgeted 24 files and
    1,600 net code lines (2,200 churn) for a backend-only transport slice;
    actual delivery needed 33 files and 2,810 net code lines (3,624 churn,
    operator-authorized ceiling 4,000) largely because 100% NumPy docstrings
    made up 33% of new Python lines and 400-line module splits plus `VER-006`
    property/BDD tests added clean modular files. This plan's 48-file /
    5,200-net-line budget explicitly accounts for both backend and frontend
    layers from the outset.

## Verification plan

Implementation decomposition and verification obligations are co-designed so
each layer exposes pure, deterministic contracts testable offline without live
GitHub or Lody network calls.

### Axioms (external assumptions)

- **`AXIOM-SQLITE-STRICT`:** Host SQLite (`>= 3.37`; observed `3.50.2`)
  enforces `STRICT` table typing, `CHECK` constraints, `UNIQUE` keys,
  `PRAGMA foreign_keys = ON`, and `ON DELETE CASCADE` / `ON DELETE RESTRICT`
  inside `sqlite+aiosqlite` WAL connections.
- **`AXIOM-HTTPX2-APP-TRANSPORT`:** `GitHubAppTransport` (verified in
  `github-app-transport` `9b0c5f7`) enforces TLS, 2 MiB streaming cap, single
  `401` retry, RS256 JWT lifetime, and per-installation concurrency `max=2`.
- **`AXIOM-LODY-CLI-0118`:** `lody 0.118.1` read-only list commands emit JSON
  envelopes containing `ok` and `workspaceId` (optionally framed by
  `[<workspaceId>] Remote Streams transport attached/detached` lines), and
  `lody session create` accepts `--worktree` only with `--local-project` while
  `--agent-role` overrides `--machine` / `--agent-config` / `--model`.
- **`AXIOM-BROWSER-CLIPBOARD`:** Browser clipboard copy delegates to
  `navigator.clipboard.writeText` with graceful status feedback when
  unavailable in non-secure contexts.

### Invariants and lemmas

| ID                                        | Obligation                                                                                                                                                                                                                                                                                                                                                                                                                                    | Verification method                                                                                     | Planned artefact & command                                                                                   | Non-vacuity & negative control                                                                                                                                                                                                                                      |
| ----------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `INV-CACHE-ISOLATION` (`VER-001`)         | Deleting `$XDG_CACHE_HOME/ishiban` and reopening leaves `$XDG_STATE_HOME/ishiban` files byte-identical and recreates `remote-cache.sqlite3` at `schema_version = 1`; corrupt SQLite bytes trigger safe quarantine/reset and log `Remote cache reset category=storage`.                                                                                                                                                                        | Integration tests on real `tmp_path` XDG roots                                                          | `tests/test_remote_cache.py` (`uv run pytest tests/test_remote_cache.py`)                                    | Negative control: write corrupt header bytes to `remote-cache.sqlite3`, confirm automatic reset succeeds and emits the exact ADR 0011 warning while `observatory.sqlite3` SHA-256 stays unchanged.                                                                  |
| `INV-STRICT-SCHEMA` (`VER-002`)           | Every `STRICT` type, `CHECK` constraint, `UNIQUE` key, `ON DELETE CASCADE`, and `ON DELETE RESTRICT` across all 12 tables rejects malformed states (for example `access_status = 'accessible'` with `installation_id IS NULL`, or `coderabbit_prompt_markdown IS NOT NULL` with `coderabbit_comment_id IS NULL`).                                                                                                                             | Parameterized SQLite constraint contract suite against real DDL                                         | `tests/test_remote_cache.py` (`uv run pytest tests/test_remote_cache.py -k constraint`)                      | Every constraint has one valid witness row and one rejected `sqlite3.IntegrityError` negative control.                                                                                                                                                              |
| `INV-LRU-CAP` (`VER-003`)                 | Under arbitrary issue/comment insert, access, and upsert sequences, cached `github_issues` rows never exceed the configured cap (production 5,000; test cap 8), LRU evicts oldest `last_accessed_at` rows first, and cascade deletes leave zero orphan `github_issue_comments`.                                                                                                                                                               | Hypothesis stateful property test (`RuleBasedStateMachine`) over real SQLite                            | `tests/test_remote_cache_properties.py` (`uv run pytest tests/test_remote_cache_properties.py`)              | Seeded fault: skipping LRU pruning violates the row-cap assertion; state machine explicitly exercises inserts, updates, reads (touching `last_accessed_at`), and cap overflow evictions.                                                                            |
| `INV-APP-PURGE` (`GAP-006`, `VER-006`)    | Changing `github_app_id` or revoking/suspending an installation unlinks affected `github_repositories` (`installation_id = NULL`, `access_status = 'not_installed'` / `'suspended'`) and purges cached private-repository issues and comments transactionally before deleting removed installations; zero key/JWT/`ghs_*` bytes appear in `remote-cache.sqlite3` or logs.                                                                     | Unit + integration tests with `httpx2.MockTransport` and raw SQLite/log byte scans                      | `tests/test_studio_github.py` (`uv run pytest tests/test_studio_github.py`)                                  | Negative controls: public repo rows survive unlink if desired or private repo issues vanish completely; switching `app_id` from `6169224` to `7777777` purges private cached rows; raw DB file scan asserts `b"BEGIN RSA"`, `b"ghs_"`, and JWT segments are absent. |
| `INV-LODY-FRAMING` (`GAP-003`, `VER-005`) | Lody catalogue adapters skip leading/trailing `[<ws>] Remote Streams transport` lines, enforce 30 s / 4 MiB / max-2 concurrency caps, reject foreign `workspaceId` or `ok != true`, and leave cached rows untouched on failure.                                                                                                                                                                                                               | Dedicated child-process framing tests (chunked chatter, delayed EOF, cancellation) + `cmd-mox` fixtures | `tests/test_studio_lody.py` (`uv run pytest tests/test_studio_lody.py`)                                      | Negative controls: foreign `workspaceId`, non-transport garbage prelude, and oversized output raise `ProtocolError` and preserve previously cached workspace catalogues.                                                                                            |
| `INV-CODERABBIT-EXTRACT` (`VER-004`)      | Pure Markdown extractor locates `"All AI agent prompts combined"` or `"Prompt to implement full plan"` inside `<details><summary>` fences (ignoring per-phase prompts), strips Traycer `Import In IDE` and CodeRabbit boilerplate (`💡 User Tips`, `## Implementation Steps`, `### 🚀 Next Steps`), normalizes CRLF, and extracts dotted GIST anchors deterministically.                                                                      | Golden fixtures ported from `issue-to-prompt.js` v1.9.4 + Hypothesis property tests                     | `tests/test_issue_prompt.py` (`uv run pytest tests/test_issue_prompt.py`)                                    | Negative controls: per-phase `<details>` summary returns `None`; missing fence returns `None`; malformed HTML inside Markdown never raises; Hypothesis verifies idempotence and boilerplate absence.                                                                |
| `INV-CLI-PRECEDENCE` (`GAP-004`)          | Browser `lody session create` builder emits `--worktree` **only** when a `local` project is selected (`--local-project`), emits `--parent` instead of `--repo`, `--local-project`, `--worktree` and `--branch` when a parent session is chosen, omits `--machine` / `--agent-config` when `--agent-role` is selected (matching `lody 0.118.1`), and single-quotes every shell argument safely against `$()`, backticks, quotes, and newlines. | `fast-check` property tests + named examples                                                            | `tests/issue-studio-cli.test.ts` (`bun test tests/issue-studio-cli.test.ts`)                                 | Negative controls: arbitrary titles with `$(rm -rf /)`, `'`, `` ` ``, and `\n` never escape single-quote shell boundaries; selecting `--repo` + worktree never emits `--worktree`.                                                                                  |
| `L-SINGLE-FLIGHT` & `L-STALE-WHILE-ERROR` | Concurrent API reads for the same `(resource_kind, scope_key)` execute one upstream call; upstream failures (`deadline`, `http`, `auth`, `not_installed`, `rate_limited`, `cli`, `protocol`) record backoff in `sync_watermarks` and return `200 OK` stale cache when warm or `503` typed envelope when cold.                                                                                                                                 | Async concurrency tests (`asyncio.gather` + barrier) + API route tests                                  | `tests/test_studio_api.py`, `tests/test_studio_linked.py` and `tests/test_studio_backoff.py`                 | Negative controls: two overlapping requests with an explicit `asyncio.Event` gate verify upstream call count == `1`; injected `GitHubRateLimitError` serves warm cached rows with `freshness: "stale"` and `errorCategory: "rate_limited"`.                         |
| `L-SKILL-EDIT-PRESERVE`                   | Toggling skill chips in the Issue Studio updates only the leading `Please load the ... skill(s).` sentence (matching `issue-to-prompt.js:updatePromptSkillInstructions`) and never destroys subsequent manual edits in the textarea.                                                                                                                                                                                                          | `fast-check` property tests + React Testing Library interaction tests                                   | `tests/issue-studio-composer.test.ts`, `tests/issue-studio.test.tsx` (`bun test tests/issue-studio*.test.*`) | Negative controls: random user-authored paragraphs appended to the editor survive arbitrary skill-toggle sequences byte-for-byte; deleting the leading sentence re-inserts it cleanly at the top.                                                                   |
| `INV-READONLY-BOUNDARY` (`GAP-005`)       | No Studio route accepts mutating `POST`/`PUT`/`DELETE` dispatch commands; `observatory.sqlite3` cursor and rows remain byte-unchanged across every Studio request; Demo mode executes zero `fetch` requests to `/api/v1/studio/*`.                                                                                                                                                                                                            | `pytest-bdd` behavioural scenarios + Testing Library fetch-spy test                                     | `tests/test_issue_studio_behaviour.py`, `tests/issue-studio.test.tsx`                                        | Negative controls: `POST /api/v1/studio/issues` returns `405 Method Not Allowed`; toggling Demo mode asserts `fetch` call count == `0`.                                                                                                                             |

### Behavioural specification (`tests/features/issue_studio.feature`)

```gherkin
Feature: Read-only GitHub Issue-to-Prompt Studio
  As an Ishiban operator
  I want to browse cached GitHub issues and Lody dispatch catalogues
  So that I can draft invariant-aware agent prompts without hitting personal GitHub quotas

  Scenario: Cached open issues and CodeRabbit combined prompts load via GitHub App
    Given an isolated observatory state, config, and cache directory
    And the GitHub App installation serves repository "leynos/ishiban" with an open issue and CodeRabbit combined prompt
    When the studio requests issues for "leynos/ishiban" and opens the issue detail
    Then the API returns the cached issue with extracted CodeRabbit prompt markdown
    And the observation journal cursor remains unchanged
    And no private key or installation token bytes appear in the cache database or logs

  Scenario: Uninstalled repository reports not_installed without breaking accessible repositories
    Given linked repositories "leynos/ishiban" and "external-org/private-tool"
    And the GitHub App is installed only on "leynos"
    When the studio refreshes repositories
    Then "leynos/ishiban" reports access status "accessible"
    And "external-org/private-tool" reports access status "not_installed"

  Scenario: Upstream rate limit serves stale cached issues with degraded freshness
    Given cached issues already exist for "leynos/ishiban"
    And the GitHub App transport returns a primary rate limit refusal on refresh
    When the studio requests a refresh of issues for "leynos/ishiban"
    Then the API returns HTTP 200 with freshness "stale" and error category "rate_limited"
    And the cached issue list remains intact

  Scenario: Switching GitHub App ID purges cached private-repository issues
    Given cached issues exist for private repository "leynos/secret-repo" under app ID 6169224
    When the configured GitHub App ID changes to 7777777
    Then cached issues for "leynos/secret-repo" are purged before new requests serve data

  Scenario: Corrupt remote cache recovers automatically without touching observatory state
    Given a valid observatory journal and a corrupted remote-cache.sqlite3 file
    When the studio initializes its remote cache
    Then the cache resets cleanly and logs "Remote cache reset category=storage"
    And the observatory journal remains byte-identical
```

## Plan of work

Implementation proceeds through six coherent milestones (`EP-M0`–`EP-M5`). Each
milestone ends in a passing, lint-clean plateau and follows Red-Green-Refactor.

### `EP-M0` Prototyping / feasibility probe (live read-only contract check)

**Assigned requirements/gaps:** De-risk `AXIOM-LODY-CLI-0118`, `GAP-003`, and
GitHub App GraphQL `repository.issues` + `comments` query shape before writing
decoders.

1. Run an ephemeral, read-only Python probe (never committed) invoking:
   - `ishiban.lody.read_json_object` with `allow_transport_logs=True` against
     `lody github list`, `lody machine list --all-pages`,
     `lody agent-config list --all-pages`, `lody agent-role list --all-pages`,
     `lody project list --catalog --all-pages`, and
     `lody mcp list --all-pages` (using `--workspace leynos --json`).
   - Print only top-level keys, item counts, and sanitized field names (zero
     private repo names, tokens, or personal data).
   - If the operator has run `chmod 600 ~/.config/ishiban/github-app.pem` and
     configured `~/.config/ishiban/config.toml`, run one read-only
     `GitHubAppTransport.execute_graphql` query fetching `issues(first: 2,
     states: OPEN)` on `leynos/ishiban` to confirm wire field names and
     `rateLimit` response fields.
2. **Decision criterion:** If all six `lody` commands frame cleanly through
   `read_json_object(..., allow_transport_logs=True)` and match expected keys,
   proceed directly to `EP-M1`. If any command emits an unframed prelude line
   not matched by `TRANSPORT_LINE`, record the exact pattern in
   `Surprises & discoveries` and extend `TRANSPORT_LINE` narrowly in `EP-M2`.
3. **Recovery:** Probe writes nothing to the repo or databases.

### `EP-M1` Disposable `remote-cache.sqlite3` store (`VER-001`–`VER-003`)

**Assigned requirements/gaps:** `REQ-001`, `VER-001`, `VER-002`, `VER-003`.

1. **Red:** Add `tests/test_remote_cache.py` and
   `tests/test_remote_cache_properties.py` specifying:
   - Cache creation at `$XDG_CACHE_HOME/ishiban/remote-cache.sqlite3` with
     `0o700` directory mode and `schema_version = 1`.
   - Deleting the cache directory leaves state files byte-identical and
     recreates an empty schema cleanly (`VER-001`).
   - Corrupt database bytes trigger automatic quarantine/removal, clean
     recreation, and one redacted `Remote cache reset category=storage`
     warning.
   - Positive witness + negative `sqlite3.IntegrityError` control for every
     `STRICT`/`CHECK`/`UNIQUE`/FK constraint across all 12 tables (`VER-002`).
   - Hypothesis `RuleBasedStateMachine` proving LRU row-cap preservation and
     zero orphan comments (`VER-003`).
   - `github_app_id` binding in `cache_meta` and transactional private-repo
     purge when `app_id` changes (`GAP-006`).
2. **Green:**
   - Create `ishiban/storage/remote_cache_schema.py` holding
     `SCHEMA_VERSION = 1`
     and the 12 validated `STRICT` DDL statements from
     `docs/studio-remote-cache-design.md` §4.2 (`cache_meta`,
     `sync_watermarks`, `github_app_installations`, `github_repositories`,
     `workspace_repositories`, `github_issues`, `github_issue_comments`,
     `lody_machines`, `lody_agent_configs`, `lody_agent_roles`,
     `lody_projects`, `lody_mcp_servers`).
   - Create `ishiban/storage/remote_cache.py` (`RemoteCacheStore`) reusing
     `ishiban.storage.database.create_engine`, implementing `initialize()`,
     `close()`, corrupt-DB recovery (`Remote cache reset category=storage`),
     `ensure_github_app_id(app_id)` (purging private-repo rows on change),
     `sync_watermarks` read/write/backoff helpers, and LRU issue pruning
     (default cap `MAX_CACHED_ISSUES = 5_000`, `MAX_COMMENTS_PER_ISSUE = 50`,
     `MAX_MARKDOWN_BYTES = 262_144` with UTF-8 boundary truncation).
   - Keep both modules cleanly below 380 lines; add read/write repository
     helpers in `ishiban/storage/remote_cache_queries.py` if needed so no
     module approaches 400 lines.
3. **Refactor & plateau check:** Run focused tests, `make typecheck`, and
   `make lint`.

### `EP-M2` Bounded Lody workspace catalogue readers (`GAP-003`, `VER-005`)

**Assigned requirements/gaps:** `REQ-002`, `REQ-003`, `GAP-003`, `VER-005`.

1. **Red:** Add `tests/test_studio_lody.py` testing:
   - `msgspec` decoding and `workspaceId` verification for all six Lody list
     envelopes (`github`, `machine`, `agent-config`, `agent-role`, `project`,
     `mcp`).
   - Dedicated child-process fixtures emitting chunked `[<ws>] Remote Streams
     transport attached/detached` chatter, delayed EOF, oversized output (>
     4 MiB), garbage prelude, and cancellation cleanup.
   - `cmd-mox` fixtures verifying atomic workspace-slice replacement in
     `RemoteCacheStore` and retention of previously cached rows on CLI failure
     with redacted `cli`/`protocol`/`deadline` watermark recording.
2. **Green:**
   - Create `ishiban/studio_lody.py` with typed `msgspec.Struct` decoders for
     the six `lody` list responses and `StudioLodyReader` wrapping
     `ishiban.lody.read_json_object(…, max_bytes=4_194_304,
     deadline_seconds=30.0, allow_transport_logs=True)` behind a dedicated
     `asyncio.Semaphore(2)` (independent of the collector's Lody budget).
   - Provide `sync_workspace_repositories(workspace_id, workspace_selector)`
     and `sync_dispatch_catalogues(workspace_id, workspace_selector)` writing
     atomically to `RemoteCacheStore` with 30-min (repos) and 10-min
     (catalogues) TTL watermarks and exponential backoff on error.
3. **Refactor & plateau check:** Run `tests/test_studio_lody.py`,
   `make typecheck`, and `make lint`.

### `EP-M3` Pure CodeRabbit extractor & GitHub App issue sync (`VER-004`, `GAP-006`, `VER-006`)

**Assigned requirements/gaps:** `REQ-002`, `REQ-003`, `REQ-006`, `GAP-006`
(final completion), `VER-004`, `VER-006`.

1. **Red:**
   - Add `tests/test_issue_prompt.py` with golden fixtures matching
     `issue-to-prompt.js` v1.9.4 lines 40–101 and Hypothesis property tests
     verifying:
     - Extraction of `"All AI agent prompts combined"` and
       `"Prompt to implement full plan"` `<details><summary>` fenced prompts
       (rejecting per-phase summaries and missing fences).
     - Stripping of Traycer `## Import In IDE` + following link paragraph,
       `For best results, initiate chat on the files or code changes.` tips,
       and CodeRabbit boilerplate (`💡 User Tips`, `## Implementation Steps`,
       `### 🚀 Next Steps`).
     - Deterministic extraction of dotted GIST roadmap anchors (for example
       `4.2.1`, `16.2.3`) from titles/bodies.
     - UTF-8-safe 256 KiB truncation helper (`truncate_utf8_bytes`).
   - Add `tests/test_studio_github.py` using `httpx2.MockTransport` (reusing
     `make_github_app_mock_transport` from `tests/test_github_pr_support.py`)
     proving:
     - Installation reconciliation for both `'all'` and `'selected'`
       installations (paginated `GET /installation/repositories`), setting
       `access_status = 'accessible' | 'not_installed' | 'suspended'` and
       purging private-repo issues on installation removal or `app_id` change.
     - Open issue listing via installation-partitioned GraphQL (`states: OPEN`,
       `orderBy: {field: UPDATED_AT, direction: DESC}`) plus single-repo
       conditional REST `ETag` (`304 Not Modified` extends TTL without
       rewriting rows).
     - Lazy `comments(last: 20)` fetch on issue open, persisting extracted
       `coderabbit_prompt_markdown` + `coderabbit_comment_id` and
       `has_combined_agent_prompt`.
     - Zero private-key / JWT / `ghs_*` bytes in `remote-cache.sqlite3` or
       captured warning logs.
2. **Green:**
   - Create `ishiban/issue_prompt.py` (pure functions, zero I/O, < 250 lines).
   - Create `ishiban/studio_github.py` (`StudioGitHubSync`) reusing
     `GitHubAppTransport`, persisting non-secret installation/quota metadata,
     issue rows, comments, and `sync_watermarks` into `RemoteCacheStore`.
3. **Refactor & plateau check:** Run `tests/test_issue_prompt.py`,
   `tests/test_studio_github.py`, `make typecheck`, and `make lint`.

### `EP-M4` Read-only Falcon Studio API, CLI `--cache-directory`, & ADR 0011

**Assigned requirements/gaps:** `REQ-001`–`REQ-006`, ADR 009, ADR 011.

1. **Red:**
   - Add `tests/test_studio_api.py` covering all four read-only routes
     (`GET /api/v1/studio/repositories`, `GET /api/v1/studio/issues`,
     `GET /api/v1/studio/issue?repo=&number=`,
     `GET /api/v1/studio/lody-catalogues`), single-flight coalescing
     (`L-SINGLE-FLIGHT`), stale-while-error (`200` warm / `503` cold),
     input validation (`400` on invalid `repo` or non-positive `number`),
     method rejection (`405` on `POST`), `--cache-directory` CLI resolution on
     `serve`, and `Lifecycle` shutdown closing `RemoteCacheStore` and shared
     `GitHubAppTransport`.
   - Add `tests/features/issue_studio.feature` and
     `tests/test_issue_studio_behaviour.py` exercising all five Gherkin
     scenarios above and asserting exact ADR 0011 diagnostic redaction.
2. **Green:**
   - Create `ishiban/studio_service.py` (`StudioService`) coordinating
     single-flight `asyncio.Task` coalescing per `(resource_kind, scope_key)`,
     read-through cache + stale-while-error fallback, and clean resource close.
   - Create `ishiban/studio_api.py` exposing the four read-only Falcon ASGI
     resources under `/api/v1/studio/*` with strict camelCase JSON responses.
   - Wire `cache_directory` into `AppConfig` (`ishiban/api_routes.py`),
     `Lifecycle` (`ishiban/api.py`), and `ishiban serve --cache-directory`
     (`ishiban/cli.py`, using `select_cache_directory`).
   - Register all new `ishiban/**/*.py` modules in
     `scripts/release_package_files.py`.
   - Coordinate new fixed redacted warning messages atomically across
     `docs/adrs/adr-0011-bounded-observability-for-lookups-and-recency.md`
     (dated amendment), `docs/developers-guide.md` Table 1, and
     `tests/diagnostic_assertions.py`:
     - `Remote cache reset category=storage` (`ishiban.storage.remote_cache`)
     - `Studio GitHub sync unavailable category=deadline|protocol|auth|not_installed|rate_limited|http|storage`
       (`ishiban.studio_service`)
     - `Studio Lody catalogue unavailable category=deadline|protocol|cli|storage`
       (`ishiban.studio_service`)
3. **Refactor & plateau check:** Run `tests/test_studio_api.py`,
   `tests/test_issue_studio_behaviour.py`, `tests/test_ci_distribution_gate.py`,
   `make typecheck`, and `make lint`.

### `EP-M5` React Issue-to-Prompt Studio page & documentation closure

**Assigned requirements/gaps:** Capability 01 UI
(`reference/studio-mockups/issue-to-prompt.html`), `GAP-004`,
`L-SKILL-EDIT-PRESERVE`, `INV-CLI-PRECEDENCE`, `INV-READONLY-BOUNDARY`.

1. **Red:**
   - Add `tests/issue-studio-cli.test.ts` (`fast-check` + named cases) for
     `lody 0.118.1` CLI builder (`--worktree` only for `local` projects,
     `--agent-role` override precedence, shell single-quoting safety).
   - Add `tests/issue-studio-composer.test.ts` (`fast-check` + named cases) for
     all five recipes (`execplan`, `tdd`, `stacked`, `spike`, `codex`),
     multi-issue bundling, CodeRabbit prompt inclusion, and non-destructive
     skill-sentence updates (`L-SKILL-EDIT-PRESERVE`).
   - Add `tests/issue-studio.test.tsx` (React Testing Library +
     `@testing-library/user-event`)
     testing three-pane layout, repo/label/search filters, multi-issue bundle
     selection, issue detail fetch + Effect v4 schema validation, CodeRabbit
     prompt indicator, live editor + `Reset template` + `Copy prompt`,
     `Copy CLI command`, degraded/stale banner, read-only `GAP-005` boundary
     notice, keyboard accessibility, and zero live fetches in Demo mode.
   - Add `tests/app-navigation.test.tsx` confirming switching between
     `Observatory` (`/`) and `Issue → Prompt` (`/studio/issues`) preserves
     board behaviour and Live/Demo isolation.
2. **Green:**
   - Create `src/studio-contracts.ts` defining Effect v4 schemas for all four
     `/api/v1/studio/*` response payloads and fetch helpers.
   - Create cohesive modules under `src/ui/issue-studio/` (each <= 350 lines):
     - `prompt-composer.ts` (recipes, `ISSUE_CONTEXT_SKILL_OPTIONS`,
       `slugifyIssueTitle`, `buildSkillInstructions`,
       `updatePromptSkillInstructions`, `buildStudioPrompt`, token/char count).
     - `cli-builder.ts` (`lody 0.118.1` flag validation, `shellSingleQuote`,
       `buildLodyCreateCommand`).
     - `issue-studio-demo.ts` (isolated synthetic issues and Lody catalogues
       for Demo mode, never touching live `/api/v1/studio/*`).
     - `issue-ledger.tsx` (left rail: repo/label/search filters, access-status
       badges, multi-issue checkboxes, bundle banner, refresh control).
     - `issue-composer.tsx` (centre pane: issue brief, CodeRabbit combined
       prompt badge, recipe switcher, skill & context toggle chips, editable
       prompt textarea, live char/token metrics, `Reset template`, `Copy prompt`).
     - `dispatch-builder.tsx` (right rail: live Lody role/machine/project/
       config/parent selectors, `GAP-004` precedence guards, CLI preview,
       `Copy CLI command`, explicit read-only `GAP-005` notice).
     - `issue-studio.tsx` (state coordination, lazy detail fetch, stale/error
       banners, Demo/Live switch) and `issue-studio.css` (imported by
       `src/styles.css`, matching `ishiban-paper` tokens and responsive layout).
   - Update `src/ui/application.tsx` to add clean `Observatory` (`/`) and
     `Issue → Prompt` (`/studio/issues`) navigation links in `<nav>` with
     History API `pushState` / `popstate` sync while preserving all existing
     Observatory behaviour and tests.
   - Build packaged bundle via `make build-web`.
3. **Documentation closure & full gates:**
   - Update `docs/users-guide.md` (document `--cache-directory`, switching to
     `Issue → Prompt Studio`, read-only boundary, and disposable cache reset —
     using inline prose with zero unmarked code fences).
   - Update `docs/repository-layout.md` (list new `ishiban/` and
     `src/ui/issue-studio/` modules and `$XDG_CACHE_HOME/ishiban/`).
   - Update `docs/studio-remote-cache-design.md` (reconcile `GAP-003`,
     `GAP-004`, `GAP-006`, and slices 1, 3, and 4 as implemented).
   - Update this ExecPlan (`Status: COMPLETE`, `Progress`, `Decision log`,
     `Outcomes & retrospective` with exact spend and anti-duplication/anti-NIH
     accounting, `Artefacts and notes`, and `Revision note`).
   - Run the complete gate sequence below and verify exit code `0`.

## Concrete steps

All commands run from `/data/leynos/Projects/ishiban`.

```bash
# Milestone Red-Green focused loops
uv run pytest tests/test_remote_cache.py tests/test_remote_cache_properties.py
uv run pytest tests/test_studio_lody.py
uv run pytest tests/test_issue_prompt.py tests/test_studio_github.py
uv run pytest tests/test_studio_api.py tests/test_issue_studio_behaviour.py
bun test tests/issue-studio-cli.test.ts tests/issue-studio-composer.test.ts tests/issue-studio.test.tsx tests/app-navigation.test.tsx

# Full repository verification sequence (required before completion)
set -euo pipefail
make build-web
make fmt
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

1. **Automated suites:** `make test` passes every existing and new Python unit,
   SQLite contract, Hypothesis stateful/property, `pytest-bdd`, Bun, React
   Testing Library, and `fast-check` test with zero unexpected-warning
   violations under `tests/diagnostic_assertions.py`.
2. **Quality, build, and security gates:** `make build-web`, `make check-fmt`,
   `make typecheck`, `make lint` (including Ruff, Interrogate 100%, Pylint,
   DF12 Python Lints, Ambrleaks, Skylos, Vulture, Nose duplication, Biome,
   Oxlint, and workflow linters), `make markdownlint`, `make nixie`, and
   `make audit` all exit `0`.
3. **Interactive operator check:** Starting `uv run ishiban serve`, opening
   `http://127.0.0.1:8765/studio/issues`, selecting a linked repository,
   picking or bundling issues, toggling skills/recipes, editing the prompt,
   selecting a Lody role or machine/project, and copying the prompt or CLI
   command works smoothly without mutating `observatory.sqlite3` or invoking
   `gh`. Switching to `Demo` mode displays synthetic issues with zero live
   network traffic.

## Idempotence and recovery

- Every unit, property, BDD, and React test runs against `pytest`'s `tmp_path`
  or in-memory mocks (`httpx2.MockTransport`, `cmd-mox`, Happy DOM), making
  repeated runs deterministic and offline-safe.
- `remote-cache.sqlite3` is strictly disposable: deleting
  `$XDG_CACHE_HOME/ishiban/remote-cache.sqlite3*` recovers from any cache
  corruption or schema change without affecting `observatory.sqlite3` or
  `.annotations.sqlite3`.
- Because `observatory.sqlite3` and `migrations/` are untouched, rolling back
  any milestone is a pure Git revert.

## Artefacts and notes

### Planning reconnaissance evidence (2026-12-11, base `9b0c5f7`)

```plaintext
$ git branch --show-current
issue-to-prompt-studio
$ rg -n "TRANSPORT_LINE|def read_json_object" ishiban/lody.py
30:TRANSPORT_LINE = re.compile(
155:async def read_json_object(
$ rg -n "def create_engine" ishiban/storage/database.py
23:def create_engine(database_url: str | URL) -> AsyncEngine:
$ rg -n "fallback_filename" ishiban/api_routes.py
95:        app.add_static_route("/", cfg.assets, fallback_filename="index.html")
```

On 2026-12-12 the packaged browser opened the deep link against an isolated
journal with the existing workspace marker. All six Lody catalogues loaded,
with 237 repository options. Live issue list and detail reads returned HTTP
200. A subsequent read revalidated the list. Bundling retained a selected
role after fixing a failing interaction test. In Demo, the TDD recipe, Python
skill and both clipboard actions worked. The viewport and document both
measured 390 pixels wide in the mobile check. No session was created.

## Interfaces and dependencies

### Planned Python modules

- `ishiban/storage/remote_cache_schema.py`: `SCHEMA_VERSION = 1` and the 12
  `STRICT` DDL statements from `docs/studio-remote-cache-design.md` §4.2.
- `ishiban/storage/remote_cache.py` (and `remote_cache_queries.py` if split to
  stay <= 380 lines): `RemoteCacheStore` owning engine lifecycle, corrupt-DB
  reset, `cache_meta.github_app_id` binding + private-row purge,
  `sync_watermarks`, and LRU issue/comment pruning.
- `ishiban/studio_lody.py`: `StudioLodyReader` and typed `msgspec` decoders for
  `lody {github,machine,agent-config,agent-role,project,mcp} list --json`.
- `ishiban/issue_prompt.py`: pure Markdown CodeRabbit combined prompt
  extractor, boilerplate stripper, GIST anchor extractor, and UTF-8 truncation.
- `ishiban/studio_github.py`: `StudioGitHubSync` syncing installations,
  repository access, open issues (GraphQL + conditional REST `ETag`), and lazy
  issue comments through `GitHubAppTransport`.
- `ishiban/studio_service.py` and `ishiban/studio_api.py`: single-flight
  read-through coordinator and four read-only Falcon routes under
  `/api/v1/studio/*`.

### Planned HTTP routes (all read-only `GET`)

- `GET /api/v1/studio/repositories[?refresh=1]`: linked repositories with
  `accessStatus`, open issue count, installation quota summary, and `freshness`
  / `errorCategory`.
- `GET /api/v1/studio/issues[?repo=<owner/repo>&label=<name>&q=<text>&refresh=1]`:
  filtered open issues with labels, detected GIST anchors,
  `hasCoderabbitPrompt`, and freshness metadata.
- `GET /api/v1/studio/issue?repo=<owner/repo>&number=<int>[&refresh=1]`: full
  issue detail with `bodyMarkdown`, `comments`, `coderabbitPromptMarkdown`,
  truncation flags, and freshness metadata.
- `GET /api/v1/studio/lody-catalogues[?refresh=1]`: cached `machines`,
  `agentRoles`, `agentConfigs`, `projects`, `mcpServers`, and freshness
  metadata.

### Planned frontend modules (`src/`)

- `src/studio-contracts.ts`: Effect v4 schemas and fetch helpers for
  `/api/v1/studio/*`.
- `src/ui/issue-studio/prompt-composer.ts` and `cli-builder.ts`: pure prompt
  compilation, non-destructive skill toggles, and `lody 0.118.1` CLI command
  builder.
- `src/ui/issue-studio/issue-studio-demo.ts`: synthetic offline demo dataset.
- `src/ui/issue-studio/issue-ledger.tsx`, `issue-composer.tsx`,
  `dispatch-builder.tsx`, `issue-studio.tsx`, and `issue-studio.css`:
  three-pane semantic daisyUI/Tailwind v4 Studio page.
- `src/ui/application.tsx` owns History API navigation between `/`
  (Observatory) and `/studio/issues` (Issue → Prompt Studio).

### Delivered modules on 2026-12-28

The lists above record the original plan. The
[repository layout](../repository-layout.md) locates the delivered modules. The
[developers' guide](../developers-guide.md#verify-issue-studio)
describes their interfaces and verification.

- `studio_api.py` mounts the four routes. `studio_service.py` coordinates
  reads with `studio_flights.py` and `studio_recovery.py`. The GitHub and Lody
  adapters have separate response decoders, cache queries and sync helpers.
  `storage/remote_cache.py` owns the database and UTF-8 truncation.
  `issue_prompt.py` cleans Markdown and extracts prompts and roadmap anchors.
- `src/main.tsx` mounts `Application`. The navigation lives in
  `src/ui/application.tsx`. Under `src/ui/issue-studio/`, `issue-studio.tsx`
  selects the repository, `issue-ledger.tsx` owns issue selection and
  `issue-composer.tsx` edits the prompt. `dispatch-builder.tsx` uses
  `work-context.tsx` for project and branch choices.

## Revision note

- 2026-12-11: Initial pre-implementation ExecPlan authored on stacked branch
  `issue-to-prompt-studio` (based on `github-app-transport` `9b0c5f7`) covering
  Capability 01 (read-only GitHub Issue-to-Prompt Studio), disposable
  `remote-cache.sqlite3`, Lody workspace catalogues, CodeRabbit Markdown
  extraction, and React Studio UI. Status set to `DRAFT` awaiting explicit user
  approval before implementation.

- 2026-12-12. Continued the existing backend and failing browser tests.
  Completed the page, read-through integration and operator documentation.
