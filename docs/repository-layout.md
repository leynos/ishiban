# Repository layout

This page locates the proof of concept's runtime components and verification.

- [architecture.toml](../architecture.toml) groups Python dependencies for
  Hecate. The [policy checks](developers-guide.md#policy-dependencies) run
  through `make architecture`.
- `ishiban/studio_api.py`, `studio_service.py` and `studio_responses.py` serve
  the read-only Studio routes. `studio_flights.py` coalesces concurrent reads
  and `studio_recovery.py` repeats a read after replacing a damaged cache.
  `studio_config.py` defines `StudioServiceConfig`, the service's injected
  dependencies.
- `ishiban/pr_inference.py` decides what a tracked upstream implies.
  `ishiban/worktree_upstreams.py` reads the upstream from Git,
  `ishiban/github_branch_prs.py` asks GitHub about it, and
  `ishiban/inferred_pull_requests.py` caches the answers for the collector.
- `ishiban/observer_ownership.py` keeps one user's collectors from observing the
  same workspace twice.
- `ishiban/agent_evidence.py` finds agent labels in the journal and Studio's
  cache before Lody is asked.
- `ishiban/lody_membership.py` records which sessions the last online list
  named.
- `ishiban/lody_allowance.py` limits the collector's optional Lody reads.
  `lody_turns.py` lets the automation and schedule lists take the next slot.
  `lody_traffic.py` measures what each one receives and `tcp_counters.py` reads
  the kernel's counters for it.
- `ishiban/lody_usage.py` counts Lody commands by operation and
  `lody_usage_api.py` reports the totals over HTTP and MCP.
- `tools/measure_lody_egress.py` runs one workload with `lody-socket-probe.mjs`
  loaded and totals the bytes that its Lody commands moved.
- `ishiban/studio_catalogue_refresh.py` keeps validated Lody lists while a
  refresh waits for its next permitted start.
- `ishiban/studio_lody.py` and `studio_lody_decoders.py` validate the workspace
  catalogues. `studio_github_selection.py` decides access and
  `studio_github.py` coordinates reconciliation. `studio_github_readers.py`
  decodes GraphQL into `IssueFacts` and `CommentFacts`.
  `studio_github_responses.py` assembles responses and `issue_prompt.py`
  extracts plans. `github_facts.py` defines the values that they exchange with
  the cache, and `studio_payloads.py` formats cached records for the browser.
- `ishiban/storage/remote_cache*.py` manages the disposable
  `$XDG_CACHE_HOME/ishiban/remote-cache.sqlite3` schema and queries. Issue
  upserts live in `remote_cache_issue_queries.py` and issue reads in
  `remote_cache_issue_reads.py`; repository access and quota live in
  `remote_cache_repositories.py`; catalogue projections live in
  `remote_cache_lody_readers.py`; `remote_cache_clock.py` stamps cache rows
  with UTC wall-clock time; `remote_cache_watermarks.py` writes a sync
  watermark in the transaction of the rows that it describes, and
  `remote_cache_privacy.py` removes private text when access ends.
- `ishiban/roadmap_prompt_api.py` handles local prompt configuration.
  `roadmap_bank.py` reads and conditionally saves the bank through a port that
  `roadmap_files.py` implements on disk. `roadmap_profile.py` holds the pure
  template, settings and revision rules, `roadmap_documents.py` the YAML codec
  and `roadmap_examples.py` the starter data. `roadmap_context.py` builds task
  or step facts and validates branch overrides. `roadmap_render.py` uses these
  facts to render prompts for `src/ui/issue-studio/prompt-bank.tsx`.
- `ishiban/collector_roadmaps.py` runs the background roadmap task, and
  `roadmap_collection.py` decides when each repository needs a check.
  `studio_roadmap.py` serves linked documents to the API and the collector.
  `studio_github_directory.py` shares directory queries with the ExecPlan
  reader. `roadmap_document_policy.py` selects default document paths.
  `studio_roadmap_reads.py` reads them from GitHub, `studio_roadmap_github.py`
  decodes the replies and `studio_roadmap_results.py` describes the outcome for
  the browser and the log. `studio_execplan.py` finds the execution plan for
  one roadmap task, and `roadmap_plans.py` decides which branches and files
  identify it. `roadmap_summary.py` judges progress and readiness, and
  `roadmap_picker.py` translates stored exports for it and for the browser.
  `repository_access.py` decides what an incomplete discovery still proves, and
  `studio_github_binding.py` owns or borrows the GitHub client. `collect` and
  `serve` share the flags in `cli_directories.py`. `roadmap_resolution.py`
  decides when a stored export can be reused, `roadmap_exporter.py` defines the
  exporter port and runs `mapsplice`, and `storage/remote_cache_roadmaps.py`
  stores the result. `src/ui/gist/` owns the export schema in `format.ts`, the
  Demo samples in `samples.ts`, progress calculations in `model.ts`, and the
  phase catalogue, structured ledger, graph and anchor inspector.
  `roadmap_step_excerpt.py` and `src/ui/gist/step-excerpt.ts` select complete
  original step Markdown for MCP and the browser. `src/ui/gist/step-prompt.ts`
  checks source task order against the export, and
  `src/ui/issue-studio/step-draft.tsx` edits its separate prompt draft.
- `ishiban/collector_log.py` runs the event log indexer. `event_log.py`
  classifies journal transitions, `log_wording.py` words them,
  `storage/event_log.py` writes the SQLite sidecar,
  `storage/event_log_reader.py` reads it, `storage/log_search.py` tokenizes
  both sides, and `event_log_api.py` serves the pages to `src/ui/event-log.tsx`.
- `src/ui/application.tsx` renders the shared header: the brand bar,
  data-source buttons and page tabs, including **Sessions**. `src/styles.css`
  imports its styles from `src/ui/app-header.css`. `src/ui/page-heading.tsx` is
  the capability heading reused by the Issue, Roadmap and Sessions pages.
- `src/unlock-policy.ts` scores the work that completing one roadmap task
  releases. `src/ui/gist/unlocks.ts` supplies its evidence.
- `src/studio-contracts.ts` validates Studio responses. `src/ui/issue-studio/`
  owns the ledger, prompt recipes, CLI preview, styles and offline examples. Its
  `composer-memory.ts` keeps edits while selections and reads change.
  `command-parents.ts` decides which sessions a command may name as a parent.
- `ishiban/domain.py` defines typed observer and catalogue records.
- `ishiban/runtime_evidence.py` selects pure runtime and turn-transition plans
  and holds typed recency evidence passed to storage.
- `ishiban/observation.py` defines plain catalogue, lifecycle and diagnostic
  facts and the two read-only source ports.
- `ishiban/lody_source.py` adapts the Lody catalogue and observer stream,
  with `ishiban/protocol.py` validating the CLI boundary.
- `ishiban/workflow.py` classifies explicit PR stages.
- `ishiban/primary_pr.py` selects the primary PR and classifies its
  non-default target branch, including retained terminal facts.
- `ishiban/commands.py` declares the allowlisted `lody`, `gh` and `mapsplice`
  programs in one Cuprum project catalogue, binds each to the caller's
  executable, and owns the live-byte and bounded-capture boundary; it starts
  children and streams bytes but does not frame their contents.
- `ishiban/lody.py` owns the typed Lody JSON reads and their framing on
  `ishiban/commands.py`; `ishiban/lody_observer.py` owns the long-lived
  observer line stream and its bounded hand-off queue. GitHub lookup symbols
  are imported from their owning `ishiban/github_*` modules.
- `ishiban/xdg_paths.py` owns XDG Base Directory resolution for
  `XDG_STATE_HOME`, `XDG_CONFIG_HOME`, and `XDG_CACHE_HOME`.
- `ishiban/github_app_config.py`, `ishiban/github_app_http.py`,
  `ishiban/github_app_auth.py`, `ishiban/github_app_batch.py`,
  `ishiban/github_app_diagnostics.py`, `ishiban/github_app_limits.py`, and
  `ishiban/github_app_transport.py` own non-secret `[github_app]` configuration
  loading, strict `0o600` PEM key validation, RS256 App JWT signing
  (`joserfc`), single-flight in-memory installation token exchange,
  owner-to-installation routing, and bounded `httpx2` GraphQL/REST transport for
  `ishiban-observatory`.
- `ishiban/github_pr.py` orchestrates bounded read-only GitHub GraphQL
  pull-request lookups; `ishiban/github_query.py` builds the selections,
  `ishiban/github_transport.py` adapts board PR lookups onto
  `GitHubAppTransport`, and `ishiban/github_translation.py` maps provider facts
  into domain values.
- `ishiban/github_app_lookup.py` owns the client behind the inspector's title
  lookups: it builds it on first use, bounds each lookup and closes it.
- `ishiban/pr_identity.py` owns canonical GitHub pull-request URL identity.
- `ishiban/default_branch_cache.py` owns the bounded LRU/TTL repository
  default-branch cache and its batch/cache resolution shared by collector and
  inspector PR lookups.
- `ishiban/background_tasks.py` owns bounded read-only Lody automation-wait
  probes. `ishiban/background_schedule.py` adapts bounded Lody schedule pages,
  while `ishiban/background_schedule_policy.py` owns pure continuation,
  verification and checkpoint policy. `ishiban/background_state.py` owns
  retained source memberships, availability transitions and commits the
  proposed schedule checkpoint. `ishiban/background_policy.py` classifies
  native status facts without process or storage effects.
  `ishiban/background_diagnostics.py` owns probe warnings;
  `ishiban/read_failure.py` shares fixed read-failure categories with GitHub.
  `ishiban/storage/background_sources.py` translates saved projection rows into
  validated source facts before tracker hydration.
- `ishiban/native_status_reader.py` owns the single typed, bounded native
  status read through the shared identity-bound status decoder.
  `ishiban/native_probe.py` runs one status probe and logs its failure category.
  `ishiban/live_background_probe.py` holds the published catalogue and owns
  guarded native publication, and `ishiban/collector_publication.py` commits
  catalogue rows before exposing them to the sweeper.
- `ishiban/quiet_queue.py` owns the pure order and waits of quiet-session
  polls, and `ishiban/quiet_selection.py` the pure choice of read.
  `ishiban/storage/quiet_rows.py` loads the live sessions,
  `ishiban/storage/session_activity.py` decodes the facts that count as an
  update, `ishiban/storage/settled_sessions.py` keeps final answers,
  `ishiban/storage/poll_facts.py` offers those to the queue,
  `ishiban/poll_admission.py` checks a poll again before it starts a process,
  `ishiban/read_pacer.py` spaces the reads, and `ishiban/quiet_polls.py` runs
  the loop. `ishiban/collector_polls.py` connects them to one collector.
- `ishiban/source_budgets.py` divides the Lody process permits between a
  collector's sources. `ishiban/shared_admission.py` nests one limit inside
  another, for these shares and for the last check of a poll.
- `ishiban/session_status.py` owns shared bounded status transport and
  confirmed-idle reads, returning typed `IdleStatusOutcome` values with fixed
  failure categories. `ishiban/session_status_decode.py` decodes
  identity-matched status facts for both native background-work detection and
  orphaned-turn idle confirmation; `decode_status_facts_strict` raises
  `msgspec.DecodeError` so malformed status JSON maps to the `protocol` failure
  category.
- `ishiban/stale_active_reconciler.py` owns bounded targeted
  `lody session observe` refreshes for stale active projections from earlier
  generations whose latest catalogue row reports `idle`, requiring synced
  persisted evidence and guarding each commit against a newer catalogue;
  `ishiban/stale_active_candidates.py` owns the typed candidate rule;
  `ishiban/stale_active_read.py` owns the targeted reader port, typed read
  outcomes and pure classification; `ishiban/stale_active_diagnostics.py` owns
  the outcome counters and `log_sweep`. The Lody adapter in
  `ishiban/live_background_probe.py` reduces discovered session rows to idle
  session IDs before reconciliation, and
  `ishiban/storage/projection_evidence.py` decodes a stored row into a typed
  candidate.
- `ishiban/enrichment_candidates.py` owns pure candidate selection for
  unknown-activity backfills and multi-session `parentSessionId` family
  recency, including explicit `recencyState` publication and the
  unchecked-member retry rule.
- `ishiban/enrichment_envelopes.py` uses `build_targeted_envelope` to give
  targeted collector reads deterministic journal stream identities. Unknown
  activity streams include the private execution fence so a fresh read after
  changed evidence is not deduplicated against an earlier result.
- `ishiban/storage/enrichment_writer.py` owns atomic watermark-guarded journal
  commits for stale-active reconciliation, quiet unknown-activity backfills,
  and persisted family recency. `ishiban/storage/enrichment_commit.py` owns the
  typed committed, duplicate and declined outcomes, generation and
  duplicate-stream lookups, and finalizes the quiet commit in one transaction.
  `ishiban/storage/stale_reconciliation.py` reuses `ReconcileStamp` from
  `ishiban/enrichment_envelopes.py`, owns the typed targeted `Committed` and
  `Rejected` results, and builds the reconciliation envelope.
  `ishiban/storage/projection_evidence.py` owns the private enrichment fence
  decoder and comparison.
- `ishiban/catalogue_framing.py` locates complete catalogue objects
  incrementally, leaving validation to the protocol decoder.
- `ishiban/source_supervision.py` coordinates independent lifetimes through
  `SourceLifecycle` and `ObservationJournal` in
  `ishiban/observation_journal.py`.
- `ishiban/source_workers.py` constructs peer workers and reconciles
  catalogues using the background evidence loader from collector wiring.
- `ishiban/refresh_policy.py` computes the refusal schedule and classifies
  refresh outcomes from explicit inputs.
- `ishiban/source_refresh.py` runs that schedule with shared refresh slots,
  sleep and timeouts. It separates per-worker counts from the warning sink.
- `ishiban/source_health.py` owns typed phase transitions, generation access
  and workspace conflict decisions. `ishiban/storage/source_health.py` applies
  those decisions. `ishiban/storage/health_queries.py` reads attachments and
  joins provider phases into snapshots and replay.
- `src/source-health.ts` resolves the source responsible for a session's
  evidence generation and startup baseline. `src/ui/source-health.tsx` presents
  provider health alongside the browser connection status.
- `ishiban/collector.py` supervises observation and catalogue reconciliation;
  `ishiban/observer_generation.py` runs one observation stream and reaps its
  auxiliary tasks. `ishiban/collector_health.py` translates catalogue outcomes
  into warnings and publishes lifecycle health. `ishiban/collector_retry.py`
  owns bounded generation, ingestion, catalogue and health retry operations for
  that collector; `ishiban/observer_backoff.py` chooses the wait before the
  next observer generation, in minutes after Lody refuses the stream;
  `ishiban/observer_diagnostics.py` recognizes Lody's unversioned error records
  so the collector keeps following; `ishiban/collector_catalogue.py` merges
  listed PRs with cached facts and resolves each persisted entry through
  `resolve_session_entry` from a `SessionEvidence` bundle of cached PR facts,
  stack facts and default-branch cache, then applies retention and restoration
  policy against `PersistedCatalogueFacts`; `ishiban/collector_enrichment.py`
  owns the PR and stack fact caches, bounded to the current catalogue, and
  exposes `enrich_pull_requests` to select URLs, delegate lookup and update
  default-branch facts for the collector, which no longer selects URLs locally;
  `ishiban/collector_wiring.py` owns collector options, including an injectable
  GitHub transport and pacing sleep, and the state-directory lock;
  `ishiban/collector_defaults.py` seeds and publishes the shared repository
  default-branch cache.
- `ishiban/storage/` contains SQLAlchemy models, transactional journal writing,
  snapshot reads, and adapters that apply runtime plans to public projections;
  `ishiban/storage/enrichment_writer.py` owns the store's targeted
  watermark-guarded persisted-observation write and current metadata retention;
  `ishiban/storage/projection_evidence.py` validates presence and stored
  execution watermarks before adapting keys into typed runtime policy inputs;
  `ishiban/storage/collector_boundary.py` translates retryable database faults
  for collector calls without changing the general Store API;
  `ishiban/storage/replay.py` resolves a repeated stream identity to its
  committed cursor or a skipped-snapshot receipt; and
  `ishiban/storage/repository_default_store.py` owns the shared default-branch
  cache reads, newest-observation upserts and last-use pruning.
- `ishiban/turn_fields.py` encodes the public turn shape that stored
  projections and visible history share, without database access.
- `ishiban/inspector_defaults.py` owns the inspector's purpose-shaped
  process-local default-branch memo.
- `ishiban/workspace_console.py` presents legacy migration notices, marker
  errors and startup readiness.
- `ishiban/workspace_identity.py` selects the collector identity and decides
  whether the requested workspace can replace the saved one.
- `ishiban/workspace_state.py` reads and publishes workspace markers and
  probes legacy working-directory state. The CLI reports identity conflicts.
- `ishiban/interface_state.py` signs and validates browser preference cookies.
- `ishiban/lazy_activity.py` bounds and caches per-session activity reads.
- `ishiban/session_show.py` shares bounded, identity-verified session-show
  metadata reads for inspector and recency enrichment.
- `ishiban/enrichment_families.py` resolves present catalogue rows into
  deterministic multi-session families.
- `ishiban/storage/enrichment_projections.py` translates stored mappings into
  typed selector inputs.
- `ishiban/enrichment_readers.py` makes reader ownership explicit through
  `InjectedReaderPorts`, `OwnedReaderPorts` and `ExecutorOwnedReaderPorts`,
  builds pairs with `create_owned_readers`, and closes them with
  `close_readers` or `closing_readers`.
- `ishiban/enrichment_idle.py` applies the typed idle-contradiction policy;
  `ishiban/enrichment_commits.py` dispatches guarded quiet commits; and
  `ishiban/enrichment_sweep_logging.py` emits the aggregate sweep summary.
- `ishiban/enrichment_selection.py` selects stateless, caller-rotated pages
  of family-recency candidates and translates discovered session rows into
  domain `CatalogueFacts`.
- `ishiban/enrichment_sweep.py` orchestrates bounded readers and guarded
  journal writes through those units.
- `ishiban/activity_enrichment.py` wires collector enrichment to the shared
  four-slot Lody semaphore and a two-worker executor. Recency reads and
  quiet-session polls share that budget; the long-lived observer and catalogue
  reads run outside it. Each recency sweep pages at most 64 members, and its
  rotation offset advances only after a sweep succeeds.
- `ishiban/session_history.py` reads bounded visible history for one selected
  session revision through its registered owner, with its own slots and
  deadline. `ishiban/history_cache.py` holds a few recent replies until they
  expire. `ishiban/history_facts.py` holds the provider-neutral messages, their
  checks and the retained-turn attribution rules. `ishiban/lody_history.py`
  runs and decodes the Lody command. `ishiban/session_conversations.py` joins
  retained turns to that history and publishes it only while the selection
  still holds, and `ishiban/session_history_api.py` maps each outcome to an
  HTTP response. `ishiban/storage/turn_evidence.py` attaches its exact-ID turn
  lookups to `Store` as `store.turn_evidence`, beside `store.enrichment`.
- `src/ui/session-viewer/` holds the Sessions page: `viewer.tsx` lists the
  sessions, `history.tsx` renders one conversation, `history-frame.ts` builds
  its request and checks the reply, and `demo-history.ts` supplies Demo text.
- `ishiban/session_recency_api.py` exposes per-session history recency for
  bounded on-demand callers; the board receives proactive recency over SSE.
- `ishiban/activity_api.py` adapts single-session GET requests, including the
  HTTP 404 and 503 responses for missing sessions and storage failures.
- `ishiban/activity_resolution.py` separates stored activity queries, live
  observation and sidecar saves, and prepares each batch for the HTTP adapter.
- `ishiban/activity_sidecar.py` adapts the workspace store to the activity
  resolver and owns sidecar metadata and storage error translation.
- `ishiban/batch_activity_api.py` streams bounded activity response frames.
- `ishiban/provider_sweep.py` binds collector probes to a recorded owner,
  source generation and typed session projection.
- `ishiban/provider_enrichment.py` routes peer activity and recency through
  that scope and its guarded commit dispatcher.
- `ishiban/history_time.py` validates bounded recency timestamps.
- `ishiban/api_readers.py` binds API readers to the configured providers.
- `ishiban/provider_read.py` translates provider failures into typed results.
- `ishiban/session_reads.py` selects the recorded owner for live reads.
  This replaces the legacy-only adapter in the removed
  `ishiban/legacy_reads.py`.
- `ishiban/session_read_ports.py` defines the local `SessionQueries` reads and
  the separate `PublishNative` command.
- `ishiban/session_read_results.py` verifies provider responses and classifies
  them as typed outcomes. It defines the silent `ReadEvents` defaults.
- `ishiban/session_read_fence.py` checks whether the source generation and
  session evidence still match after a read.
- `ishiban/session_read_diagnostics.py` records fixed failure categories and
  pseudonymous identity tags.
- `ishiban/storage/session_queries.py` decodes plain domain projections, pairs
  display metadata with activity facts in an adapter-owned `CapturedProjection`
  and binds queries and the separate native publication command to the
  workspace store.
- `ishiban/storage/activity_cache.py` extends `SidecarDatabase` and persists
  runtime observations in a separate SQLite sidecar, owning table reads,
  writes, pruning and merges.
- `ishiban/storage/database.py` defines `SidecarDatabase`,
  `sidecar_database_url` and `ensure_sidecar_table`, owning shared sidecar
  engine lifecycle, initialization guards and bounded SQLite lock retries for
  `ActivityCache` and `TaskAnnotationsStore`.
- `ishiban/task_annotation_policy.py` owns pure annotation statuses, limits,
  validation, edit planning and `TaskAnnotationCapacityError`;
  `ishiban/task_annotations_app.py` owns the serialized commit-and-publish use
  case and `TaskAnnotationCoordinator` shared with SSE baseline registration,
  over narrow repository and publisher ports.
- `ishiban/storage/annotations.py` persists user-authored task status labels
  and notes in a dedicated SQLite sidecar outside the observation journal.
- `ishiban/storage/activity_projection.py` validates cached runtime fields and
  restores them onto current metadata without database access.
- `ishiban/annotation_sse.py` owns annotation SSE envelope serialization,
  fan-out, bounded subscriber queues and runtime diagnostic counters;
  `ishiban/task_annotations_api.py` validates `GET`/`PUT` task-annotation
  requests, maps them through the application use case, constructs HTTP
  response envelopes and groups the shared broadcaster and coordinator as
  `AnnotationStream`.
- `ishiban/board_navigation.py` decides which destinations an owner can offer.
  `ishiban/lody_links.py` formats bounded native URLs.
  `ishiban/public_projection.py` serializes capabilities and navigation.
- `ishiban/board_health.py` derives source and aggregate status from typed
  facts. `ishiban/health_projection.py` maps those records to the public format.
  `ishiban/board_queries.py` resolves typed access decisions by public ID.
  `ishiban/board_presentation.py` renders ordered rows for snapshots and detail
  in `ishiban/board_api.py` and for replay in `ishiban/api.py`.
- `ishiban/dashboard_destinations.py` decodes export routes for pairing by
  `ishiban/board_navigation.py`. Legacy resolution applies only when both
  projections predate explicit navigation capabilities.
- `ishiban/github_pr.py` and `ishiban/github_reviews.py` query bounded GitHub
  GraphQL pull-request batches and detect completed CodeRabbit reviews on the
  current head commit. Review-field normalization is private to that exact-head
  comparison and is shared only across the optional login, state, and commit
  fields.
- `ishiban/dashboard_families.py` and `ishiban/dashboard_dump.py` group logical
  session families and assemble the read-only `GET /.json` full dashboard dump
  (summary counts, board layout, tasks, and persisted annotations) for agents.
- `ishiban/api.py` and `ishiban/api_routes.py` expose Falcon snapshots, session
  detail, health, and SSE, and coordinate process-shutdown cleanup of bounded
  readers and the shared GitHub App transport.
- `ishiban/health_api.py` owns the process-liveness and database-readiness
  resources used by the local API routes.
- `ishiban/__main__.py` starts a command and handles Ctrl+C during the imports.
- `ishiban/board_server.py` runs Uvicorn and ends open streams when it stops.
- `ishiban/cli.py` supplies the `ishiban collect` and `ishiban serve` commands.
  `collector_github.py` builds the client for `collect` and explains missing
  GitHub App settings.
- `ishiban/cli_directories.py` holds the directory options that `collect`
  and `serve` share.
- `ishiban/web_resources.py` resolves the packaged browser bundle for the
  server's lifetime, independent of the working directory.
- `migrations/` and `alembic.ini` define the local database schema history.
  Wheels include the canonical migration scripts at `ishiban/migrations/` for
  embedded initialization outside the checkout.
- `src/interface-state-writes.ts` serializes live preference saves.
  `src/interface-state-http.ts` connects the queue to the cookie endpoint and
  `src/preference-diagnostics.ts` reports failures to the browser console.
- `src/board-feed.ts` defines the feed and receiver contracts and owns the
  observable store. `src/board-transitions.ts` applies decoded journal changes
  and preserves eligible local activity.
- `src/main.tsx` supplies the live adapter in `src/client.ts` and the
  deterministic demo through `src/memory-feed.ts`. Only the live adapter
  decodes snapshot and stream data with the schemas in `src/contracts.ts`.
  `src/ui/application.tsx` owns mode selection and subscription lifetime.
- `src/ui/` renders the board and accessible inspector; `src/styles.css` owns
  semantic Tailwind and daisyUI styling.
- `src/session-cues.ts` computes quiet baselines and meaningful update cues.
  `src/ui/session-updates.ts` supplies the clock and schedules their expiry.
- `src/ui/session-mark.tsx` owns the shared selection contract, condition cues
  and update-pulse rendering used by table, list and exception marks.
- `src/ui/session-list.tsx` renders the roomy list presentation.
- `src/ui/inspector-queries.ts` validates scoped agent and title reads and
  separates the title refresh command from memo queries.
- `src/ui/session-link.tsx` renders `SessionLink` as an external link or a
  non-interactive label according to the resolved destination.
- `src/ui/source-health.tsx` supplies `ProviderFilter` for multi-source boards.
- `src/board-navigation.ts` checks whether the selected tab and family root
  can open together before the interface encodes a link.
- `src/ui/session-destination.ts` resolves canonical Lody destinations for the
  inspector and board, and owns the isolated thread opener.
- `src/ui/thread-navigation.ts` maps middle-button gestures on task controls to
  one thread-navigation request.
- `src/ui/reveal-selected-mark.ts` computes and applies smooth horizontal
  board-pane scroll adjustments when the docked inspector or sticky repository
  column obscures a selected mark.
- `src/ui/panorama-banks.ts` rebalances panorama repositories across up to
  three columns by rendered tile rows (targeting at most 35 tile rows per
  column before growing).
- `tests/repository-link-fixtures.tsx` mounts boards and inspectors for the
  repository link tests. Other board tests use the smaller shared fixtures.
- `src/ui/repository-links.tsx` validates live `owner/repo` identifiers and
  renders read-only GitHub issues and pull requests links in repository row
  headers, workflow-exception headings, and the session inspector.
- `src/ui/task-annotation-model.ts`, `src/ui/task-annotation-api.ts`,
  `src/ui/use-task-annotations.ts`, `src/ui/task-context-menu.tsx`,
  `src/ui/task-note-dialog.tsx`, `src/ui/task-annotation-editor.tsx`, and
  `src/ui/task-annotations.css` own pure annotation lookups and merge policy,
  injected fetch/clock transport, React overlay state, the Radix right-click
  menu, shared note dialog, `Blocked` halo styling, and inspector status/note
  editor.
- `src/session-families.ts` derives logical family context and activity from
  unchanged session records delivered over snapshots and SSE.
  `src/recency-facts.ts` maps the collector-published `recencyState` to browser
  `RecencyFact` values without comparing raw activity watermarks.
- `src/ui/interface-state.ts` binds React controls to the selected writer.
- `src/coderabbit-rabbit.svg` vendors the monochrome Noto Emoji 18.0 Regular
  v3.002 rabbit outline (`U+1F407`, Copyright 2013 Google LLC, SIL OFL-1.1),
  paired with `src/coderabbit-rabbit-OFL.txt` and served alongside built
  frontend assets for idle PRs with unpushed CodeRabbit reviews.
- `src/demo.ts` supplies isolated synthetic presentation data.
- `tests/` contains pytest, pytest-bdd, Hypothesis, Bun verification, and the
  distribution and release-workflow contracts.
- `scripts/release_*.py` are the standard-library release pipeline helpers;
  `scripts/release_dist_*.py` inspect built distributions.
- `reference/ishiban-mockup.html` is the original visual reference.
- `reference/studio-mockups/` holds standalone HTML references (`index.html`,
  `issue-to-prompt.html`, `gist-roadmap-viewer.html`, and
  `lody-session-viewer.html`) for the proposed studio capabilities. The pages
  share `ishiban-studio.js` for copying, focus and shell quoting.
  `tests/studio-mockups.browser.test.ts` operates them by keyboard.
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
