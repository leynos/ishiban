# Repository layout

This page locates the proof of concept's runtime components and verification.

- `ishiban/studio_api.py`, `studio_service.py` and `studio_responses.py` serve
  the read-only Studio routes and coalesce concurrent reads.
- `ishiban/studio_lody.py` and `studio_lody_decoders.py` validate the workspace
  catalogues. `studio_github.py`, `studio_github_readers.py` and
  `issue_prompt.py` reconcile GitHub access, issues and extracted plans.
- `ishiban/storage/remote_cache*.py` manages the disposable
  `$XDG_CACHE_HOME/ishiban/remote-cache.sqlite3` schema and queries.
- `ishiban/roadmap_prompt_api.py` handles local prompt configuration.
  `roadmap_bank.py` owns portable files and `roadmap_examples.py` the starter
  data. `roadmap_context.py` and `roadmap_render.py` build and render task
  prompts for `src/ui/issue-studio/prompt-bank.tsx`.
- `ishiban/studio_roadmap.py` reads and exports linked Markdown documents.
  `src/ui/gist/` owns the version 2 schema, progress calculations, phase
  catalogue, structured ledger, graph and anchor inspector.
- `src/studio-contracts.ts` validates Studio responses. `src/ui/issue-studio/`
  owns the ledger, prompt recipes, CLI preview, styles and offline examples.
- `ishiban/domain.py` defines typed observer and catalogue records.
- `ishiban/runtime_evidence.py` selects pure runtime and turn-transition plans.
- `ishiban/protocol.py` validates the read-only CLI boundary.
- `ishiban/workflow.py` classifies explicit PR stages.
- `ishiban/primary_pr.py` selects the primary PR and classifies its
  non-default target branch, including retained terminal facts.
- `ishiban/lody.py` owns bounded Lody subprocess reads; GitHub lookup symbols
  are imported from their owning `ishiban/github_*` modules.
- `ishiban/xdg_paths.py` owns XDG Base Directory resolution for
  `XDG_STATE_HOME`, `XDG_CONFIG_HOME`, and `XDG_CACHE_HOME`.
- `ishiban/github_app_config.py`, `ishiban/github_app_http.py`,
  `ishiban/github_app_auth.py`, and `ishiban/github_app_transport.py` own
  non-secret `[github_app]` configuration loading, strict `0o600` PEM key
  validation, RS256 App JWT signing (`joserfc`), single-flight in-memory
  installation token exchange, owner-to-installation routing, and bounded
  `httpx2` GraphQL/REST transport for `ishiban-observatory`.
- `ishiban/github_pr.py` orchestrates bounded read-only GitHub GraphQL
  pull-request lookups; `ishiban/github_query.py` builds the selections,
  `ishiban/github_transport.py` adapts board PR lookups onto
  `GitHubAppTransport`, and `ishiban/github_translation.py` maps provider facts
  into domain values.
- `ishiban/pr_identity.py` owns canonical GitHub pull-request URL identity.
- `ishiban/default_branch_cache.py` owns the bounded LRU/TTL repository
  default-branch cache and its batch/cache resolution shared by collector and
  inspector PR lookups.
- `ishiban/background_tasks.py` owns bounded read-only Lody automation-wait
  and session-schedule probes plus per-source background-task tracking.
- `ishiban/session_status.py` owns bounded read-only
  `lody session status --json` reads and decoders for native background-work
  detection and orphaned-turn idle confirmation.
- `ishiban/live_background_probe.py` owns bounded periodic
  `lody session status` sweeps detecting remote-machine native background work
  held on persisted-idle sessions.
- `ishiban/stale_active_reconciler.py` owns bounded targeted
  `lody session observe` refreshes for stale active projections from earlier
  generations whose catalogue row now reports `idle`.
- `ishiban/enrichment_candidates.py` owns pure candidate selection for
  unknown-activity backfills and multi-session `parentSessionId` family recency.
