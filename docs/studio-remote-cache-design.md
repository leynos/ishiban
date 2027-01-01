# Ishiban studio capabilities: remote data caching and source design

- **Status:** Capability 01 implemented. Capabilities 02 and 03 remain
  proposals.
- **Date:** 2026-12-12.
- **Scope:** Remote data sourcing, XDG Base Directory Specification storage
  layout, and disposable SQLite cache schema for three proposed Ishiban studio
  capabilities: GitHub Issue-to-Prompt, Goal-Idea-Step-Task (GIST) Roadmap
  Viewer and Roadmap-to-Prompt, and Lody Session Viewer.
- **Audience:** Maintainers implementing the backend adapters, SQLite schema,
  and browser contracts, plus reviewers auditing Ishiban's read-only and
  journal-ownership boundaries.
- **Companion documents:**
  - [Lody observation spike design](ishiban-lody-observation-spike-design.md)
  - [Repository layout](repository-layout.md)
  - [ADR 002](adrs/adr-0002-workflow-evidence.md) and
    [ADR 004](adrs/adr-0004-persist-on-demand-activity.md)
  - [ADR 009](adrs/adr-0009-enrichment-command-query-boundary.md) and
    [ADR 010](adrs/adr-0010-domain-serialization-boundary.md)
  - [ADR 011 (bounded observability)](adrs/adr-0011-bounded-observability-for-lookups-and-recency.md)
  - [ADR 012 (primary PR target evidence)](adrs/adr-0012-primary-pr-target-evidence.md)
  - [ADR 016 (task annotations)](adrs/adr-0016-task-annotations-and-context-menu.md)
  - [Studio capability mockups](../reference/studio-mockups/index.html)
    ([Issue-to-Prompt](../reference/studio-mockups/issue-to-prompt.html),
    [GIST Roadmap Viewer](../reference/studio-mockups/gist-roadmap-viewer.html),
    [Lody Session Viewer](../reference/studio-mockups/lody-session-viewer.html))

## Conformance basis

This design rests on the repository state, upstream tools, and reference
artefacts inspected on 2026-12-11. Any claim tied to an external CLI or
uncommitted prototype expires when that upstream changes.

| Artefact                     | Source or path                                       | Revision or version                          | Role                                                                                                                              |
| ---------------------------- | ---------------------------------------------------- | -------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| Ishiban repository           | `ishiban` (`issue-102-coderabbit-review-rabbit`)     | `e2c2c19`                                    | Implemented baseline for SQLite, XDG state, collector, and API                                                                    |
| Governing ADRs               | `docs/adrs/adr-0002` through `adr-0012`              | Accepted (2026-11-10 to 2026-12-10)          | Hard architectural boundaries                                                                                                     |
| Lody CLI                     | `/home/leynos/.bun/bin/lody`                         | `0.118.1`                                    | Verified read/write command contracts and JSON shapes                                                                             |
| GitHub App registration      | `ishiban-observatory` (App ID `6169224`)             | Registered 2026-12-11 (Device Flow disabled) | Dedicated private GitHub App providing isolated installation rate limits                                                          |
| GitHub CLI                   | `/usr/sbin/gh`                                       | Local authenticated host                     | Empirical probe tool only for GraphQL issue/blob shapes and REST Entity Tag (ETag) headers (runtime switches to GitHub App HTTPS) |
| `mapsplice` source tree      | `leynos/mapsplice` (`docs/roadmap-export-format.md`) | `39b5baf` (`FORMAT_VERSION = 1`)             | Historical baseline for the JSON roadmap export contract                                                                          |
| Installed `mapsplice` binary | `/home/leynos/.cargo/bin/mapsplice`                  | `0.1.0` at `bc8f2b1`                         | JSON v2 export verified (`GAP-001`)                                                                                               |
| Issue-to-prompt userscript   | `ishiban-reference/issue-to-prompt.js`               | `1.9.4` (uncommitted reference)              | Existing issue-prompt transformation and CodeRabbit extraction logic                                                              |
| Roadmap-to-prompt plugin     | `ishiban-reference/roadmap-prompt/`                  | Uncommitted reference                        | Existing `.proj.md`, Nunjucks template, and branch-naming logic                                                                   |
| Statelet template example    | `ishiban-reference/Statelet/`                        | Uncommitted reference                        | Representative `.proj.md` front matter and `ExecPlan Prompt.md`                                                                   |
| Studio HTML mockups          | `reference/studio-mockups/`                          | Committed reference (2026-12-11)             | Visual and interactive requirements for the three capabilities                                                                    |
| ExecPlans skill              | `skills/execplans/SKILL.md`                          | Inspected 2026-12-11                         | Downstream handoff contract                                                                                                       |

_Table 1: Conformance basis and inspected artefact revisions._

## 1. Problem statement, goals, and governing principles

### Current Issue-to-Prompt base PR read

The implemented Issue-to-Prompt Studio can use a selected open pull request as
the prerequisite for a new task. `studio_open_prs.py` reads only open heads in
the linked repository through the existing GitHub App installation transport.
The API worker retains a five-minute in-memory list, reading at most three
pages of 100 rows and marking a full final page as potentially truncated.
Drafts are eligible; fork heads are excluded because their branch cannot be
addressed in the linked repository. A refused read labels retained rows stale
and prevents selecting them as current evidence. Rate-limit backoff honours a
longer Retry-After and lasts at least five minutes. This catalogue is not a
journal projection or a source of workflow stage evidence. The work branch,
starting ref and Lody parent remain distinct in the copy-only composer.

The three studio mockups in
[studio capability mockups](../reference/studio-mockups/index.html) – GitHub
Issue-to-Prompt, GIST Roadmap Viewer, and Lody Session Viewer – require remote
GitHub data, parsed repository roadmaps, Lody workspace dispatch catalogues,
and Lody session transcripts that Ishiban's current observation database
(`observatory.sqlite3`) does not collect. Fetching those payloads uncached on
every page load is slow (observed cold `lody session history --json` latency is
~12 s for one session; `leynos/netsuke` `docs/roadmap.md` is 217,982 bytes) and
risks exhausting the operator's personal GitHub Application Programming
Interface (API) rate limits across 236 workspace-linked repositories. A
personal user token (whether via `gh` CLI or a personal access token) shares
one 5,000-request/hour Representational State Transfer (REST) bucket and one
5,000-point/hour GraphQL bucket across every local developer tool, editor, and
agent on the host, so Ishiban must authenticate to GitHub as a **GitHub App
installation** with its own isolated rate-limit pool.

### 1.1 Goals

- **REQ-001 (Disposable remote cache):** Store all cached remote GitHub,
  roadmap, Lody catalogue, and session-transcript records in one dedicated
  Write-Ahead Logging (WAL) SQLite database under `$XDG_CACHE_HOME/ishiban/` so
  deleting the cache loses no observation journal history and no user-authored
  annotations.
- **REQ-002 (Verified data sourcing):** Map every field required by the three
  mockups and reference tools (`issue-to-prompt.js`, `roadmap-prompt`,
  `Statelet`) to an empirically verified upstream source, flagging every
  contract mismatch or missing upstream field explicitly.
- **REQ-003 (Quota- and latency-bounded refresh):** Revalidate GitHub issues
  and roadmaps using conditional requests (ETags, `updatedAt` cursors, and
  batched GraphQL Git blob Object Identifiers (OIDs)) and bound every child
  process by timeout, byte count, and concurrency.
- **REQ-004 (Configuration separation):** Keep user-authored project profiles
  (`*.proj.md`), prompt templates (`*.md`), and studio settings as plain text
  files under `$XDG_CONFIG_HOME/ishiban/`, and keep secrets out of SQLite.
- **REQ-005 (Journal and write-boundary isolation):** Preserve
  `observatory.sqlite3` as collector-only and keep every mutating Lody command
  (`lody session create`, `chat`, `cancel`) outside the cache and read-only
  collector layers.
- **REQ-006 (GitHub App installation authentication):** Authenticate all GitHub
  API reads as a GitHub App installation using short-lived RS256 App JSON Web
  Tokens (JWTs) exchanged for one-hour installation access tokens (`ghs_*`)
  over bounded Hypertext Transfer Protocol Secure (HTTPS), isolating Ishiban
  from the operator's personal GitHub rate limits, scoping repository access to
  read-only App permissions, and keeping private keys and tokens strictly out
  of SQLite and logs.

### 1.2 Non-goals

- Adding multi-user sharing, end-user web login, multi-tenant GitHub App Open
  Authorization (OAuth) flows, inbound public webhook endpoints, or horizontal
  API workers; the operator installs their private GitHub App on their own
  account and/or organizations and runs Ishiban locally on loopback.
- Implementing or authorizing mutating Lody dispatch endpoints in this
  document; explicit operator-confirmed writes require a dedicated
  Architectural Decision Record (ADR) before implementation (`GAP-005`).
- Duplicating Lody session projections, workflow stages, pull-request statuses,
  or user task annotations out of `$XDG_STATE_HOME/ishiban/` into the remote
  cache.
- Scraping GitHub HTML Document Object Model (DOM) pages or storing raw Loro
  internal documents.

### 1.3 Governing principles

| Principle                                     | Classification  | Source                                    | Implication for this design                                                                                                                               |
| --------------------------------------------- | --------------- | ----------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Collector-only observation journal            | Hard constraint | ADR 009, `AGENTS.md`                      | New remote cache tables cannot live in `observatory.sqlite3`.                                                                                             |
| Separate disposable cache from user state     | Hard constraint | ADR 004, ADR 012, XDG spec                | Remote cache lives in `XDG_CACHE_HOME`; user annotations remain in `XDG_STATE_HOME`; templates live in `XDG_CONFIG_HOME`.                                 |
| Bounded read-only upstream adapters           | Hard constraint | ADR 009, ADR 011, `AGENTS.md`             | Every GitHub HTTPS request and every `lody` or `mapsplice` child enforces strict timeout, byte ceiling, identity validation, and cancellation cleanup.    |
| Isolated GitHub App quota and least privilege | Hard constraint | `REQ-006`, GitHub App rate-limit policy   | GitHub reads use installation access tokens (`ghs_*`) with read-only App permissions instead of user tokens; keys and tokens stay out of SQLite and logs. |
| Redacted observability                        | Hard constraint | ADR 011                                   | Cache error columns record fixed category tokens only, never URLs, payloads, tokens, JWTs, or raw stderr.                                                 |
| Single source of truth for roadmaps           | Decision guide  | `mapsplice/docs/roadmap-export-format.md` | Markdown in GitHub remains canonical; `canonical_json` and relational tables are deterministic derived views.                                             |

_Table 2: Governing principles and their design implications._

## 2. Data-source investigation and empirical contracts

Each capability combines existing Ishiban state (`observatory.sqlite3` and its
sidecars) with newly sourced remote or local-config data. Probes executed on
2026-12-11 against `lody 0.118.1`, `gh api`, and `leynos/mapsplice` (`39b5baf`)
revealed four material discrepancies between the scratch HTML mockups and real
upstream interfaces; each is recorded below and tracked in Section 6.

### 2.1 GitHub App authentication, installation routing, and rate-limit isolation

Using `gh api` (or a Personal Access Token (PAT) or GitHub App user-to-server
OAuth `ghu_*` token) draws from the signed-in user's personal GitHub API budget
(5,000 REST requests/hour and 5,000 GraphQL points/hour shared with every other
CLI, editor extension, and agent acting as that user). Across 236 linked
repositories, refreshing issues, comments, and roadmaps under the user's token
risks tripping primary or secondary rate limits and disrupting unrelated
development work.

Ishiban therefore operates as the private GitHub App **`ishiban-observatory`**
(registered instance App ID `6169224`, configured rather than hardcoded, with
Device Flow disabled) authenticating strictly as an **app installation**
(server-to-server installation access tokens, `ghs_*`), never as a user token:

- **Dedicated rate-limit pool per installation:** Each GitHub App installation
  carries its own independent primary rate limit (5,000 REST requests/hour and
  5,000 GraphQL points/hour per installation on personal accounts, scaling
  higher on eligible larger organizations and GitHub Enterprise Cloud plans),
  completely separated from the operator's personal quota. Conditional REST
  `304 Not Modified` responses consume zero primary points against the
  installation bucket as well.
- **Least-privilege read-only permissions:** The GitHub App requests only
  repository read permissions:
  - `Metadata: Read-only` (mandatory baseline).
  - `Issues: Read-only` (Capability 01: open issues, labels, milestones,
    comments, and CodeRabbit prompts).
  - `Contents: Read-only` (Capability 02: `docs/roadmap.md`,
    `docs/roadmap-*.md`, `roadmap.md`, and optional `docs/roadmap.export.json`).
  - `Pull requests: Read-only` (required by collector and inspector PR
    enrichment in `ishiban/github_transport.py`, which now uses the same
    isolated App quota instead of `gh`; see `GAP-007`).
- **Local credential and configuration split:** Non-secret App identity for
  `ishiban-observatory` lives under `[github_app]` in
  `$XDG_CONFIG_HOME/ishiban/config.toml` (`app_id` – for example `6169224` –
  optional `api_base_url` defaulting to `https://api.github.com`, optional
  default `installation_id`, and optional `private_key_path`). The RSA
  Privacy-Enhanced Mail (PEM) private key never enters SQLite or `config.toml`;
  Ishiban loads it from the operating system (OS) keyring, an environment
  variable (`ISHIBAN_GITHUB_APP_PRIVATE_KEY` or
  `ISHIBAN_GITHUB_APP_PRIVATE_KEY_PATH`), or a mode-`0o600` PEM file (default
  `$XDG_CONFIG_HOME/ishiban/github-app.pem`) and refuses group- or
  world-readable key files. Device Flow remains disabled on
  `ishiban-observatory` because Device Flow mints user-to-server (`ghu_*`)
  tokens that share the operator's personal rate limit.
- **Memory-only token lifecycle:** Using an in-process async HTTP client and
  RS256 JWT signer (for example `httpx2` and `joserfc` backed by
  `cryptography`), Ishiban signs a short-lived App JWT (`iss = str(app_id)`,
  `iat = now - 60 s`, `exp = now + 9 min`, within GitHub's 10-minute ceiling)
  to discover installations via `GET /app/installations` and mint one-hour
  installation access tokens via
  `POST /app/installations/{installation_id}/access_tokens`. Both JWTs and
  `ghs_*` tokens remain strictly in process memory, are refreshed proactively
  five minutes before expiry (or once on HTTP `401`), and are never written to
  disk or logs.
- **Owner-to-installation batch routing:** A Lody workspace's linked
  repositories can span a personal account (`leynos/*`) and multiple
  organizations, each with its own `installation_id`. Ishiban caches non-secret
  installation metadata (`github_app_installations`) and partitions batched
  GraphQL queries strictly by `installation_id` so every batch runs under an
  installation token authorized for every repository in that batch. Linked
  repositories whose owner has not installed the App (or where the repository
  is excluded from a `'selected'` installation) are marked
  `access_status = 'not_installed'` and have any cached private issues and
  roadmaps purged transactionally, without failing other repositories. The
  purge also drops the issue watermarks and ETags, so issues are fetched again
  when access returns. Each check covers every cached repository, including
  those no longer linked to a workspace, so a later link cannot restore purged
  access. A roadmap read that was in progress when access ended cannot store
  its text afterwards. Until a private repository's access is proven, an issue
  sync reports `not_installed` and stores neither issues nor an ETag. If the
  repository row is missing, the writer cannot establish public visibility or
  private access. It refuses both detail writes and list replacements, even for
  an empty list.

  Issue detail, comments and their success watermark commit together. Only an
  explicit GitHub answer that an issue is missing permits a 404 for a linked
  repository. If a purge removes a successful write before the service reads it
  back, the service reports 503 with the storage category.

  An issue list and its ETag commit in one transaction. After a
  `304 Not Modified`, the sync extends the watermark only if the ETag that it
  sent is still stored. If a purge removed it in the meantime, the sync reads
  the list in full, which the access check may then refuse.

### 2.2 Capability 01: GitHub Issue-to-Prompt

The existing browser userscript (`issue-to-prompt.js` v1.9.4) runs inside a
GitHub issue page, scrapes rendered HTML back to Markdown, locates CodeRabbit's
combined agent prompt inside a `<details><summary>` block, prepends skill and
branch/Lody instructions, appends post-implementation PR instructions, and
reads Codex environment mappings from `GM_getValue`.

Moving this workflow into Ishiban replaces fragile HTML DOM scraping with typed
GitHub App API reads and replaces Codex environment JSON with live Lody
workspace catalogues:

- **Linked repository universe:**
  `lody github list --workspace <selector> --json` returns
  `{ok, workspaceId, repositories: [{id, name, fullName, private}]}` (236
  repositories observed in workspace `leynos`). Ishiban reconciles those
  repositories against the App's active installations (`GET /app/installations`
  and, for `'selected'` installations, `GET /installation/repositories`) to
  bind each accessible repository to its `installation_id`.
- **Issue list and body:** Batched GitHub GraphQL queries sent via bounded
  HTTPS (`POST /graphql` authenticated with the target installation's `ghs_*`
  token) fetch open issues per repository using `repository.issues` filtered to
  `states: OPEN` and ordered by `UPDATED_AT` descending, grouped strictly by
  `installation_id`. GraphQL avoids GitHub REST `/repos/{owner}/{repo}/issues`
  returning pull requests mixed with issues, and returns raw `body` Markdown
  directly alongside `id`, `number`, `title`, `state`, `url`, `createdAt`,
  `updatedAt`, `author.login`, `labels`, `milestone.title`,
  `comments.totalCount`, and `rateLimit { cost remaining resetAt }`. For
  single-repository conditional refreshes, REST
  `GET /repos/{owner}/{repo}/issues` also supplies strong/weak `ETag` headers
  (`304 Not Modified` costs zero installation rate-limit quota; verified on
  `leynos/ishiban`).
- **Issue comments and CodeRabbit combined prompt extraction:** On issue
  selection (or bounded selective refresh when `comment_count > 0` and
  `updated_at` advanced), Ishiban fetches `comments(last: 20)` via the
  installation's GraphQL endpoint including each comment's `id`, `author.login`,
  `createdAt`, `updatedAt`, and raw Markdown `body`. A pure Markdown parser
  port of `issue-to-prompt.js` lines 40–101 scans comment Markdown for a
  `<details>` block whose `<summary>` contains
  `"All AI agent prompts combined"` or `"Prompt to implement full plan"`,
  extracts the fenced code block inside it, and strips Traycer `Import In IDE`
  sections and CodeRabbit boilerplate (`💡 User Tips`,
  `## Implementation Steps`, `### 🚀 Next Steps`) when rendering prompts.
- **Lody dispatch targets:** Five read-only `lody` commands populate the
  dispatch rail, including Model Context Protocol (MCP) server lists:
  - `lody agent-role list --workspace <ws> --all-pages --json`
  - `lody machine list --workspace <ws> --all-pages --json`
  - `lody agent-config list --workspace <ws> --all-pages --json`
  - `lody project list --workspace <ws> --catalog --all-pages --json`
  - `lody mcp list --workspace <ws> --all-pages --json`
- **Observed Lody CLI contract nuances:**
  1. All five commands above (unlike `lody github list`) print non-JSON
     transport lines such as
     `[<workspaceId>] Remote Streams transport attached` to stdout before the
     root `{...}` JSON object and `... detached` after it. `CatalogueFramer` in
     `ishiban/catalogue_framing.py` currently rejects any leading non-`{` byte,
     so new Lody resource adapters must skip leading non-JSON transport chatter
     lines before framing and `msgspec` decoding (`GAP-003`).
  2. `lody session create --worktree` applies **only** to `--local-project`,
     not `--repo` (confirmed via `lody session create --help` on `0.118.1`), and
     `--agent-role` overrides `--machine`, `--agent-config`, `--mode`,
     `--model`, and `--config-option` (`GAP-004`). Caching `lody_projects`
     (`kind: 'local' | 'github'`) allows the UI to enable `--worktree` only
     when a local project is selected. A session created with `--parent` reuses
     its parent's repository, project and branch, so the builder then omits
     `--repo`, `--local-project`, `--worktree` and `--branch`, and the prompt
     omits its `Branch:` line. The builder offers only parents whose upstream
     identity the board proves for the original Lody provider and this
     workspace. The command copies that upstream ID, never the public ID.
  3. `lody machine list --json` returns `availability`, `protocolCapabilities`,
     and `quota` (`provider`, `agentConfigId`, `usedPercent`, `exhausted`,
     `resetsAt`), which directly informs machine selection in the dispatch rail.
- **Skill presets and prompt recipes:** Fixed defaults (`codegraph-mcp` plus
  selectable `python-router`, `rust-router`, `hexagonal-architecture`,
  `ansible-testing`, `odw-authoring`/`odw-testing`, `typescript-router`,
  `opentofu-router`) and recipe templates belong in
  `$XDG_CONFIG_HOME/ishiban/`, not the remote cache.

### 2.3 Capability 02: GIST Roadmap Viewer and Roadmap-to-Prompt

This capability merges live roadmap visualization (from
`gist-roadmap-viewer.html` and `leynos/mapsplice`) with the prompt-generation
pipeline from the Obsidian `roadmap-prompt` plugin and `Statelet` example:

- **Roadmap file discovery and cheap change detection:** Repositories under
  `leynos/` store roadmaps at `docs/roadmap.md`, occasionally alongside
  topic-specific roadmaps (for example `leynos/netsuke` holds `docs/roadmap.md`
  plus three `docs/roadmap-*.md` files) or root `roadmap.md`
  (`leynos/ghillie-docs`). A single batched GitHub App GraphQL query per
  `installation_id` (using `Contents: Read-only`) inspects up to 25
  repositories per request for
  `defaultBranchRef { name target { ... on Commit { oid } } }`,
  `object(expression: "HEAD:") { ... on Tree { entries { name oid type } } }`,
  and
  `object(expression: "HEAD:docs") { ... on Tree { entries { name oid type } } }`
  to discover root `roadmap.md`, `docs/roadmap.md`, topic-specific
  `docs/roadmap-*.md`, and optional `docs/roadmap.export.json` along with each
  blob's `oid` before fetching blob metadata (`byteSize`, `isTruncated`) or
  content.
- **Empirical finding on committed exports and blob size:** Probing
  `leynos/netsuke`, `leynos/mapsplice`, `leynos/ishiban`, and `leynos/statelet`
  on 2026-12-11 showed that **none of the four currently commit
  `docs/roadmap.export.json`**, while `leynos/netsuke` `docs/roadmap.md` is
  217,982 bytes (`oid: b2b34ebf7b940650a807cc3fe9cd9569e8a60d03`). Checking
  `blob_oid` before downloading blob `text` avoids transferring ~218 KiB per
  unchanged repository on every refresh cycle.
- **Canonical JSON extraction via `mapsplice`:** When
  `(repository, file_path, blob_oid)` changes, Ishiban fetches the blob text
  (via GraphQL `Blob.text` when `byteSize <= 1,048,576` and
  `isTruncated == false`, or raw REST blob fallback bounded to 1 MiB) and pipes
  it into a bounded, read-only `mapsplice export --format json <temp_file>`
  subprocess (or checks a committed export with `mapsplice export --check`).
- **Observed `mapsplice` contract nuances:**
  1. `leynos/mapsplice` (`f677956`, `docs/roadmap-export-format.md`) emits
     **`format_version: 3`**; `bc8f2b1` emitted version 2. Its root and item
     fields are:
     - Root: `format_version`, `phases`
     - Phase: `number`, `title`, `entries`, `requires`, `steps`, `trailing`
     - Step: `number`, `title`, `question`, `entries`, `requires`, `tasks`,
       `trailing`
     - Task and Detail: `number` (`null` for unnumbered checkbox details),
       `title`, `state` (`"open"` | `"done"`), `requires`, `entries`, `details`
     - Entry: `key` (`null` for unlabelled prose), `value`, `entries`, and
       from version 3 `table`: `null`, or `header` and `rows` for a GFM table
       in phase or step content, with every row padded or trimmed to the header
       width
  2. Ishiban reads versions 2 and 3. Version 3 changes nothing but the added
     `table` field, so the worker and browser accept a version 2 export as one
     whose entries have no tables, and an installed binary need not be upgraded
     in step with Ishiban. The cache key already names the binary digest, so a
     newly installed exporter replaces each stored export on the next read that
     reaches the cache. The fifteen-minute reuse also compares the digest, so it
     never serves an export from the previous binary.
  3. Earlier binaries with the same package version lack export. The
     worker falls back to Markdown when the command is unavailable or fails.
     The browser checks the schema before presenting canonical evidence. It
     refuses a table with a row of any width but the header's.
  4. A phase or step heading in the ledger is a `<button>`, and HTML allows only
     phrasing content inside one. Tables in a heading are therefore spans in a
     CSS grid. Tables anywhere else are real `<table>` elements with column
     headers, so assistive technology can announce them.
- **Live session cross-linking:** Active Lody sessions and PRs come directly
  from `observatory.sqlite3` at query time (never duplicated into
  `remote-cache.sqlite3`) and match `roadmap_items.anchor` via normalized
  branch-prefix, PR-title `(<anchor>)`, or session-title anchor tokens. The
  branch matcher considers only the selected repository's sessions and current
  exported task anchors. A generated branch starts with hyphenated numeric
  components, such as `2-2-1-topic`. The longest exact existing anchor wins
  when a later numeric slug word could also be an anchor component. Work is
  bounded by the 120-character generated branch limit. Dotted title and PR
  tokens retain their exact-component matching.