- `ishiban/activity_enrichment.py` coordinates bounded unknown-activity and
  multi-session family-recency sweeps under the collector's shared Lody
  concurrency semaphore.
- `ishiban/storage/enrichment_writer.py` owns atomic watermark-guarded journal
  commits for stale-active reconciliation, quiet unknown-activity backfills,
  and persisted family recency.
- `ishiban/lody_process_cleanup.py` owns bounded native CLI child contexts,
  drains pipes, and reaps children before propagating caller cancellation.
- `ishiban/catalogue_framing.py` locates complete catalogue objects
  incrementally, leaving validation to the protocol decoder.
- `ishiban/collector.py` supervises observation and catalogue reconciliation
  with the bounded lifecycle-write retry in `ishiban/collector_retry.py`;
  `ishiban/collector_catalogue.py` builds each persisted entry from stage and
  primary-target policy and applies target retention;
  `ishiban/collector_enrichment.py` owns the PR and stack fact caches, bounded
  to the current catalogue; `ishiban/collector_wiring.py` owns collector
  options, including an injectable GitHub transport and pacing sleep, and the
  state-directory lock; `ishiban/collector_defaults.py` seeds and publishes the
  shared repository default-branch cache.
- `ishiban/storage/` contains SQLAlchemy models, transactional journal writing,
  snapshot reads, and adapters that apply runtime plans to public projections;
  `ishiban/storage/repository_default_store.py` owns the shared default-branch
  cache reads, newest-observation upserts and last-use pruning.
- `ishiban/inspector_defaults.py` owns the inspector's purpose-shaped
  process-local default-branch memo.
- `ishiban/workspace_state.py` owns the workspace marker contract, refuses a
  foreign identity, and probes legacy working-directory state.
- `ishiban/interface_state.py` signs and validates browser preference cookies.
- `ishiban/lazy_activity.py` bounds and caches per-session activity reads.
- `ishiban/session_show.py` shares bounded, identity-verified session-show
  metadata reads for inspector and recency enrichment.
- `ishiban/session_recency_api.py` exposes per-session history recency for
  visible session families.
- `ishiban/activity_api.py` collects cached activity without journal writes.
- `ishiban/storage/activity_cache.py` persists runtime observations in a
  separate SQLite sidecar and owns its initialization, reads and writes.
- `ishiban/storage/annotations.py` persists user-authored task status labels
  and notes in a dedicated SQLite sidecar outside the observation journal.
- `ishiban/storage/activity_projection.py` validates cached runtime fields and
  restores them onto current metadata without database access.
- `ishiban/task_annotations_api.py` validates `GET`/`PUT` task-annotation
  requests and fans out committed changes to SSE subscribers.
- `ishiban/github_pr.py` and `ishiban/github_reviews.py` query bounded GitHub
  GraphQL pull-request batches and detect completed CodeRabbit reviews on the
  current head commit.
- `ishiban/dashboard_families.py` and `ishiban/dashboard_dump.py` group logical
  session families and assemble the read-only `GET /.json` full dashboard dump
  (summary counts, board layout, tasks, and persisted annotations) for agents.
- `ishiban/api.py` and `ishiban/api_routes.py` expose Falcon snapshots, session
  detail, health, and SSE, and coordinate process-shutdown cleanup of bounded
  readers and the shared GitHub App transport.
- `ishiban/cli.py` supplies the `ishiban collect` and `ishiban serve` commands.
- `ishiban/web_resources.py` resolves the packaged browser bundle for the
  server's lifetime, independent of the working directory.
- `migrations/` and `alembic.ini` define the local database schema history.
  Wheels include the canonical migration scripts at `ishiban/migrations/` for
  embedded initialization outside the checkout.
- `src/contracts.ts` and `src/client.ts` validate and apply browser projections.
- `src/ui/` renders the board and accessible inspector; `src/styles.css` owns
  semantic Tailwind and daisyUI styling.