- **Roadmap-to-Prompt configuration (`*.proj.md` and templates):** The
  `roadmap-prompt` reference plugin and `Statelet` example (`statelet.proj.md` +
  `ExecPlan Prompt.md`) demonstrate that prompt rendering needs two
  user-authored local inputs:
  1. Per-project YAML front matter (`project_name`, `project_type`, `template`,
     `roadmap_path`, `execplan_dir`, `test_profile`, `project_focus`, `skills`,
     `references`, `gates`, `research_skill`, `lody_owner`,
     `formal_verification`, plus arbitrary custom keys).
  2. Jinja2-compatible templates (Nunjucks in the Obsidian plugin; Jinja2 with
     matching custom filters `code`, `prefix`, `suffix`, `sentence_join`, `shq`,
     `slugify` in Python) using context variables `branch`, `task.*`,
     `roadmap_excerpt`, `sections`, `phase`, `step`, `roadmap.*`, `project.*`,
     and `project_name`.
  These files are user-authored configuration and live in
  `$XDG_CONFIG_HOME/ishiban/` (or an operator-configured vault mirror path in
  `config.toml`), never in the disposable cache.
- **Optional branch-naming Large Language Model (LLM) cache:** `roadmap-prompt`
  optionally calls an OpenAI-compatible `/chat/completions` endpoint (Surplus
  Intelligence, OpenRouter, or custom URL) with few-shot examples to propose a
  short branch slug, falling back to `heuristicShortName` offline. Caching
  successful
  `(task_text_sha256, provider, model, examples_sha256) ->
  (short_name, branch_slug)`
  in `branch_name_cache` avoids repeat LLM calls. API keys remain strictly in
  the operating system (OS) keyring or environment variables and never enter
  SQLite or `config.toml`.

### 2.4 Capability 03: Lody Session Viewer

The Lody Session Viewer combines live board metadata with on-demand transcript
history:

- **Session list, families, turns, background tasks, and annotations:** Sourced
  exclusively from existing `$XDG_STATE_HOME/ishiban/` databases
  (`observatory.sqlite3`, `.activity.sqlite3`, `.annotations.sqlite3`). No
  session metadata is copied into `remote-cache.sqlite3`.
- **Session transcript history:** Sourced on demand from
  `lody session history <sessionId> --workspace <selector> --limit <N> --json`
  (or `--all` up to Ishiban's byte/entry cap). Probing a real session
  (`3a459208-3b6f-46b7-b03d-1a195e21ef10`) on `lody 0.118.1` confirmed:
  - Response envelope: `{ok, workspaceId, sessionId, total, returned, entries}`.
  - Entry shape: `{index, id, role, author, timestamp, text}`.
  - Human user entries carry `author: {kind: "human", name, userId, v}` (or
    `{kind, v}` for system/automated user entries).
  - Assistant entries carry `author` fields `kind`, `name`, `agentConfigId`,
    `agentType`, `cliType`, `model`, `sessionId`, `turnId`, and `v`.
    The `author.turnId` field joins cleanly against `observatory.sqlite3`'s
    `turns` table (`assistant_turn_id` / `user_turn_id`) to display turn
    execution state, duration, and terminal errors without duplicating them.
  - **Offline behaviour:** Passing `--offline` exited with status `1` for an
    unsynced session, whereas online execution succeeded in ~12 s. Caching
    fetched entries in SQLite lets repeat reads return immediately and survive
    transient Lody disconnects.
  - **Observed upstream gap (`GAP-002`):** `lody session history --json`
    returns visible user and assistant prose only; it does **not** expose
    collapsible tool-call invocations, shell exit codes, or command stdout as
    depicted in `lody-session-viewer.html`. Tool-call drawers must remain
    omitted or clearly marked unavailable until Lody exposes a public
    structured-events CLI contract.
- **Explicit write commands (out of cache scope):** `lody session chat`
  (supporting `--mode`, `--model`, `--mcp-server-ids`, `--config-option`,
  `--attach`, `--prompt-file -`, `--wait`, `--timeout`, `--json`) and
  `lody session cancel` (`--turn-id`, `--json`) are operator-initiated
  mutations governed by a future write-boundary ADR (`GAP-005`).

| Capability           | Mockup or reference requirement                  | Primary data source                                                          | Cache table(s)                                                                                 | Existing state reused                                              |
| -------------------- | ------------------------------------------------ | ---------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------- | ------------------------------------------------------------------ |
| Shared GitHub App    | Installation routing and quota headroom          | GitHub App REST (`GET /app/installations`, `GET /installation/repositories`) | `github_app_installations`, `sync_watermarks`                                                  | None                                                               |
| 01 Issue-to-Prompt   | Linked repository list                           | `lody github list --json` + installation access reconciliation               | `github_repositories`, `workspace_repositories`                                                | None                                                               |
| 01 Issue-to-Prompt   | Open issues, labels, raw Markdown body           | GitHub App GraphQL (`POST /graphql`) / conditional REST                      | `github_issues`, `sync_watermarks`                                                             | None                                                               |
| 01 Issue-to-Prompt   | Comments and CodeRabbit combined prompt          | GitHub App GraphQL (`comments`)                                              | `github_issue_comments`, `github_issues`                                                       | None                                                               |
| 01 Issue-to-Prompt   | Dispatch roles, machines, configs, projects, MCP | `lody {agent-role,machine,agent-config,project,mcp} list`                    | `lody_agent_roles`, `lody_machines`, `lody_agent_configs`, `lody_projects`, `lody_mcp_servers` | None                                                               |
| 01 Issue-to-Prompt   | Skill presets and recipes                        | `$XDG_CONFIG_HOME/ishiban/`                                                  | None (plain config files)                                                                      | None                                                               |
| 02 GIST Roadmap      | Roadmap discovery, blob OID, Markdown text       | GitHub App GraphQL (`Blob.oid`, `Blob.text`)                                 | `roadmap_documents`, `sync_watermarks`                                                         | `repository_default_branches`                                      |
| 02 GIST Roadmap      | Canonical JSON, item tree, `Requires` DAG        | Local `mapsplice export --format json` (`format_version: 2` or `3`)          | `roadmap_documents`, `roadmap_items`, `roadmap_dependencies`                                   | None                                                               |
| 02 GIST Roadmap      | Active session overlay on roadmap anchors        | Existing collector projection                                                | None (joined at read time)                                                                     | `observatory.sqlite3` (`sessions`), `.annotations.sqlite3`         |
| 02 Roadmap-to-Prompt | `.proj.md` front matter and templates            | `$XDG_CONFIG_HOME/ishiban/` (or configured vault)                            | None (plain config files)                                                                      | None                                                               |
| 02 Roadmap-to-Prompt | Short branch slug suggestions                    | Optional OpenAI-compatible API / local heuristic                             | `branch_name_cache`                                                                            | None                                                               |
| 03 Session Viewer    | Session list, families, turns, status, notes     | Existing observatory stores                                                  | None (read directly)                                                                           | `observatory.sqlite3`, `.activity.sqlite3`, `.annotations.sqlite3` |
| 03 Session Viewer    | Visible transcript entries and turn linkage      | `lody session history --json`                                                | `session_transcript_state`, `session_transcript_entries`                                       | `observatory.sqlite3` (`turns`)                                    |

_Table 3: Complete capability-to-source and storage mapping._

## 3. XDG directory layout and storage separation

Ishiban's CLI (`ishiban/cli.py`) already implements strict XDG Base Directory
Specification resolution for `$XDG_STATE_HOME/ishiban`: a non-empty absolute
environment variable wins; unset, empty, or relative values fall back to
`~/.local/state/ishiban`; neither `~` nor nested environment variables are
expanded; and an unresolvable `HOME` raises a `cyclopts.ValidationError`.

This design extends the same resolution helper (`select_xdg_directory`) across
all three XDG roots with private `0o700` directory permissions:

| XDG variable      | Default path              | CLI override flag              | Durability class              | Contents                                                                                                                      |
| ----------------- | ------------------------- | ------------------------------ | ----------------------------- | ----------------------------------------------------------------------------------------------------------------------------- |
| `XDG_STATE_HOME`  | `~/.local/state/ishiban/` | `--state-directory` (existing) | Persistent application state  | `observatory.sqlite3`, `.activity.sqlite3`, `.annotations.sqlite3`, `workspace.json`, `collector.lock`, `interface-state.key` |
| `XDG_CACHE_HOME`  | `~/.cache/ishiban/`       | `--cache-directory` (new)      | Disposable regenerable cache  | `remote-cache.sqlite3` (+ `-wal`, `-shm`)                                                                                     |
| `XDG_CONFIG_HOME` | `~/.config/ishiban/`      | `--config-directory` (new)     | User-authored portable config | `config.toml`, optional `0o600` `github-app.pem`, `projects/*.proj.md`, `templates/*.md`                                      |

_Table 4: XDG Base Directory Specification layout across Ishiban's three
storage classes._

### 3.1 Architecture and trust boundaries

For screen readers: The following flowchart shows external read-only sources
feeding Ishiban's bounded read-through adapters and the disposable SQLite cache
in `XDG_CACHE_HOME`, while existing state in `XDG_STATE_HOME` and user config in
`XDG_CONFIG_HOME` stay separated, and explicit mutating Lody commands remain
outside the cache boundary.

```mermaid
flowchart LR
    subgraph Upstream["External read-only sources"]
        GH["GitHub GraphQL and REST (GitHub App installation HTTPS)"]
        LODY_READ["Lody CLI reads (github, agent-role, machine, agent-config, project, mcp, session history)"]
        MAPSPLICE["Local mapsplice export --format json"]
        NAMER["Optional OpenAI-compatible branch namer"]
    end

    subgraph XDGConfig["XDG_CONFIG_HOME/ishiban"]
        CFG["config.toml, optional 0o600 github-app.pem, projects/*.proj.md, templates/*.md"]
    end

    subgraph XDGCache["XDG_CACHE_HOME/ishiban (disposable)"]
        RCACHE["remote-cache.sqlite3 (WAL, STRICT)"]
    end

    subgraph XDGState["XDG_STATE_HOME/ishiban (existing durable state)"]
        JOURNAL["observatory.sqlite3 (collector-owned journal and projections)"]
        SIDECARS["activity.sqlite3 and annotations.sqlite3"]
    end

    subgraph App["Ishiban local API and React Studio"]
        ADAPTERS["Bounded read-through adapters and in-memory App JWT/token minter"]
        UI["Issue Studio, GIST Roadmap Viewer, Session Viewer"]
    end

    subgraph WriteBoundary["Explicit opt-in write boundary (separate ADR)"]
        LODY_WRITE["lody session create / chat / cancel"]
    end

    GH --> ADAPTERS
    LODY_READ --> ADAPTERS
    MAPSPLICE --> ADAPTERS
    NAMER --> ADAPTERS
    CFG --> ADAPTERS
    ADAPTERS <--> RCACHE
    CFG --> UI
    RCACHE --> UI
    JOURNAL --> UI
    SIDECARS --> UI
    UI -. "explicit operator confirmation only" .-> LODY_WRITE
```

_Figure 1: XDG directory separation, read-only data flow, and explicit write
boundary._

Figure 1 establishes three boundaries:

1. **Single-writer preservation:** `ishiban collect` remains the sole writer to
   `observatory.sqlite3`. `ishiban serve` (one local Falcon Asynchronous Server
   Gateway Interface (ASGI) worker on `127.0.0.1`) owns writes to
   `remote-cache.sqlite3` via bounded read-through adapters, matching the
   single-worker concurrency model documented in ADR 009 and ADR 012.
2. **Safe cache purge:** Running `rm -rf ~/.cache/ishiban` (or deleting
   `remote-cache.sqlite3` on schema version mismatch or corruption) is always
   safe: Ishiban recreates the schema automatically on open and repopulates
   entries lazily without touching `observatory.sqlite3`,
   `.annotations.sqlite3`, or `$XDG_CONFIG_HOME/ishiban/`.
3. **Configuration format in `$XDG_CONFIG_HOME/ishiban/`:** `config.toml` holds
   non-secret preferences (`[github_app]` `app_id`, optional `api_base_url`,
   optional default `installation_id`, and optional `private_key_path`;
   optional Obsidian vault directory for existing `*.proj.md` and template
   files; custom roadmap paths per repository; branch-naming provider URL and
   model ID; and default issue skill toggles). When the operator stores the
   GitHub App private key on disk instead of in the OS keyring or environment,
   Ishiban expects `0o600` permissions (defaulting to
   `$XDG_CONFIG_HOME/ishiban/github-app.pem`) and fails closed if permissions
   are broader. Project profiles keep the exact YAML front-matter grammar of
   `statelet.proj.md` and `peregrine-web.proj.md` so existing Obsidian profiles
   work unchanged.

## 4. SQLite data model (`remote-cache.sqlite3`)

`remote-cache.sqlite3` uses async SQLAlchemy with `aiosqlite` (matching
`ishiban/storage/database.py`), SQLite `STRICT` tables (available since SQLite
3.37; host runtime verified at SQLite 3.50.2), and four connection pragmas set
on every connection before the first transaction:

```sql
PRAGMA journal_mode = WAL;
PRAGMA busy_timeout = 5000;
PRAGMA foreign_keys = ON;
PRAGMA temp_store = MEMORY;
```

Because `remote-cache.sqlite3` is a disposable cache rather than a replayable
journal, it does not share Alembic migration history with
`observatory.sqlite3`. Instead, `cache_meta` stores `schema_version` (starting
at `"1"`) alongside the configured `github_host` and `github_app_id`. On
startup, if the stored `schema_version` differs from the code's expected
version – or if SQLite integrity checks fail – Ishiban atomically replaces the
cache file with a fresh database at the current schema version. If
`github_app_id` or `github_host` changes, Ishiban purges all GitHub App
installations, cached issues and GitHub watermarks, and forgets each
repository's proven access, before serving new requests. Cached data therefore
never crosses App identities or hosts. A cache rebuilt after damage is bound to
the current App and host again.

### 4.1 Entity-relationship overview

For screen readers: The following entity-relationship diagram shows all 18
tables in `remote-cache.sqlite3`, grouped into cache metadata and sync
watermarks, GitHub App installations and repositories/issues/comments, GIST
roadmaps/items/DAG edges, branch-name cache, Lody workspace dispatch
catalogues, and session transcripts.

```mermaid
erDiagram
    cache_meta {
        TEXT key PK
        TEXT value
        TEXT updated_at
    }

    sync_watermarks {
        TEXT resource_kind PK
        TEXT scope_key PK
        TEXT etag
        TEXT remote_watermark
        TEXT expires_at
        TEXT last_status
    }

    github_app_installations {
        TEXT github_host PK
        INTEGER installation_id PK
        INTEGER app_id
        TEXT account_login
        TEXT account_type
        TEXT repository_selection
        INTEGER is_suspended
    }

    github_repositories {
        TEXT github_host PK
        TEXT repository PK
        INTEGER installation_id FK
        TEXT access_status
        TEXT default_branch
        TEXT default_branch_oid
        INTEGER is_private
    }

    workspace_repositories {
        TEXT workspace_id PK
        TEXT github_host PK,FK
        TEXT repository PK,FK
        TEXT linked_at
    }

    github_issues {
        TEXT github_host PK,FK
        TEXT repository PK,FK
        INTEGER issue_number PK
        TEXT node_id UK
        TEXT title
        TEXT state
        TEXT body_sha256
        TEXT coderabbit_comment_id
    }

    github_issue_comments {
        TEXT github_host PK,FK
        TEXT comment_node_id PK
        TEXT repository FK
        INTEGER issue_number FK
        INTEGER has_combined_agent_prompt
    }

    roadmap_documents {
        TEXT github_host PK,FK
        TEXT repository PK,FK
        TEXT file_path PK
        TEXT blob_oid
        INTEGER export_format_version
        TEXT parse_status
        TEXT drift_status
    }

    roadmap_items {
        TEXT github_host PK,FK
        TEXT repository PK,FK
        TEXT file_path PK,FK
        TEXT item_path PK
        TEXT item_kind
        TEXT anchor
        TEXT state
    }

    roadmap_dependencies {
        TEXT github_host PK,FK
        TEXT repository PK,FK
        TEXT file_path PK,FK
        TEXT source_item_path PK,FK
        TEXT target_anchor PK
    }

    branch_name_cache {
        TEXT task_text_sha256 PK
        TEXT provider PK
        TEXT model PK
        TEXT examples_sha256 PK
        TEXT branch_slug
    }

    lody_machines {
        TEXT workspace_id PK
        TEXT machine_id PK
        TEXT name
        TEXT online_status
    }

    lody_agent_configs {
        TEXT workspace_id PK
        TEXT agent_config_id PK
        TEXT name
        TEXT agent_type
    }

    lody_agent_roles {
        TEXT workspace_id PK
        TEXT role_id PK
        TEXT name
        INTEGER revision
    }

    lody_projects {
        TEXT workspace_id PK
        TEXT project_id PK
        TEXT kind
        TEXT repo_full_name
    }

    lody_mcp_servers {
        TEXT workspace_id PK
        TEXT server_id PK
        TEXT name
    }

    session_transcript_state {
        TEXT workspace_id PK
        TEXT session_id PK
        INTEGER total_entries
        INTEGER cached_entries
        INTEGER source_last_event_id
    }

    session_transcript_entries {
        TEXT workspace_id PK,FK
        TEXT session_id PK,FK
        INTEGER entry_index PK
        TEXT entry_id UK
        TEXT role
        TEXT author_turn_id
    }

    github_app_installations |o--o{ github_repositories : "authorizes"
    github_repositories ||--o{ workspace_repositories : "linked to"
    github_repositories ||--o{ github_issues : "owns"
    github_issues ||--o{ github_issue_comments : "has"
    github_repositories ||--o{ roadmap_documents : "publishes"
    roadmap_documents ||--o{ roadmap_items : "parses into"
    roadmap_items ||--o{ roadmap_dependencies : "requires"
    session_transcript_state ||--o{ session_transcript_entries : "contains"
```

_Figure 2: Entity-relationship model for `remote-cache.sqlite3`._

Figure 2 uses two partition keys deliberately:

- **Lody tables** (`workspace_repositories`, `lody_*`, `session_transcript_*`)
  partition by `workspace_id` so switching workspaces or running isolated
  sandboxes never mixes workspace catalogues or transcripts.
- **GitHub tables** (`github_app_installations`, `github_repositories`,
  `github_issues`, `github_issue_comments`, `roadmap_*`) partition by normalized
  `(github_host, repository)` (lowercase `owner/repo`) or
  `(github_host, installation_id)` and connect to a workspace through
  `workspace_repositories`, avoiding duplicate storage of large roadmaps and
  issues while preserving foreign-key integrity and grouping GraphQL queries by
  `installation_id`. `github_app_installations` stores non-secret routing and
  rate-limit metadata only; installation access tokens remain exclusively in
  process memory.

### 4.2 Authoritative SQLite Data Definition Language (DDL)

The schema below was validated against SQLite 3.50.2 with
`PRAGMA foreign_keys = ON`, positive and negative `CHECK` constraint probes,
cascade deletion checks, and `EXPLAIN QUERY PLAN` index checks.

#### Cache metadata and conditional-sync watermarks

```sql
CREATE TABLE IF NOT EXISTS cache_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS sync_watermarks (
    resource_kind TEXT NOT NULL CHECK (
        resource_kind IN (
            'github_app_installations',
            'github_repositories',
            'github_issues_list',
            'github_issue_comments',
            'roadmap_discovery',
            'roadmap_blob',
            'lody_machines',
            'lody_agent_configs',
            'lody_agent_roles',
            'lody_projects',
            'lody_mcp_servers',
            'lody_session_history'
        )
    ),
    scope_key TEXT NOT NULL,
    etag TEXT,
    last_modified TEXT,
    remote_cursor TEXT,
    remote_watermark TEXT,
    fetched_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_status TEXT NOT NULL CHECK (
        last_status IN ('ok', 'not_modified', 'partial', 'error')
    ),
    last_error_category TEXT CHECK (
        last_error_category IS NULL OR last_error_category IN (
            'deadline',
            'protocol',
            'cli',
            'http',
            'auth',
            'not_installed',
            'rate_limited',
            'oversized',
            'tool_unavailable',
            'storage'
        )
    ),
    consecutive_failures INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0),
    retry_after_at TEXT,
    PRIMARY KEY (resource_kind, scope_key)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_sync_watermarks_expiry
    ON sync_watermarks (resource_kind, expires_at);
```

#### GitHub App installations, linked repositories, and issues cache

`github_repositories` references `github_app_installations` with
`ON DELETE RESTRICT` so installation revocation cannot leave stale
`'accessible'` links behind: when an installation is removed during sync, the
sync transaction first resets matching `github_repositories` rows to
`installation_id = NULL, access_status = 'not_installed'` (and purges cached
private-repository issues and roadmaps for revoked repos) before deleting the
`github_app_installations` row.

```sql
CREATE TABLE IF NOT EXISTS github_app_installations (
    github_host TEXT NOT NULL DEFAULT 'github.com',
    installation_id INTEGER NOT NULL CHECK (installation_id > 0),
    app_id INTEGER NOT NULL CHECK (app_id > 0),
    account_login TEXT NOT NULL,
    account_type TEXT NOT NULL CHECK (account_type IN ('User', 'Organization')),
    repository_selection TEXT NOT NULL CHECK (repository_selection IN ('all', 'selected')),
    permissions_json TEXT NOT NULL DEFAULT '{}',
    is_suspended INTEGER NOT NULL DEFAULT 0 CHECK (is_suspended IN (0, 1)),
    rest_remaining INTEGER CHECK (rest_remaining IS NULL OR rest_remaining >= 0),
    rest_reset_at TEXT,
    graphql_remaining INTEGER CHECK (graphql_remaining IS NULL OR graphql_remaining >= 0),
    graphql_reset_at TEXT,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (github_host, installation_id),
    UNIQUE (github_host, app_id, account_login)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_github_app_installations_account
    ON github_app_installations (github_host, account_login);

CREATE TABLE IF NOT EXISTS github_repositories (
    github_host TEXT NOT NULL DEFAULT 'github.com',
    repository TEXT NOT NULL,
    github_repo_id INTEGER,
    installation_id INTEGER,
    access_status TEXT NOT NULL DEFAULT 'unknown' CHECK (
        access_status IN ('accessible', 'not_installed', 'suspended', 'unknown')
    ),
    default_branch TEXT,
    default_branch_oid TEXT,
    is_private INTEGER NOT NULL DEFAULT 0 CHECK (is_private IN (0, 1)),
    has_issues INTEGER NOT NULL DEFAULT 1 CHECK (has_issues IN (0, 1)),
    fetched_at TEXT NOT NULL,
    last_accessed_at TEXT NOT NULL,
    PRIMARY KEY (github_host, repository),
    CHECK (access_status != 'accessible' OR installation_id IS NOT NULL),
    FOREIGN KEY (github_host, installation_id)
        REFERENCES github_app_installations (github_host, installation_id)
        ON DELETE RESTRICT
) STRICT;

CREATE INDEX IF NOT EXISTS idx_github_repositories_installation
    ON github_repositories (github_host, installation_id);

CREATE TABLE IF NOT EXISTS workspace_repositories (
    workspace_id TEXT NOT NULL,
    github_host TEXT NOT NULL DEFAULT 'github.com',
    repository TEXT NOT NULL,
    linked_at TEXT NOT NULL,
    PRIMARY KEY (workspace_id, github_host, repository),
    FOREIGN KEY (github_host, repository)
        REFERENCES github_repositories (github_host, repository)
        ON DELETE CASCADE
) STRICT;

CREATE TABLE IF NOT EXISTS github_issues (
    github_host TEXT NOT NULL DEFAULT 'github.com',
    repository TEXT NOT NULL,
    issue_number INTEGER NOT NULL CHECK (issue_number > 0),
    node_id TEXT NOT NULL,
    title TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('open', 'closed')),
    url TEXT NOT NULL,
    author_login TEXT,
    milestone_title TEXT,
    labels_json TEXT NOT NULL DEFAULT '[]',
    body_markdown TEXT NOT NULL,
    body_sha256 TEXT NOT NULL,
    is_body_truncated INTEGER NOT NULL DEFAULT 0 CHECK (is_body_truncated IN (0, 1)),
    comment_count INTEGER NOT NULL DEFAULT 0 CHECK (comment_count >= 0),
    comments_synced_at TEXT,
    coderabbit_prompt_markdown TEXT,
    coderabbit_comment_id TEXT,
    roadmap_anchors_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    last_accessed_at TEXT NOT NULL,
    PRIMARY KEY (github_host, repository, issue_number),
    UNIQUE (github_host, node_id),
    CHECK (coderabbit_prompt_markdown IS NULL OR coderabbit_comment_id IS NOT NULL),
    FOREIGN KEY (github_host, repository)
        REFERENCES github_repositories (github_host, repository)
        ON DELETE CASCADE
) STRICT;

CREATE INDEX IF NOT EXISTS idx_github_issues_repo_state_updated
    ON github_issues (github_host, repository, state, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_github_issues_lru
    ON github_issues (last_accessed_at ASC);

CREATE TABLE IF NOT EXISTS github_issue_comments (
    github_host TEXT NOT NULL DEFAULT 'github.com',
    comment_node_id TEXT NOT NULL,
    repository TEXT NOT NULL,
    issue_number INTEGER NOT NULL,
    author_login TEXT,
    body_markdown TEXT NOT NULL,
    is_body_truncated INTEGER NOT NULL DEFAULT 0 CHECK (is_body_truncated IN (0, 1)),
    has_combined_agent_prompt INTEGER NOT NULL DEFAULT 0 CHECK (has_combined_agent_prompt IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (github_host, comment_node_id),
    FOREIGN KEY (github_host, repository, issue_number)
        REFERENCES github_issues (github_host, repository, issue_number)
        ON DELETE CASCADE
) STRICT;

CREATE INDEX IF NOT EXISTS idx_github_issue_comments_issue_order
    ON github_issue_comments (github_host, repository, issue_number, created_at ASC);
```

#### GIST roadmaps, flattened items, dependency DAG, and branch-name cache

```sql
CREATE TABLE IF NOT EXISTS roadmap_documents (
    github_host TEXT NOT NULL DEFAULT 'github.com',
    repository TEXT NOT NULL,
    file_path TEXT NOT NULL,
    default_branch TEXT NOT NULL,
    commit_oid TEXT NOT NULL,
    blob_oid TEXT NOT NULL,
    byte_size INTEGER NOT NULL CHECK (byte_size >= 0),
    raw_markdown TEXT,
    export_file_path TEXT,
    committed_export_oid TEXT,
    export_format_version INTEGER CHECK (
        export_format_version IS NULL OR export_format_version >= 1
    ),
    canonical_json TEXT,
    canonical_sha256 TEXT,
    parse_status TEXT NOT NULL CHECK (
        parse_status IN ('ok', 'parse_error', 'tool_unavailable', 'oversized', 'missing')
    ),
    drift_status TEXT NOT NULL CHECK (
        drift_status IN ('no_committed_export', 'in_sync', 'drifted', 'unknown')
    ),
    parse_error_summary TEXT,
    fetched_at TEXT NOT NULL,
    parsed_at TEXT,
    last_accessed_at TEXT NOT NULL,
    PRIMARY KEY (github_host, repository, file_path),
    CHECK (
        parse_status != 'ok'
        OR (
            export_format_version IS NOT NULL
            AND canonical_json IS NOT NULL
            AND canonical_sha256 IS NOT NULL
        )
    ),
    FOREIGN KEY (github_host, repository)
        REFERENCES github_repositories (github_host, repository)
        ON DELETE CASCADE
) STRICT;

CREATE INDEX IF NOT EXISTS idx_roadmap_documents_lru
    ON roadmap_documents (last_accessed_at ASC);

CREATE TABLE IF NOT EXISTS roadmap_items (
    github_host TEXT NOT NULL DEFAULT 'github.com',
    repository TEXT NOT NULL,
    file_path TEXT NOT NULL,
    item_path TEXT NOT NULL,
    parent_item_path TEXT,
    item_kind TEXT NOT NULL CHECK (item_kind IN ('phase', 'step', 'task', 'detail')),
    anchor TEXT,
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    title TEXT NOT NULL,
    state TEXT,
    question TEXT,
    entries_json TEXT NOT NULL DEFAULT '[]',
    trailing_json TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (github_host, repository, file_path, item_path),
    CHECK (item_kind = 'detail' OR anchor IS NOT NULL),
    CHECK (
        (item_kind IN ('phase', 'step') AND state IS NULL)
        OR (
            item_kind IN ('task', 'detail')
            AND state IS NOT NULL
            AND state IN ('open', 'done')
        )
    ),
    FOREIGN KEY (github_host, repository, file_path)
        REFERENCES roadmap_documents (github_host, repository, file_path)
        ON DELETE CASCADE
) STRICT;

CREATE INDEX IF NOT EXISTS idx_roadmap_items_order
    ON roadmap_items (github_host, repository, file_path, ordinal ASC);

CREATE INDEX IF NOT EXISTS idx_roadmap_items_anchor
    ON roadmap_items (github_host, repository, anchor);

CREATE TABLE IF NOT EXISTS roadmap_dependencies (
    github_host TEXT NOT NULL DEFAULT 'github.com',
    repository TEXT NOT NULL,
    file_path TEXT NOT NULL,
    source_item_path TEXT NOT NULL,
    target_anchor TEXT NOT NULL,
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    PRIMARY KEY (github_host, repository, file_path, source_item_path, target_anchor),
    FOREIGN KEY (github_host, repository, file_path, source_item_path)
        REFERENCES roadmap_items (github_host, repository, file_path, item_path)
        ON DELETE CASCADE
) STRICT;

CREATE INDEX IF NOT EXISTS idx_roadmap_dependencies_reverse
    ON roadmap_dependencies (github_host, repository, file_path, target_anchor);

CREATE TABLE IF NOT EXISTS branch_name_cache (
    task_text_sha256 TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    examples_sha256 TEXT NOT NULL,
    short_name TEXT NOT NULL,
    branch_slug TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('llm', 'heuristic')),
    created_at TEXT NOT NULL,
    last_accessed_at TEXT NOT NULL,
    PRIMARY KEY (task_text_sha256, provider, model, examples_sha256)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_branch_name_cache_lru
    ON branch_name_cache (last_accessed_at ASC);
```

#### Lody workspace dispatch catalogues

```sql
CREATE TABLE IF NOT EXISTS lody_machines (
    workspace_id TEXT NOT NULL,
    machine_id TEXT NOT NULL,
    name TEXT NOT NULL,
    online_status TEXT NOT NULL,
    can_use INTEGER NOT NULL CHECK (can_use IN (0, 1)),
    availability_json TEXT NOT NULL,
    capabilities_json TEXT NOT NULL,
    quota_json TEXT NOT NULL DEFAULT '[]',
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (workspace_id, machine_id)
) STRICT;

CREATE TABLE IF NOT EXISTS lody_agent_configs (
    workspace_id TEXT NOT NULL,
    agent_config_id TEXT NOT NULL,
    name TEXT NOT NULL,
    machine_id TEXT,
    cli_type TEXT NOT NULL,
    agent_type TEXT NOT NULL,
    run_config_json TEXT NOT NULL,
    availability_json TEXT NOT NULL,
    capability_status TEXT,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (workspace_id, agent_config_id)
) STRICT;

CREATE TABLE IF NOT EXISTS lody_agent_roles (
    workspace_id TEXT NOT NULL,
    role_id TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    machine_id TEXT,
    machine_count INTEGER NOT NULL DEFAULT 0 CHECK (machine_count >= 0),
    agent_config_id TEXT,
    visibility TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision >= 0),
    run_config_json TEXT NOT NULL,
    availability_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (workspace_id, role_id)
) STRICT;

CREATE TABLE IF NOT EXISTS lody_projects (
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('local', 'github')),
    repo_full_name TEXT,
    machine_id TEXT,
    local_path TEXT,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (workspace_id, project_id)
) STRICT;

CREATE TABLE IF NOT EXISTS lody_mcp_servers (
    workspace_id TEXT NOT NULL,
    server_id TEXT NOT NULL,
    name TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (workspace_id, server_id)
) STRICT;
```

#### Lody session transcripts cache

```sql
CREATE TABLE IF NOT EXISTS session_transcript_state (
    workspace_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    total_entries INTEGER NOT NULL CHECK (total_entries >= 0),
    cached_entries INTEGER NOT NULL CHECK (cached_entries >= 0),
    is_complete INTEGER NOT NULL DEFAULT 0 CHECK (is_complete IN (0, 1)),
    history_backend TEXT,
    source_last_event_id INTEGER CHECK (
        source_last_event_id IS NULL OR source_last_event_id >= 0
    ),
    source_latest_history_at INTEGER,
    fetched_at TEXT NOT NULL,
    last_accessed_at TEXT NOT NULL,
    PRIMARY KEY (workspace_id, session_id),
    CHECK (cached_entries <= total_entries)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_session_transcript_state_lru
    ON session_transcript_state (workspace_id, last_accessed_at ASC);

CREATE TABLE IF NOT EXISTS session_transcript_entries (
    workspace_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    entry_index INTEGER NOT NULL CHECK (entry_index >= 0),
    entry_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    author_kind TEXT,
    author_name TEXT,
    author_turn_id TEXT,
    author_model TEXT,
    author_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    text_content TEXT NOT NULL,
    is_truncated INTEGER NOT NULL DEFAULT 0 CHECK (is_truncated IN (0, 1)),
    text_sha256 TEXT NOT NULL,
    PRIMARY KEY (workspace_id, session_id, entry_index),
    UNIQUE (workspace_id, session_id, entry_id),
    FOREIGN KEY (workspace_id, session_id)
        REFERENCES session_transcript_state (workspace_id, session_id)
        ON DELETE CASCADE
) STRICT;

CREATE INDEX IF NOT EXISTS idx_session_transcript_entries_turn
    ON session_transcript_entries (workspace_id, session_id, author_turn_id);
```

### 4.3 Search indexing decision (defer Full-Text Search 5 (FTS5))

SQLite 3.50.2 ships with FTS5 enabled on this host, but `remote-cache.sqlite3`
omits FTS5 virtual tables in schema version 1. Each studio view filters one
selected session's transcript (typically fewer than 100 entries), one
repository's roadmap items (typically fewer than 500 items), or one bounded
issue ledger (at most 5,000 cached rows). Standard B-tree indexes and in-memory
filtering over the selected view complete in single-digit milliseconds without
maintaining FTS5 shadow tables, triggers, or tokenizer edge cases on dotted
roadmap anchors such as `6.1.2`. If cross-session global transcript search
becomes a requirement, bump `schema_version`, add an FTS5 external-content
index over `session_transcript_entries`, and rebuild the disposable cache.

## 5. Caching, revalidation, and failure modes

### 5.1 Read-through and conditional revalidation flow

The permitted cache writes follow the
[Studio amendment to ADR 009](adrs/adr-0009-enrichment-command-query-boundary.md#2026-12-27-studio-read-through-cache).

For screen readers: The following sequence diagram traces a roadmap request
through the cache, showing fast cache hit, cheap Git blob OID revalidation,
full fetch plus `mapsplice` parse on change, and stale-cache fallback on
upstream failure.

```mermaid
sequenceDiagram
    participant UI as Browser Studio
    participant API as Ishiban API
    participant Cache as remote-cache.sqlite3
    participant GH as GitHub App HTTPS API
    participant MS as Local mapsplice CLI

    UI->>API: GET /api/v1/roadmaps/leynos/netsuke
    API->>Cache: Read roadmap_documents, installation_id, and sync_watermarks
    alt Watermark fresh (now < expires_at)
        Cache-->>API: Cached canonical_json, items, and DAG
        API-->>UI: 200 OK (freshness: cached)
    else Stale or explicit refresh
        API->>GH: Mint or reuse in-memory installation token and query HEAD blob_oid and committed_export_oid
        alt blob_oid and committed_export_oid match and parse_status is ok
            GH-->>API: Unchanged blob_oid and committed_export_oid + rateLimit headroom
            API->>Cache: Extend sync_watermarks expires_at and quota snapshot
            API-->>UI: 200 OK (freshness: revalidated)
        else blob_oid and committed_export_oid match but parse_status is not ok
            GH-->>API: Unchanged blob_oid and committed_export_oid
            API->>Cache: Read retained bounded raw_markdown
            API->>MS: Retry bounded export after parser recovery
            alt Parse succeeds
                MS-->>API: Canonical JSON
                API->>Cache: Replace parsed rows and clear error in one transaction
                API-->>UI: 200 OK (freshness: refreshed)
            else Parser unavailable or parse fails
                API->>Cache: Retain Markdown and record bounded retry_after_at
                API-->>UI: Raw Markdown + diagnostic banner
            end
        else blob_oid or committed_export_oid changed or uncached
            GH-->>API: New blob_oid and/or committed_export_oid (plus changed bytes)
            opt blob_oid changed or uncached
                API->>MS: mapsplice export --format json (bounded)
                MS-->>API: Canonical JSON (format_version 2, 3 or 4)
            end
            opt committed_export_oid present
                API->>GH: Fetch committed roadmap.export.json bytes (bounded)
                GH-->>API: Committed export JSON
                API->>MS: mapsplice export --check against generated canonical JSON
                MS-->>API: Match or drift result
            end
            API->>Cache: Replace document, items, DAG, committed_export_oid, and drift_status in one transaction
            API-->>UI: 200 OK (freshness: refreshed)
        else Upstream failure
            GH-->>API: Deadline, HTTP, auth, or rate-limit error
            API->>Cache: Record redacted error category and retry_after_at
            API-->>UI: 200 OK stale cache + degraded banner (or 503 if cold)
        end
    end
```

_Figure 3: Conditional revalidation and `mapsplice` parse pipeline for cached
roadmaps._

An unchanged blob OID extends the roadmap watermark only when the cached parse
succeeded and `canonical_json` exists. If `parse_status` is not `ok`, an
explicit refresh or the next eligible bounded retry reparses retained Markdown
without waiting for a source change. The retry uses the same 1 MiB Markdown, 10
s process and 4 MiB output limits as a changed-blob parse. It replaces parsed
rows and clears the error only on success; otherwise the UI keeps raw Markdown,
no stale structured rows appear, and `retry_after_at` applies the backoff
described in section 5.3. Explicit refresh bypasses that cooldown but not the
process and byte limits.

The same single-flight, read-through pattern governs all four remote domains.
Concurrent browser requests for the same `(resource_kind, scope_key)` coalesce
onto one in-flight asyncio task so a rapid reload never spawns duplicate GitHub
HTTPS requests or duplicate `lody` or `mapsplice` children.

`RemoteCacheStore.clock` is the only time source for cache timestamps, expiry
and backoff. `StudioServiceConfig.clock` replaces it, so tests can move time
without waiting. It is separate from the journal's injected clock.

### 5.2 TTLs, invalidation triggers, and capacity bounds

| Resource                                                         | Default TTL                                                         | Revalidation validator                                                                                        | Hard row / size bound                                                | Eviction policy                                    |
| ---------------------------------------------------------------- | ------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------- | -------------------------------------------------- |
| `github_app_installations`                                       | 30 min                                                              | App-JWT `GET /app/installations` (and `GET /installation/repositories` for `'selected'`)                      | 100 installations per host                                           | Transactional unlink + private purge on removal    |
| `github_repositories` & `workspace_repositories`                 | 30 min                                                              | Full workspace replace from `lody github list` + installation access mapping                                  | 2,000 repos per workspace                                            | Prune unlinked rows on sync                        |
| `github_issues` (open list per repo)                             | 5 min                                                               | REST `ETag` (`If-None-Match`) or GraphQL `updatedAt`                                                          | 5,000 issues total; `body_markdown` <= 256 KiB                       | Least Recently Used (LRU) by `last_accessed_at`    |
| `github_issue_comments`                                          | Lazy on open; 5 min while active                                    | Re-fetch only when parent `updated_at` or `comment_count` changed                                             | 50 most recent comments/issue; body <= 256 KiB                       | Cascade with parent issue                          |
| `roadmap_documents` + `items` + `dependencies`                   | 15 min                                                              | Batched GraphQL `Blob.oid` + optional `committed_export_oid`                                                  | 500 roadmaps total; raw Markdown <= 1 MiB                            | LRU by `last_accessed_at` (cascades items & edges) |
| `branch_name_cache`                                              | 30 days                                                             | Content-addressed `(task_text_sha256, provider, model, examples_sha256)`                                      | 2,000 rows                                                           | LRU by `last_accessed_at`                          |
| `lody_{machines,agent_configs,agent_roles,projects,mcp_servers}` | 10 min                                                              | Full workspace replace inside one transaction                                                                 | 500 rows per catalogue per workspace                                 | Replace workspace slice atomically                 |
| `session_transcript_state` & `entries`                           | 15 s while session `running`/`pending`; 10 min when `idle`/`failed` | Re-fetch when `observatory.sqlite3` `last_event_id` or `latestHistoryAt` advances past `source_last_event_id` | 500 sessions per workspace; <= 250 entries/session; <= 256 KiB/entry | LRU by `last_accessed_at` (cascades entries)       |

_Table 5: Refresh intervals, revalidation keys, hard storage bounds, and
eviction rules._

### 5.3 Process and network budgets and failure modes

Every external adapter enforces hard execution limits matching Ishiban's
process-cleanup contract (`ishiban/lody_process_cleanup.py`) and bounded
network transport rules:

- **Network and subprocess deadlines and byte ceilings:**
  - GitHub App HTTPS API (`POST /graphql`, `GET /repos/...`,
    `GET /app/installations`, `POST /app/installations/.../access_tokens`):
    10 s connect timeout, 45 s total timeout, 2 MiB streaming response byte
    cap, Transport Layer Security (TLS) verification enabled, cross-origin
    redirects disabled, and at most two concurrent in-flight requests per
    `installation_id` (guarding against GitHub secondary rate limits).
  - `lody` catalogue and `session history` reads: 30 s timeout, 4 MiB output
    cap, at most two concurrent children (separate from the collector's Lody
    budget).
  - `mapsplice export --format json`: 10 s timeout, 4 MiB output cap, at most
    two concurrent children; input written to a mode-`0o600` temporary file
    inside `$XDG_CACHE_HOME/ishiban/tmp/` and unlinked in a `finally` block.
  - Optional branch-naming HTTP call: 15 s timeout, 16 KiB response cap,
    automatic fallback to deterministic `heuristicShortName`.
- **Degraded and error behaviour:**
  - **Stale-while-error:** When an upstream refresh fails (`deadline`, `cli`,
    `http`, `auth`, `not_installed`, `rate_limited`, `protocol`), Ishiban
    records the redacted category and exponential backoff (`retry_after_at`:
    30 s, 60 s, 120 s, capped at 15 min, or GitHub `Retry-After` /
    `X-RateLimit-Reset` when rate-limited) in `sync_watermarks` and serves the
    cached payload with `freshness: "stale"` and `errorCategory`. If no cached
    row exists, the API returns HTTP `503` with a typed error envelope.
  - **Installation token expiry, revocation, or missing install:** A `401`
    response triggers at most one in-memory installation-token re-mint before
    recording `last_error_category = 'auth'`. A repository outside any active
    installation records `access_status = 'not_installed'` and
    `last_error_category = 'not_installed'` without penalizing other
    repositories; repository-level access revocation (exclusion from a
    `'selected'` installation) as well as a suspended or uninstalled
    installation purges cached private-repository rows transactionally so
    stale-on-error fallback cannot serve revoked private data. An unreadable or
    overly permissive (`> 0o600`) PEM key fails closed with `auth` and never
    logs key bytes.
  - **Collector startup versus runtime:** The current `ishiban collect` CLI
    checks GitHub App configuration and PEM permissions before Lody reads when
    GitHub lookups are enabled. Missing or invalid configuration exits with
    non-secret remediation. This is a deliberate implementation variance from
    the frozen GitHub App ExecPlan D2, which describes a partial `auth` result
    for unconfigured startup. Runtime lookup failures after successful startup
    remain partial with fixed categories and preserve accessible PR siblings.
    An HTTP or GraphQL rate limit stops further installation groups and URL
    batches for that lookup, even when the response includes usable PRs.
    The collector and inspector keep those PRs and leave missing facts for
    a later refresh.
  - **`mapsplice` missing or parse error:** If the host `mapsplice` binary
    lacks `export` or is absent, Ishiban stores `parse_status =
    'tool_unavailable'` and retains `raw_markdown` so the UI shows raw roadmap
    text with an explicit diagnostic banner. An unchanged blob is reusable as
    parsed data only when `parse_status = 'ok'`. After the tool becomes
    available, an explicit refresh or a retry after `retry_after_at` reparses
    the retained, bounded Markdown with the normal 10 s and 4 MiB process
    limits. A successful parse replaces structured rows and clears the error
    transactionally. A failure retains raw Markdown and advances bounded
    backoff without presenting stale parsed items. When `blob_oid` changes and
    `mapsplice` rejects malformed roadmap syntax, Ishiban stores
    `parse_status = 'parse_error'` with a bounded (<= 512 chars) line/column
    summary and replaces `roadmap_items` and `roadmap_dependencies` with empty
    sets so stale tasks never appear as current.
  - **Oversized payloads:** Bodies or transcript entries exceeding 256 KiB are
    truncated on a valid UTF-8 boundary with `is_body_truncated = 1` or
    `is_truncated = 1`, preventing unbounded SQLite growth while signalling
    truncation explicitly to the browser.
  - **Corrupt cache recovery:** Any `sqlite3.DatabaseError` reporting malformed
    storage triggers safe disposal, quarantine/removal of
    `remote-cache.sqlite3*`, and fresh recreation on next request, logging one
    redacted `Remote cache reset category=storage` warning.

## 6. Baseline, target, gap register, and compatibility assessment

### 6.1 Baseline versus target

| Area                                                | Implemented baseline (`e2c2c19`)                                   | Target architecture                                                                                               | Change class |
| --------------------------------------------------- | ------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------- | ------------ |
| Observation journal & projections                   | `observatory.sqlite3` in `XDG_STATE_HOME`                          | Unchanged; collector remains sole writer                                                                          | Retained     |
| Runtime activity & task annotations                 | `.activity.sqlite3`, `.annotations.sqlite3` in `XDG_STATE_HOME`    | Unchanged; joined at API read time                                                                                | Retained     |
| XDG directory resolution                            | `select_state_directory` in `ishiban/cli.py`                       | Generalized to `XDG_STATE_HOME`, `XDG_CACHE_HOME`, and `XDG_CONFIG_HOME`                                          | Changed      |
| Disposable remote cache                             | None (in-memory memos for PR titles and default branches only)     | `remote-cache.sqlite3` in `XDG_CACHE_HOME/ishiban/` (18 `STRICT` tables)                                          | Added        |
| GitHub API authentication & transport               | `gh api graphql` subprocess using operator's personal user token   | Direct bounded HTTPS GitHub App installation client (`httpx2` + `joserfc`) with isolated installation rate limits | Changed      |
| Studio config & prompt templates                    | External Obsidian vault (`*.proj.md`, `*.md`) & browser userscript | Plain files in `XDG_CONFIG_HOME/ishiban/` (with optional vault path and `0o600` App PEM)                          | Added        |
| Mutating Lody dispatch (`create`, `chat`, `cancel`) | Prohibited by `AGENTS.md` and ADR 009                              | Explicitly deferred behind separate write-boundary ADR                                                            | Deferred     |

_Table 6: Baseline versus target architecture classification._

### 6.2 Actionable gap register

| Gap ID    | Linked requirement   | Baseline evidence                                                                                                                                                      | Missing capability or mismatch                                                                                               | Disposition               | Unblock condition                                                                                                 |
| --------- | -------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- | ------------------------- | ----------------------------------------------------------------------------------------------------------------- |
| `GAP-001` | `REQ-002`, `REQ-003` | Earlier binaries lacked export.                                                                                                                                        | Install the user-level CLI at `bc8f2b1` and validate version 2.                                                              | Resolved locally          | Verify export and comparison against a real source document.                                                      |
| `GAP-002` | `REQ-002`            | `lody 0.118.1` `lody session history --json` returns `{index, id, role, author, timestamp, text}` only.                                                                | Tool-call traces, command exit codes, and stdout drawers shown in `lody-session-viewer.html` have no public Lody CLI source. | Accepted / deferred scope | Upstream Lody CLI adds structured tool-call events to `session history` or a new public read command.             |
| `GAP-003` | `REQ-002`, `REQ-003` | Lody resource lists can include transport messages.                                                                                                                    | Studio reuses the bounded JSON reader with transport logging enabled.                                                        | Implemented               | Keep the six workspace decoders and child framing tests.                                                          |
| `GAP-004` | `REQ-002`            | Lody 0.118.1 defines role and local project precedence.                                                                                                                | The command preview omits conflicting options.                                                                               | Implemented               | Retain shell quoting and flag property tests.                                                                     |
| `GAP-005` | `REQ-005`            | `AGENTS.md` and ADR 009 prohibit task dispatch and session mutation.                                                                                                   | Clicking Dispatch / Send / Cancel in Capabilities 01 and 03 requires an approved opt-in write boundary.                      | Blocked (governance)      | Author and accept a dedicated write-boundary ADR amending ADR 009 before implementing any `POST` dispatch routes. |
| `GAP-006` | `REQ-001`, `REQ-006` | GitHub App credentials stay in memory.                                                                                                                                 | The cache binds the App ID before reads and removes private issues on identity change or access revocation.                  | Implemented               | Recheck binding and cascading comment deletion when changing the schema.                                          |
| `GAP-007` | `REQ-003`, `REQ-006` | `ishiban/github_transport.py` now executes board PR title, default-branch, and CodeRabbit review batches through `GitHubAppTransport` with zero `gh` subprocess calls. | None; board PR lookups now use the isolated `ishiban-observatory` installation rate-limit pool.                              | Implemented               | Completed on `github-app-transport` (see `docs/execplans/github-app-transport.md`).                               |

_Table 7: Actionable gap register with empirical evidence and unblock
conditions._

### 6.3 Compatibility assessment

Ishiban is a pre-1.0 (`0.1.0`), local, single-workspace proof of concept with
no external library consumers. Under the project's compatibility policy:

- **Source APIs:** Zero source-API shims, deprecated aliases, or dual cache
  paths are permitted when generalizing `ishiban/cli.py` XDG resolution or
  refactoring Lody CLI framing; update internal callers atomically.
- **Persisted state:** `observatory.sqlite3`, `.activity.sqlite3`, and
  `.annotations.sqlite3` keep their existing paths and schemas untouched, so
  existing `$XDG_STATE_HOME/ishiban/` directories require zero data migration.
- **Disposable cache format:** `remote-cache.sqlite3` has no in-place schema
  migration obligation; bumping `cache_meta.schema_version` discards and
  rebuilds the cache cleanly.

## 7. Verification obligations and ExecPlan handoff

Verification obligations below define design-level correctness properties for
any receiving ExecPlan; ordinary unit tests remain ExecPlan implementation
defaults.

| Obligation ID | Linked req / gap     | Falsifiable invariant                                                                                                                                                                                                                                                                                                                 | Verification method                                                                                                                   | Non-vacuity and negative control                                                                                                                                                                                                   | Residual limit                                                                                           |
| ------------- | -------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| `VER-001`     | `REQ-001`, `REQ-005` | Deleting `XDG_CACHE_HOME/ishiban` and reopening Ishiban leaves `observatory.sqlite3` cursor, sessions, and `.annotations.sqlite3` byte-unchanged and recreates `remote-cache.sqlite3` at `schema_version = 2`.                                                                                                                        | Integration check against real temp XDG roots with `PRAGMA foreign_keys = ON`.                                                        | Negative control: corrupt `remote-cache.sqlite3` header and confirm automatic reset emits `Remote cache reset category=storage` without failing `/api/v1/snapshot`.                                                                | Single-host POSIX filesystem semantics only.                                                             |
| `VER-002`     | `REQ-001`, `REQ-003` | Every table's `STRICT` types, `CHECK` constraints, `UNIQUE` keys, and `ON DELETE CASCADE` rules reject malformed states (for example `parse_status = 'ok'` with `canonical_json IS NULL`, `item_kind = 'phase'` with non-null `state`, or `cached_entries > total_entries`).                                                          | Parameterized SQLite constraint contract suite executed against the real DDL on SQLite 3.50+.                                         | Each constraint has one valid witness row and one rejected `sqlite3.IntegrityError` negative control.                                                                                                                              | Does not validate JSON payload internals inside `*_json` columns (enforced by `msgspec`/Effect schemas). |
| `VER-003`     | `REQ-003`            | For arbitrary sequences of issue, roadmap, and transcript writes and reads, per-table row counts never exceed Table 5 bounds, LRU eviction removes oldest `last_accessed_at` rows first, and cascade deletes leave zero orphan comments, roadmap items, dependency edges, or transcript entries.                                      | Hypothesis stateful property test over real in-memory SQLite store with reduced bounds (for example cap = 10).                        | Seeded fault without pruning fails the cap invariant; generator reaches hits, misses, updates, and evictions.                                                                                                                      | Bounded to tested sequence lengths (e.g. 50 steps).                                                      |
| `VER-004`     | `REQ-002`            | Pure Markdown CodeRabbit extractor and `mapsplice` JSON v2 or v3 index preserve exact task order, dependency edge deduplication, and anchor round-trip equivalence against `issue-to-prompt.js` fixtures and `mapsplice/docs/roadmap-export-format.md` samples.                                                                       | Property tests (Hypothesis) + golden fixture comparison against real `mapsplice export --format json` output when available.          | Negative control: `format_version` other than 2 or 3, or a missing `All AI agent prompts combined` summary is rejected/ignored deterministically.                                                                                  | Relies on upstream `mapsplice` binary contract (`GAP-001`).                                              |
| `VER-005`     | `REQ-002`, `GAP-003` | Lody framing adapter skips leading/trailing `[<workspaceId>] Remote Streams transport ...` lines, enforces byte/time ceilings, and rejects foreign `workspaceId` responses before any cache write.                                                                                                                                    | Dedicated child-process fixtures (chunking, delayed EOF, cancellation) plus `cmd-mox` command fixtures.                               | Negative control: foreign `workspaceId` or oversized stdout triggers `ProtocolError` and leaves `remote-cache.sqlite3` untouched.                                                                                                  | External Lody CLI output format may evolve past `0.118.1`.                                               |
| `VER-006`     | `REQ-006`, `GAP-006` | GitHub App client mints RS256 JWTs with <= 10 min lifetime, exchanges and refreshes installation tokens in memory only, partitions GraphQL batches strictly by `installation_id`, rejects PEM files looser than `0o600`, purges private rows on `app_id` change or uninstall, and writes zero key/JWT/`ghs_` bytes to SQLite or logs. | Unit and integration suite using ephemeral RSA test keys and an in-process mock HTTPS transport plus SQLite/log byte-scan assertions. | Negative controls: world-readable PEM (`0o644`), cross-installation batch attempt, expired/revoked `401` token, and uninstalled repo (`not_installed`) each fail closed without leaking secrets or corrupting other installations. | Requires real GitHub App registration and installation permissions for live smoke verification.          |

_Table 8: Design-level verification obligations and non-vacuity controls._

### 7.1 ExecPlan handoff and readiness

Check each new route against the
[Studio amendment to ADR 009](adrs/adr-0009-enrichment-command-query-boundary.md#2026-12-27-studio-read-through-cache).

The [Issue Studio implementation](execplans/issue-to-prompt-studio.md) delivers
slices 1, 2, 4 and 6 and the catalogue portion of slice 3. Session history and
roadmap export remain outside this implementation.

The API worker shares one refresh per resource and scope. It reuses linked
repositories and installation access for 30 minutes, dispatch catalogues for 10
minutes and issues and comments for five minutes. Retry delays take precedence
over a manual refresh. The browser reads four GET resources under
`/api/v1/studio/` for the active workspace.

- `repositories` reconciles Lody links with GitHub App installations.
- `issues` accepts `repo`, `label` and `q`. Without a repository it searches
  linked cached rows only. For one repository a conditional REST read can
  revalidate the stored list. A changed response triggers a GraphQL read of the
  50 most recently updated open issues.
- `issue` requires `repo` and a positive `number`. It loads the last 20 comments
  and extracts a combined plan from CodeRabbit comments.
- `lody-catalogues` replaces five workspace lists together. One shared refresh
  reads them in turn, each bounded to 30 seconds and 4 MiB. `CatalogueRefresh`
  in `ishiban/studio_catalogue_refresh.py` keeps each validated list in memory
  while the others wait for a permitted start, so five successful commands are
  enough. A list expires after ten minutes. The published snapshot carries the
  read time of its oldest list. A request leaves when the refresh has to wait
  and reports `deferred`. No watermark records that, because no command failed.
  A wait beyond two minutes ends the refresh, and the next request resumes it.
  A restart loses unpublished lists only.

Each route accepts `refresh=1`. A warm failure returns stale evidence with a
fixed error category. A failed cold read without usable rows returns HTTP 503.
The CLI preview stays in the browser. Demo mode skips all four resources and
the board snapshot.

- **Explicit write dispatch (`lody session create`, `chat`, `cancel`):**
  **Blocked on governance (`GAP-005`)** until a dedicated write-boundary ADR
  amends ADR 009.
- **Session tool-call drawers (`GAP-002`):** **Blocked on upstream Lody CLI**
  until Lody exposes structured tool-call records publicly.

## 8. Alternatives considered and rejected

| Alternative                                                                  | Why considered                                                                | Reason rejected                                                                                                                                                                                                                             |
| ---------------------------------------------------------------------------- | ----------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Add remote cache tables inside `observatory.sqlite3`                         | One SQLite file to open and inspect.                                          | Violates ADR 009 collector-only journal ownership, couples disposable cache resets to Alembic journal migrations, and mixes 218 KiB roadmaps and 16 KiB prompts into journal WAL checkpoints.                                               |
| Store cached payloads as flat JSON files in `~/.cache/ishiban/`              | Simple file-per-object write path.                                            | Lacks atomic multi-table updates (`roadmap_documents` + `roadmap_items` + `roadmap_dependencies`), lacks indexed reverse-dependency and `(repository, state, updated_at)` queries, and requires custom locking for LRU eviction.            |
| Store `.proj.md` project profiles and prompt templates in SQLite             | Single store for all studio data.                                             | Breaks portability, Git version control, and coexistence with existing Obsidian vault files (`statelet.proj.md`, `ExecPlan Prompt.md`); violates XDG separation between config (`XDG_CONFIG_HOME`) and disposable cache (`XDG_CACHE_HOME`). |
| Use `gh api` CLI subprocesses with the operator's personal GitHub user token | Zero new Python HTTP/JWT dependencies and reuses existing `gh` login.         | Shares one 5,000 REST/hr and 5,000 GraphQL points/hr user quota across every local tool and agent, risking personal rate-limit exhaustion across 236 repositories, and inherits broad user permissions instead of read-only App scopes.     |
| Use GitHub App user-to-server OAuth or Device Flow (`ghu_*`) tokens          | Authenticates through `ishiban-observatory` without managing a local PEM key. | User-to-server tokens (including Device Flow) still draw from the signed-in user's combined 5,000/hr personal rate limit rather than the installation's isolated pool; Device Flow is disabled on `ishiban-observatory` for this reason.    |
| Scrape rendered GitHub HTML pages like `issue-to-prompt.js`                  | Reuses the userscript DOM walker verbatim.                                    | Requires browser session cookies and breaks on GitHub CSS/DOM renames; the GitHub App GraphQL API already supplies raw Markdown bodies and comments directly with least-privilege authentication and bounded responses.                     |

_Table 9: Rejected architectural alternatives and rationale._

## References

- [XDG Base Directory Specification](https://specifications.freedesktop.org/basedir/latest/)
  (accessed 2026-12-11).
- [SQLite STRICT Tables](https://www.sqlite.org/stricttables.html) and
  [Write-Ahead Logging](https://www.sqlite.org/wal.html) (accessed 2026-12-11).
- [Authenticating as a GitHub App installation](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/authenticating-as-a-github-app-installation)
  and
  [Rate limits for GitHub Apps](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/rate-limits-for-github-apps)
  (accessed 2026-12-11).
- [GitHub GraphQL API](https://docs.github.com/en/graphql) and
  [Conditional requests in GitHub REST API](https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api)
  (accessed 2026-12-11).
- `leynos/mapsplice` commit `bc8f2b1`, `docs/roadmap-export-format.md`
  (inspected 2026-12-11).
- Local Lody CLI `0.118.1` help and read-only JSON probes (executed
  2026-12-11).

## Roadmap page implementation boundary

[ADR 0017](adrs/adr-0017-collector-roadmaps.md) extends the
[roadmap plan](execplans/roadmap-to-prompt.md). The collector warms the shared
cache on startup. It checks one page of repository events using conditional
REST requests. Only a new push triggers early revalidation. The worker retains
the previous validator after an unsuccessful export. Failure in one repository
leaves the remaining checks eligible. The periodic head check also covers event
feed failures and changes to the default branch.

The API checks the linked repository before reading a shared publication. A
matching binary digest permits fifteen minutes of reuse. `refresh=1` bypasses
this age check. Failure returns 503 and absence returns 404. Complete UTF-8
blobs are limited to one mebibyte.

A revalidation reads the commit of the requested revision without downloading
text. `head` resolves the default branch, `main` resolves `refs/heads/main` and
`release` resolves the commit of the latest release's tag. The
`roadmap_exports` table in `remote-cache.sqlite3` keeps one row per repository
and revision, keyed for reuse by that commit and the SHA-256 of the `mapsplice`
executable found on the worker's path. When both match, the stored Markdown and
export are served as `revalidated`, also after a restart. Otherwise the worker
fetches `<commit>:docs/roadmap.md`, then `<commit>:roadmap.md`, so the text
always belongs to the commit in the key, exports it, and replaces the row. A
row with no path records that neither file exists at that commit. A rejected
export is stored like a successful one, because the same binary would reject
the same text again; a timeout or spawn failure is served but not stored. The
exporter rehashes the binary only when its path, inode, size or modification
time changes.

Cache schema version 3 adds `documents_json` to the same publication and resets
disposable caches as section 4 describes. The collector and API use the same
optional discovery port for default-branch roadmaps. It reads `<commit>:docs`
with the GitHub directory query shared with the ExecPlan reader. A five-second
deadline bounds this extra read. Store direct regular file names only. An
absent tree or a non-directory object gives an empty list. A tree without
entries in the response is malformed. An undecodable cached listing leaves the
roadmap readable. A query keeps the stored row intact and the next refresh
retries discovery. A failed read logs its category, leaves a null listing and
allows the next revalidation to retry without exporting again. The roadmap
stays usable in either case.

Apply `DOCUMENT_EXCLUSIONS` and the extension policy in
`ishiban/roadmap_document_policy.py` when projecting a listing. This keeps one
policy for cached and fresh results without coupling the collector to local
project settings.

`roadmap_resolution.py` holds the refresh policy and calls GitHub, SQLite and
the exporter through ports. `CachedRoadmaps.recent` answers from the shared
cache without a GitHub request, and `RoadmapRefresher.refresh` performs the
check. Both return a `RoadmapRead`, which `studio_api.py` maps to 200, 404 or
503. The collector calls `RoadmapRefresher.collect`. If the commit and exporter
do not match a stored result, the check retires the previous row before
fetching the blob. Even if the download times out, the next read must check
GitHub again. An empty repository also retires the row. Its text, commit and
digest become empty, and the time of the check stays. An older document
therefore cannot return after a newer one was served, even when an older check
finishes last. The picker treats a retired row as if none were stored. A missing
`mapsplice` is not an outage: the read succeeds with Markdown and no export.

The earlier schema listing, diagram and bounds table predate this addition. The
strict `roadmap_exports` table in `ishiban/storage/remote_cache_schema.py` uses
`(github_host, repository)` as its primary key. Each row requires `commit_oid`,
`exporter_sha256` and `cached_at`. The path, blob ID and raw Markdown are
either all present or all absent. Export JSON is optional. The one-mebibyte
input and four-mebibyte output bounds apply per row. Each successful save
retains the current write and up to 63 other rows by descending cache time,
breaking ties by descending row ID in the same transaction. This bounds disk
growth under repository churn. Scans of more than 64 repositories can require
repeat downloads after eviction.

The read-through exception in ADR 0009 covers roadmap reads. A first visit can
populate disposable state without a separate refresh. `compose_roadmaps` in
`studio_config.py` binds the cached query and refresh command to their adapters.

Rows for private repositories follow the same access rules as cached issues. A
change of App ID deletes every private row, and an installation sync that no
longer proves access deletes that repository's rows. Both paths call
`remote_cache_privacy.py`, which lists each table that holds repository text.
It ignores the `@main` or `@release` suffix, so every revision goes together.
Add any new text table there.

The same purge retires pending reads registered with that store. Each refresh
registers before waiting for the roadmap lock. The store tracks copies by weak
reference so the registry cannot prolong the lifetime of private text. A
repository purge refuses new reads through that store until the writer exits. A
change of App or host covers every repository. The SQLite writer checks the
pending copy before saving, and the worker checks it again before serving.
Restoring access cannot revive an old read, even if the installation changes
twice during a single download. A failed transaction may leave the worker cold,
which only costs another commit check.

A damaged cache closes admission to roadmap reads before the service cancels
outstanding syncs. Direct disposal closes admission too. The worker retires
pending reads immediately and refuses new ones during disposal, file removal
and schema creation. Only successful schema initialization reopens admission.
An old lookup that finishes later remains revoked, so a retry on the new engine
cannot pick up a result from its predecessor.

Mapsplice runs under a process-local roadmap lock. Overlapping writes compare
check start times to protect a newer publication. The exporter uses the
catalogued `mapsplice` program in `ishiban/commands.py`, and `run_bytes`
captures up to four mebibytes within ten seconds. A non-zero exit is a final
rejection, like an incompatible export. A private temporary Markdown file is
closed and removed on every exit path. The browser uses Effect to validate the
version 2, 3 or 4 hierarchy. Each table row must have as many cells as its
header. The browser calculates progress from numbered tasks in the source
document. Selection cannot change completion. The Markdown outline remains
available on parser failure.

The roadmap route accepts a `revision` argument from a closed set. The default
`head` retains default-branch discovery. For external projects, `main` resolves
`refs/heads/main` and `release` resolves GitHub's `latestRelease.tagCommit`.
Any other value returns HTTP 400. The worker separates recent responses by
repository and revision. Each response identifies the revision, resolved ref
name and commit. The collector publishes only the default branch. Its existing
repository key stays unchanged. The storage adapter appends `@main` or
`@release` for the other revisions. GitHub repository names cannot contain the
separator. Release reads recheck the tag before reusing an export because the
stored commit alone cannot identify it. A missing release never falls back to a
branch.

Version 4 separates local edges from task-level `external_requires`. The viewer
binds an external project to one unique linked repository and checks workspace,
repository and revision before accepting a snapshot. Reads stop after one hop.
Only local edges determine graph layout. The ledger, inspector and graph share
the same external evidence. Open tasks block readiness and absent evidence
remains unverified. Selection changes neither the export nor Lody evidence.

A requirement names a task, a numbered detail, a section or a range within an
external roadmap. A range is an inclusive slice of that roadmap in source
order, over its tasks and numbered details. A phase or step stands for its
first task at the start of a range and its last task at the end. The slice is
judged as follows:

- Each task in the slice is judged by its own checkbox.
- A detail counts when it is an endpoint of the range, or when the range does
  not include its task. So `2.1.9.1–2.1.9.3` judges all three details, but
  `2.1.9.2–2.1.12` does not add the details of `2.1.10` or `2.1.11`.
- A selector for a single detail is judged by that detail's checkbox only.
- `2.1.8–2.1.9.1` also requires task `2.1.9`, because it precedes the detail
  in source order.
- A missing or reversed endpoint, such as `2.1.9.1–2.1.9`, leaves the
  requirement unverified.

Details never enter local progress totals.

The repository list includes a nullable `roadmapProgress` summary from a local
join on accessible default-branch publications. The repository reader projects
each cached export into totals, `roadmapReady` task numbers and an optional
`roadmapUnverified` flag. `roadmapReady` excludes candidates with external
requirements even when all local prerequisites are complete. Access checks skip
loading exports. The browser matches those numbers against unarchived sessions
in the same workspace and repository, giving unclaimed ready work priority over
in-flight work. Filters affect the dropdown only. A project-qualified fragment
selects an accessible repository before an anchor is resolved in its verified
document. The structured menu uses original Markdown line positions and section
text.

The optional `roadmapGraph` projection shares this access-controlled join. It
contains ordered task numbers, source states, outstanding local requirements,
external selectors and section membership. Completed detail requirements are
discharged before projection. It carries no titles, Markdown or session data.
The overlay does not fetch additional documents.

Scoring has two parts. `src/ui/gist/unlocks.ts` translates evidence into open
tasks and their open prerequisites. It replaces the current cached graph with
the displayed export, and reuses the revision picker's unique repository
binding and inclusive source-order range resolution. Overlapping requirements
collapse into one. Unresolved selectors and immutable open release
prerequisites mark a task as unverified. `src/unlock-policy.ts` scores those
plain records. It imports nothing from the interface, so it knows nothing about
sessions, demo data or revision pickers.

The policy first drops every task whose prerequisite chain contains an
unverified task, an unlisted task or a cycle. Such a task never becomes ready,
so it is not an ordinary outside blocker and earns no credit. The policy then
traces each actionable candidate through its reverse edges and processes a join
after every reachable parent has contributed. A join inherits the minimum
incoming credit multiplied by one half per distinct outside prerequisite. A
single task contributes once, regardless of the number of paths. Immediate,
Ambitious and Ikarean rank direct, fully enabled and weighted work
respectively. The ledger, graph and inspector share the resulting ranking. The
overlay and outlook use the existing roadmap display preferences.

The roadmap uses qualified fragments for browser history. Before pushing a new
selection it pins any implicit starting project or task to the current entry.
An address that names another project is replaced too, because it does not
describe the task on screen. Restoring a fragment never pushes a new entry. The
browser prefers an explicit project, then the last accessible project, then a
structured source.

The roadmap-only helpers in `gist/preferences.ts` store the last project, view
and filters under workspace-specific local storage keys. Dependency choices
record release overrides per source project and upstream repository. The
browser validates saved values and resolves repository names against the
current accessible set before any read. Missing or blocked storage leaves the
controls usable. Demo sessions, task selections, search terms, drafts and
remote evidence stay out of this store and the interface cookie.

The roadmap route accepts an optional `plan` task number. Only the menu
requests this projection. After the normal workspace access check,
`studio_execplan.py` asks the GitHub App for up to 20 candidates per dotted and
dashed spelling, checks up to three matching branches in name order and falls
back to `main`. Only direct Markdown blobs in `docs/execplans` qualify.
Directory reads use immutable commit identifiers within a 12-second total
deadline. The response echoes workspace, repository and task, with a nullable
plan containing branch, commit and filename. An upstream error returns HTTP
503. The browser discards stale responses and constructs GitHub links locally.

Only numbered tasks contribute to totals. A missing cache row triggers no extra
browser request. The picker overlays progress for documents opened in this
workspace. The export identity includes the reader versions so a newly
supported format replaces a cached rejection on the next check. Drafts and
selected anchors are scoped to repository and blob within a mounted workspace.
Reloading the page clears that memory. Persistent indexing and external vault
discovery remain proposed. Both prompt pages share the cancellable read hook
and command builder.

### Local prompt configuration

[ADR 0019](adrs/adr-0019-roadmap-prompt-bank.md) implements the local template
and profile boundary. The browser uses
`/api/v1/roadmap-prompts?repo=owner/name` outside the read-only Studio routes.
GET returns project YAML, document overrides, template sources and a revision.
PUT replaces one named template or project profile after checking that
revision. A conflict returns HTTP 409. POST renders the supplied text and task
facts without writing a file. The browser checks workspace and repository
identity and cancels obsolete previews.

The shared ExecPlan template owns the planning workflow. A profile such as
[Weaver](examples/weaver.proj.md) owns reusable project constraints, skills,
verification settings and gates. Selected task facts override both sources. The
editor seeds empty project references once per draft, preserving a non-empty
project list or inherited template list. `document_choice` in
`ishiban/roadmap_profile.py` makes this decision, including what to use when
discovery finds nothing, and the editor applies it. Saving a project pins the
edited paths. Saving template inheritance records `document_source: template`
so that even an empty template list stays authoritative. Discovery never writes
a profile.

The worker accepts JSON bodies up to 512 KiB. The bank holds up to 64 templates
and one mebibyte in total, including the starters. Files are limited to 64 KiB,
YAML to 32 KiB and rendered prompts to 131,072 UTF-8 bytes (measured before
blank lines are collapsed and the result is stripped). Template loops iterate
over at most 256 list members. Reference names are never dereferenced. The
journal, disposable cache, presentation cookie and Lody stay independent of
configuration writes. The Markdown fallback retains unsaved prompts in page
memory across task and repository selection while its source blob is unchanged.
It keys fallback drafts by source position because two checkboxes can share a
number. Workspace, mode, repository, path and blob distinguish independent
sources, and a new blob starts a new draft without borrowing text from a
previous revision.

## Session viewer implementation boundary

The [session viewer plan](execplans/lody-session-viewer.md) implements the
explicit history read in section 2.4. The browser reads a board snapshot and
uses its existing family grouping and annotations. It sends `workspaceId`,
`sessionId`, and the session's `lastEventId` as `revision` to
`GET /api/v1/studio/history`. The worker verifies the specific projection
before reading and again after the CLI returns. Unknown sessions return 404,
changed revisions return 409, and unavailable history returns 503. A failed
retained-turn read also returns 503.

Lody 0.122.0 reports `hasMore` with every reply and `total` only for a session
on the same machine. The response keeps both, with a null `total` when the
count is unknown, and the browser then reports only what it loaded.

Only this resource reads visible history. Two concurrent reads are permitted.
Each has a 30-second deadline, a four-mebibyte envelope limit, and limits of
250 entries and 256 kibibytes per message. A worker keeps eight recent
selections for fifteen seconds using the shared expiry and eviction helpers. An
owned timer removes each entry when the fifteen seconds elapse, even if the key
is never read again. Refresh and capacity eviction cancel obsolete timers. At
most two in-flight read tokens are retained, so a late older read cannot
replace a completed refresh in the eight-entry cache. `refresh=1` bypasses
reuse. Responses carry `Cache-Control: no-store`. Persistent transcript storage
and offline replay remain proposed. The viewer retains no message text after a
worker restart. The collector never reads history and the journal receives no
derived events. Visible `system` operation completion entries emitted by
installed Lody 0.118.1 are accepted as literal text. For each validated visible
message with an explicit `author.turnId`, the worker reads a matching retained
turn from the selected workspace, session and revision. It queries at most 250
distinct IDs and returns only state, duration and a bounded terminal error. The
combined UTF-8 bytes of requested IDs cannot exceed two mebibytes, allowing
long retained IDs without an arbitrary 255-character cut-off. When the ID, byte
or row limit prevents a complete lookup, the worker suppresses all requested
IDs. The response also lists IDs shared by multiple retained turns. The browser
suppresses turn facts for those IDs before checking current `latestTurn`,
`activeTurns`, or retained evidence. For unambiguous IDs, it checks the exact
user or assistant turn ID and gives current facts precedence. An unmatched
message remains literal text without an inferred outcome.

The server's `history_facts.attribute_turns` decides which retained rows can
supply evidence. Storage bounds the query and decodes rows. The browser's
preference for current facts affects display only. After the join the worker
checks the revision both before and after resolving the owner and connection,
because the journal can advance during either lookup. This join leaves the
journal unchanged and keeps transcript text out of persistent storage.

The 2026-12-13 unattended implementation took an exception to the viewer plan's
1,400-added-line tolerance. The assessed layer had 1,583 added lines, including
the retained-turn linkage and its regression coverage. The long-ID and
ambiguous-ID repairs belong to that same correctness boundary, so splitting
them from the viewer would leave an intermediate version able to attribute an
outcome to the wrong message. The plan's
[outcomes](execplans/lody-session-viewer.md#outcomes--retrospective) record the
later scope against both original tolerances. All read, concurrency and size
bounds still apply. The
[revision note](execplans/lody-session-viewer.md#revision-note) records the
exception, the cache and presentation changes, and the final revision check.