- `src/ui/session-updates.ts` owns transient board update cues.
- `src/ui/session-mark.tsx` owns the shared selection contract, condition cues
  and update-pulse rendering used by table, list and exception marks.
- `src/ui/session-list.tsx` renders the roomy list presentation.
- `src/ui/lody-link.ts` resolves canonical Lody destinations for the inspector
  and board, and owns the isolated thread opener.
- `src/ui/thread-navigation.ts` maps middle-button gestures on task controls to
  one thread-navigation request.
- `src/ui/reveal-selected-mark.ts` computes and applies smooth horizontal
  board-pane scroll adjustments when the docked inspector or sticky repository
  column obscures a selected mark.
- `src/ui/panorama-banks.ts` rebalances panorama repositories across up to
  three columns by rendered tile rows (targeting at most 35 tile rows per
  column before growing).
- `src/ui/repository-links.tsx` validates live `owner/repo` identifiers and
  renders read-only GitHub issues and pull requests links in repository row
  headers, workflow-exception headings, and the session inspector.
- `src/ui/task-annotations.ts`, `src/ui/task-context-menu.tsx`,
  `src/ui/task-note-dialog.tsx`, `src/ui/task-annotation-editor.tsx`, and
  `src/ui/task-annotations.css` own the Radix right-click menu, shared note
  dialog, `Blocked` halo styling, and inspector status/note editor.
- `src/session-families.ts` derives logical family context, persisted recency
  facts, and activity from unchanged session records delivered over snapshots
  and SSE.
- `src/ui/interface-state.ts` restores preferences and serializes cookie saves.
- `src/coderabbit-rabbit.svg` vendors the monochrome Noto Emoji 18.0 Regular
  v3.002 rabbit outline (`U+1F407`, SIL OFL-1.1) served alongside built
  frontend assets for idle PRs with unpushed CodeRabbit reviews.
- `src/demo.ts` supplies isolated synthetic presentation data.
- `tests/` contains pytest, pytest-bdd, Hypothesis, Bun verification, and the
  distribution and release-workflow contracts.
- `scripts/release_*.py` are the standard-library release pipeline helpers;
  `scripts/release_dist_*.py` inspect built distributions.
- `reference/ishiban-mockup.html` is the original visual reference.
- `reference/studio-mockups/` holds standalone HTML references (`index.html`,
  `issue-to-prompt.html`, `gist-roadmap-viewer.html`, and
  `lody-session-viewer.html`) for the proposed studio capabilities.
- `docs/execplans/initial-spike.md` records delivery and acceptance evidence.
- Runtime state lives outside the checkout by default: `$XDG_STATE_HOME/ishiban`
  or `~/.local/state/ishiban`. It holds the SQLite journal, the
  `observatory.sqlite3.activity.sqlite3` on-demand sidecar,
  `observatory.sqlite3.annotations.sqlite3` persistent task notes and status
  labels, `workspace.json`, the collector lock and `interface-state.key`. An
  explicit `--state-directory` may place it anywhere. Non-secret GitHub App
  configuration (`config.toml`) and the `0o600` private key (`github-app.pem`)
  live in `$XDG_CONFIG_HOME/ishiban` (default `~/.config/ishiban`) or an
  explicit `--config-directory`.
- `.ishiban/` is ignored and no longer the default. It remains the target of
  standalone Alembic commands relative to `alembic.ini`, and it can still hold
  legacy working-directory state from earlier builds. The
  [users' guide](users-guide.md#migrate-working-directory-state) describes the
  manual move.
- `ishiban/web/` is ignored output built by Bun and Tailwind and shipped
  inside the Python package for Falcon to serve. `--web-root` selects an
  alternative directory during development.

Run commands and operational limits are documented in the
[Users' guide](users-guide.md). Internal conventions are in the
[Developers' guide](developers-guide.md).
