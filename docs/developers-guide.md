# Developer guide

This guide explains the contributor workflow for the Ishiban proof of concept.

## Observation runtime

The [repository layout](repository-layout.md) locates the Python runtime,
frontend, and tests. Run the collector and Falcon API as separate processes
sharing one state directory. The collector is the sole source-journal writer,
with a local process lock and serialized SQLAlchemy transactions. Falcon serves
the Bun-built bundle packaged at `ishiban/web/` and reads short SQLite
transactions; on-demand API activity persists in its separate sidecar, as
recorded in [ADR 004](adrs/adr-0004-persist-on-demand-activity.md).

`dashboard_families.select_activity_member` mirrors the browser family tab
order: provisional running evidence, effective recency, creation time, then
session ID. The Python export compares timezone-normalized whole seconds and
the complete fractional string without converting it to an integer. Retained
history timestamps keep their 64-character source bound, while creation times
keep the catalogue's unbounded string contract. The parser rejects invalid
numeric offset hours and minutes before Python can normalize them. It must not
use floating-point epoch conversion or round to microseconds: either would
select a different tab from the browser when fractional history or creation
times are close. An unchecked legacy projection without `latestHistoryAt` has
no history recency evidence; an explicit null or a checked empty history uses
creation time. This distinction matches the browser's optional recency field
and prevents an unverified newer child from displacing known root history.
`dashboard_dump` keeps root context separate from the selected activity tab and
forwards its primary PR identity and runtime provenance. It calls
`public_session` before assembling tasks so the 100-turn preview carries its
full-set count, truncation flag and revision. These helpers serve the read-only
`GET /.json` export and do not initiate enrichment. The resource reads the
Store's injected wall clock and converts it to UTC. The pure builder requires
`generated_at` and has no clock or storage dependency. Export activity calls
the shared `runtime_evidence.effective_activity_state` rule and maps only the
resulting value into its fixed summary vocabulary. Task statuses come from
`domain.py`. Family selection and Lody URL resolution remain a presentation
adapter over public projection dictionaries. Its Python policy mirrors the
browser's `src/session-families.ts`; keep their timestamp, pending-history and
tie-break regressions paired because the two runtimes cannot share executable
code. No second typed wire record is introduced for this proof of concept under
[ADR 0010](adrs/adr-0010-domain-serialization-boundary.md).
The dump's private `_family_annotation` helper mirrors the board's root-first
annotation lookup, then checks sorted family members for a former root's saved
record. Use it only for export assembly; annotation persistence and edit
targets remain with their existing owners.

`ishiban.cli.database_url` returns a SQLAlchemy `URL` object rather than a
rendered string, and `Store`, `ActivityCache` and `create_engine` accept
`str | URL`. The decoded database path must survive the storage boundary: the
SQLAlchemy 2.0 string renderer does not escape the database component while 2.1
does, so a state path containing `?` would otherwise depend on the installed
release. Keep new URL handling on the object form and normalize a string only
through `make_url`.

`ishiban.cli.default_state_directory`, beside `database_url`, is the resolver
for the default directory shared by `collect` and `serve`. It accepts only a
non-empty absolute `XDG_STATE_HOME` and otherwise falls back to
`$HOME/.local/state/ishiban`. Empty, unset and relative XDG values are invalid
under the XDG Base Directory Specification, so they select the fallback rather
than the working directory. The resolver takes the environment mapping and the
fallback home provider as parameters, so it performs no filesystem effects and
never reads process state implicitly; the commands pass `os.environ`. It
neither creates nor resolves the path, and it does not expand `~` or
environment variables. It belongs only to these two CLI commands. Standalone
Alembic commands continue to use the separate `alembic.ini` target described
below, and other modules should call the resolver rather than reading
`XDG_STATE_HOME` themselves.

Both commands declare `state_directory: pathlib.Path | None = None`. The `None`
value is an omission marker, not a path: `select_state_directory` is a pure
query that resolves the XDG default only for `None`, while every explicit
override is returned unchanged, including a relative path. Cyclopts renders the
stated default in help text instead of `None`, and the commands keep the
recorded default in their parameter help. Do not replace the marker with a
`Path(".ishiban")` default or compare an explicit override with that legacy
path. `ishiban/xdg_paths.py` binds this same pure policy to state, config, and
cache specifications through one local selector factory; callers should use the
three named selectors rather than constructing new bindings.

The legacy-state notice is a separate query and an explicit side effect in
`ishiban/workspace_state.py`, which also owns the marker contract.
`require_saved_workspace_for_serve` reports missing or unreadable markers with
the serve command's existing validation text; keep that policy beside marker
decoding when changing server startup. `probe_legacy_state(cwd, resolved)`
takes the working directory as a parameter and returns a typed `LegacyState`;
an unreadable path yields `is_readable=False` rather than being reported as a
confirmed absence. `legacy_state_notice` formats the advisory text, and
`announce_legacy_state` writes at most one notice to the stream the command
supplies. Both command bodies call the announcer explicitly with `sys.stderr`
only when the omission marker selected the default, so selection itself emits
nothing and an explicit override is never compared with the legacy path. The
notice is read-only: it does not open, parse, lock, move, or delete legacy
state, and it never changes which directory the command uses. Migration is a
documented, user-invoked move in the
[users' guide](users-guide.md#migrate-working-directory-state).

After the catalogue read and before journal initialization, `collect` reads any
existing `workspace.json` through the shared marker reader. An undecodable
marker or one that records a different `workspaceId` raises
`cyclopts.ValidationError` and leaves the exact bytes and any existing journal
untouched; the diagnostic names the saved and requested selectors and asks for
a separate `--state-directory`. A matching identity republishes the requested
selector, so `--workspace` remains the only selector input. `serve` uses the
same reader and includes the resolved directory in its missing-marker
diagnostic.

Use `msgspec` at the CLI boundary and Effect Schema at the browser boundary.
Keep workflow stage classification in `ishiban/workflow.py`, and primary-PR
selection and target classification in `ishiban/primary_pr.py`.
`ishiban/github_pr.py` orchestrates bounded reads of each active PR's base
branch, stack facts and repository `defaultBranchRef`.
`ishiban/github_query.py` validates PR owners and builds the GraphQL
selections, including installation group queries that preserve original
`p{index}` aliases. These query helpers are shared only by PR readers and the
GitHub App transport. The transport owns one bounded request attempt and
performs at most one forced-refresh retry after an initial `401`. Every public
transport operation has one 45-second deadline covering owner discovery, token
locks, installation semaphores, and response reads. REST paths must be
single-slash API-relative paths before a bearer token is attached. Decoded
response chunks are requested in bounded pieces and checked before they enter
the response buffer. Installation discovery follows bounded pages, and a
configured installation ID cannot authorize an owner absent from those pages.
Direct PR batches split each installation into groups of at most 40 while
retaining original aliases. The result carries a fixed partial failure category
alongside accessible sibling facts. Concurrent retries for a token rejected by
`401` reuse a replacement minted under the same installation lock.

The frozen GitHub App ExecPlan's D2 describes absent App configuration as a
runtime `auth` partial result. The implemented `collect` CLI deliberately
validates configuration and key permissions before reading Lody and exits with
non-secret remediation when either is missing. This protects the default
collector invocation from silently running without GitHub evidence. Once the
collector has started, installation, authorization, and rate-limit failures
degrade to categorized partial PR facts without discarding accessible siblings.
This startup variance is recorded here rather than altering the frozen plan.
`ishiban/github_app_config.py`, `ishiban/github_app_http.py`,
`ishiban/github_app_auth.py`, `ishiban/github_app_batch.py`,
`ishiban/github_app_diagnostics.py`, and `ishiban/github_app_transport.py` own
the bounded HTTPS `ishiban-observatory` GitHub App client (`httpx2` +
`joserfc`), `ishiban/github_transport.py` adapts board PR batch lookups onto
that client, `ishiban/github_translation.py` maps provider fields into domain
`PullRequestStackFacts`, and `ishiban/pr_identity.py` owns the pull-request URL
identity. The workflow functions `select_primary_pr` and
`classify_primary_pr_target` choose the primary PR by stack tip, lifecycle
rank, newest valid merge time and URL. A persisted primary that is still
associated remains the tie-breaker while stack evidence is incomplete; a proven
non-tip or a stronger lifecycle rank replaces it. The selected base ref is
compared with the repository default branch (falling back to `main` when
unknown). The default is resolved only from the primary PR's own repository; a
sibling association never supplies it. `ishiban/default_branch_cache.py` is a
256-entry LRU with a one-hour monotonic TTL; lookups read it to omit known
selections. `ishiban/collector_defaults.py` seeds and publishes the shared
cache, and `ishiban/storage/repository_default_store.py` owns its SQLite reads
and writes. `ishiban/collector_catalogue.py` builds each persisted entry and
applies retention and restoration policy from `PersistedCatalogueFacts`, which
`ishiban/storage/projections.py` decodes from the camel-case projection.
`ishiban/collector_enrichment.py` owns the PR and stack fact caches, bounded to
the current catalogue. A partial GitHub lookup retains cached workflow and
branch facts for PRs without a fresh record but clears their unverified
CodeRabbit review flag. Successful sibling records replace their cache entries.
`ishiban/collector_wiring.py` owns `CollectorOptions`, including the injectable
GitHub transport and separate refresh and native sweep pacing sleeps, and the
state-directory lock. Construct `Collector(store, workspace, options=...)` to
pass these collaborators. `ishiban/storage/collector_boundary.py` translates
database operational failures through `storage_call` into the neutral
`StorageUnavailableError`. `ishiban/collector_retry.py` owns the collector's
bounded retry and pacing for storage writes (generation and lifecycle,
ingestion, and catalogue and health writes), its stopped-health guard, and its
bounded retry warnings. It also owns the 90-second native live-status sweep
cadence (`run_live_sweeps`, `LIVE_STATUS_SWEEP_INTERVAL_SECONDS`) and periodic
catalogue refresh pacing and retry through `RefreshLoop`, which binds the
store, generation, refresh callback and sleep function for one collector
refresh task. `ishiban/observer_backoff.py` owns the reconnect delay between
observer generations: `ObserverBackoff` takes an injected monotonic clock and
random source, and the collector owns the sleep. It is scoped to that one
decision; storage retries keep their own 30-second cap in `collector_retry.py`.
`ishiban/collector.py` supervises these operations and owns reconciliation;
`ishiban/live_background_probe.py` supplies the sweeper behaviour that
`run_live_sweeps` paces; and `ishiban/storage/collector_boundary.py` owns the
`storage_call` wrapper that every retry goes through. These helpers are scoped
to the single collector worker. The live background sweeper receives the
collector's storage-translated catalogue writer, so it handles the same neutral
storage failure as the refresh loop. A small shared
`repository_default_branches` table carries fresh defaults as named
`SharedDefaultBranchFact` values with their wall-clock observation and last-use
times across the collector and inspector: the collector writes its discoveries
back, while the inspector only seeds its process-local memo from the table. An
inspector-first discovery stays process-local until the collector's next
refresh publishes it; bidirectional propagation would require an inspector
write that [ADR 009](adrs/adr-0009-enrichment-command-query-boundary.md)
forbids. Seeding preserves the remaining TTL and adopts a newer shared
observation; an older observation never replaces a newer local value. The
upsert keeps the newest observation, and capacity pruning orders by last use so
frequent access protects an older observation. Defaults discovered in one batch
are reused by later batches in the same call. The collector enriches every
associated PR, including a first-seen terminal PR and a cached terminal PR
whose repository default has expired, and persists `primaryPrBaseRef`,
`primaryPrDefaultBranch`, and `hasNonDefaultPrTarget` on the session projection
without adding lazy browser lookups. GitHub lookup failures emit bounded
`GitHub PR lookup unavailable category=deadline|protocol|cli|auth|not_installed|rate_limited|http`
warnings, a partial lookup emits one
`GitHub PR lookup incomplete category=partial` warning, and an unknown default
emits one `PR target default branch unavailable category=fallback` warning per
refresh. There is no metrics or tracing backend.
`DefaultBranchCache.outcome_counts()` returns only four process-local
saturating counts with `default_branch_cache.hit|miss|expired|evicted` keys.
Reconciliation logs one cumulative, identity-free summary at INFO. The
`collect` command configures the collector and stale reconciliation summaries
at INFO and every other collector diagnostic at WARNING, then attaches one
bounded stderr handler at its own boundary, so the summary appears by default
and the handler is flushed and closed on every exit path. See
[Operator diagnostics and the Femtologging boundary](#operator-diagnostics-and-the-femtologging-boundary)
for the ownership and level policy.

`ishiban.github_app_transport` emits one `operation=github_transport` timing
record per batch with `command_class=graphql`, `deadline_class=45s`, a fixed
outcome and capped `elapsed_ms`. Complete batches log at DEBUG, cancellation at
INFO, and partial or failed batches at WARNING; no arguments, URLs, payloads or
identities enter the record. Bounded warnings and persisted collector source
health still report degraded reads. The browser applies immutable post-event
projections by cursor; it does not repeat the Python classifier. The client
scopes fetch and EventSource lifetime with Effect, closes subscriptions on mode
changes, and coalesces React notifications through animation frames. Primary-PR
selection and target evidence are recorded in
[ADR 012](adrs/adr-0012-primary-pr-target-evidence.md); stage evidence and its
limitations remain in [ADR 002](adrs/adr-0002-workflow-evidence.md).

`ishiban/runtime_evidence.py` owns pure observation and turn-transition plans
over typed source records, including the watermark-scoped `RecencyUpdate` sent
to the storage writer. Its frozen results use Python field names and have no
storage, clock or process effects. `storage/projections.py` copies and updates
public JSON, retains legacy-value handling, and encodes the shared optional
turn shape. Catalogue writes call `resolve_catalogue_entry` in the command
layer to apply retention and fact restoration before `apply_catalogue` projects
the already-resolved entry. Journal ingestion and on-demand activity resolution
use that same adapter. Cached sidecar restoration instead overlays validated
facts through `ActivityCache.merge` and `storage/activity_projection.py`. Keep
the transition responsibilities together rather than adding another merge
implementation. [ADR 008](adrs/adr-0008-runtime-evidence-policy.md) records
this session-specific reuse boundary and its compatibility requirements.
[ADR 0010](adrs/adr-0010-domain-serialization-boundary.md) records the wider
record, protocol and adapter boundary.

`plan_observation` returns either `MetadataObservation` or
`PersistedObservation`; the former updates metadata provenance while the latter
supplies replacement runtime facts. `plan_turn` returns a `TurnPlan` with the
latest turn, identity to retire and optional active replacement.
`advances_execution_watermark` decides whether an event advances the
`lastActivityEventId` cursor under the
[ADR 004](adrs/adr-0004-persist-on-demand-activity.md) rules.
`effective_activity_state` elevates an `idle` session with collector-recorded
`hasBackgroundTask` evidence—combining `ishiban/background_tasks.py`
(`lody automation list` with graceful degradation when the local daemon is
stopped alongside `lody schedule list`) and `ishiban/live_background_probe.py`
(bounded periodic `lody session status` sweeps over recent non-terminal idle
sessions to detect remote-machine out-of-turn native background work)—to
`awaiting_background` at public projection time without overwriting durable
observer state or altering sidecar eligibility. `is_stale_active_projection`
identifies non-removed active projections (`running`, `pending`, or `waiting`)
retained from an earlier collector generation;
`ishiban/stale_active_reconciler.py` pairs that guard with catalogue rows
reporting `status.type == "idle"` to run bounded `LazyActivity` single-session
observes and commit synced persisted snapshots through
`ishiban.storage.enrichment_writer.reconcile_stale_observation` only when the
session's execution watermark has not moved on.
`ishiban/storage/enrichment_writer.py` provides that guarded operation and the
two quiet enrichment operations. Its `enrichment_commit.py` helper finalizes
quiet projection, turn, event and cursor writes in one transaction; only these
collector-owned writers reuse it. Collector activity and family-recency sweeps
use the pure candidate builders in `ishiban/enrichment_candidates.py`. They
share the collector's four-child semaphore with native and stale-active reads.
`make_lody_semaphore` in `ishiban/activity_enrichment.py` constructs this
shared budget. `LazyActivityOptions` carries it into owned observers; native
batches use the same semaphore, and idle-status checks acquire it for each CLI
read. Both status readers use `session_status.py` for the bounded, option-safe
CLI read and `session_status_decode.py` for identity-bound facts. Native sweeps
retain typed outcomes and aggregate fixed failure categories. The candidate
module's `recency_matches_activity_watermark` check is used by candidate
selection alongside the persisted `recencyCheckedMessageAt` timestamp; a
collector restart therefore cannot mark newer catalogue messages as already
checked. Its private session ID check admits string identities consistently
across candidate selection. `ishiban/enrichment_sidecar.py` owns the legacy
sidecar overlay used only to prioritize unknown candidates; other collector
work does not reuse it. The storage enrichment writer shares envelope
validation for persisted observations and a private projection guard for
unknown-activity and recency commits. The guard rejects removed rows and
execution watermarks that advanced while a read was in flight. Incomplete
unavailable reads cannot stop other sweep members, and a targeted read without
a latest turn cannot erase a stored failed outcome. A quiet execution change
advances `lastActivityEventId` and makes confirmed recency provisional when it
resolves activity. A persisted `unknown` snapshot that changes turn evidence
keeps the ADR 004 public watermark but advances the private
`_enrichmentEvidenceEventId` fence and clears `recencyChecked`.
`projection_evidence` validates this fence and falls back to the public
watermark for older projections. Both collector candidate types carry the
captured fence into their guarded commits. A fresh targeted read uses a new
stream identity after the fence advances. `build_targeted_envelope` in
`ishiban/enrichment_envelopes.py` builds that deterministic identity for both
stale reconciliation and quiet backfills. A metadata-only backfill leaves the
fence and checked recency intact. The private field is removed by
`public_session`. The show reader keys its cache by the public execution cursor
and catalogue message timestamp. Catalogue projection updates publish
`lastMessageAt` and clear `recencyChecked` when the message time changes,
including a transition to null. A recency write checks that timestamp again
inside its write transaction. The candidate records whether the stored time was
null before the show read, allowing a first check based on a newer catalogue
timestamp without admitting a late result after a null transition. Legacy
projections without `lastMessageAt` still admit a same-execution recency write.
`is_present_projection` is the storage-owned absent-or-removed check for
guarded session projections; `projection_activity_watermark` validates their
stored execution cursor. `StoreEnrichment.transaction` checks initialization
and uses the store's shared write lock for all three guarded operations. The
journal writer still enforces the collector generation fence. This private
context serves collector-owned targeted observations only. Active observations
use tuples in plans. The adapter keeps raw legacy values outside those typed
decisions instead of decoding an entire saved projection.

During disconnection, `EnrichmentCandidatePager` reserves one pair of
unknown-activity reads for unarchived sessions reported as running or
requesting permission. It also rotates through two ordinary candidates and two
family-recency candidates. Each pair fits the two enrichment workers. This
bounds delays for newcomers behind historical lookups and retains progress on
both queues. The private `_polling_activity` selector deduplicates overlapping
reads. A recency reselection after a successful activity write keeps the same
offset and limit. The catalogue hint only changes scheduling. The usual
persisted evidence and watermark checks still govern writes.

Injected `CollectorEnricher.enrich_once` readers use the same captured evidence
as owned readers. `read_activity` accepts the session ID, public activity
watermark and private enrichment fence. `read_show` accepts the session ID,
public watermark and a `ShowReadEvidence` value containing message time,
private fence and message revision. The adapter forwards these values unchanged
so tests and alternate readers cannot bypass the production cache boundary.

The domain mapping `CATALOGUE_ACTIVITY_TARGETS` lets both polling selectors
recognize `running` and `requestPermission`. The stale-active reconciler
requires a synced persisted read matching `running` or `waiting`, respectively,
before replacing contradictory activity. A matching state needs no repeat
probe. Permission requests do not establish a workflow dependency.

Candidate selection rotates through more than 64 stale sessions across sweeps,
including when earlier reads stay unavailable. A newer catalogue revision
revokes a targeted read's eligibility before commit. The guarded write
preserves the latest committed title, machine and archive facts.

The disconnected refresh loop waits 30 seconds after a completed pass. A
connected observer retains the five-minute pause. The stale-active worker
consumes its catalogue notification at sweep start. A publication during the
sweep wakes the next pass immediately, even when the notification arrives
before the worker begins its 60-second wait. Queued probes skip a superseded
revision, and the guarded write checks the revision again after I/O.

The reconciler keys its bounded `LazyActivity` cache by catalogue revision as
well as session and execution watermark; a rejected read cannot be reused when
a later catalogue restores eligibility. Ordinary API lazy reads keep their
existing cache keys and TTLs. The worker passes its generation-owned reader into
`_reconcile_once`, which binds the cache key to the same catalogue revision
used for candidate selection after the storage snapshot. Public
`reconcile_once` creates and closes a fresh reader for a standalone sweep. On
disconnect, the collector reaps an in-flight targeted child before beginning
another generation. `ishiban/storage/enrichment_writer.py` provides the store
operation. It retains the store's write lock and transaction around the
projection check and journal write, preserves the latest committed title,
machine and archive facts, and keeps the collector generation fence. A synced
targeted read without `latestTurn` is insufficient to replace a stored failed
latest turn. The pure `reconcile_targeted_evidence` rule in
`ishiban/runtime_evidence.py` returns `None` in that case and retains each
non-`None` prior machine, title and archive value. The transaction declines
that write and leaves the journal cursor and failed outcome intact. This guard
applies only to stale-active reconciliation. Ordinary persisted observer events
keep their existing merge policy. Active observations use tuples in plans. The
adapter keeps raw legacy values outside those typed decisions instead of
decoding an entire saved projection.

`LazyActivityOptions` groups the reader's subprocess time limit and
persisted-unknown policy. It is scoped to that reader's construction; the
stale-active factory selects the policy before cache or process work begins.

Each reconciler worker clears its catalogue readiness after closing its
generation-scoped reader. The next worker waits for a catalogue published after
the previous worker exits. A catalogue published before the new worker starts
remains ready.

Use
`LazyActivity.with_unknown_persisted(workspace_id, selector, executable="lody")`
only for stale-active clearing. It accepts a persisted `unknown` observation,
whereas ordinary `LazyActivity` reads reject it. Pass `catalogue_revision` to
`LazyActivity.read_outcome(session_id, revision, *, catalogue_revision=None)`
only for reconciliation: that opt-in uses a three-part cache key and returns
typed `ObservedRead`, `IneligibleRead`, or `UnavailableRead` evidence. The
public `read` adapter retains its optional-result contract for API callers.
Ordinary API reads retain their two-part key. Use the public `finite_timestamp`
and `epoch_ms` helpers from `ishiban/background_policy.py` and
`ishiban/live_background_probe.py` respectively for safe catalogue recency and
event time.

The collector constructs `StaleActiveReconciler` with `StaleActiveOptions`
containing the sweeper's `publication_scope`. Catalogue publication updates the
native and stale-active revisions under that one private lock before either
worker can commit another result. The collector starts `run_forever` after the
observer is ready. `TargetedReader` is the protocol for a generation-owned
typed reader, and `ReaderFactory` is its zero-argument factory alias. The
reconciler depends on the protocol; tests inject a factory. Inject `sleep` for
deterministic retry tests. Each direct sweep creates and closes one reader;
`run_forever` shares one reader only within its generation. A `SessionReader`
returns typed evidence; unavailable and ineligible results have separate
aggregate counts and neither commits a projection. The reconciler passes store
calls through `storage_call`, so its scheduler catches only the neutral
`StorageUnavailableError`. The two bounded workers share the semaphore with
collector enrichment. They confirm catalogue-idle contradictions through
`lody session status` before normalizing orphaned turns. `StoreEnrichment` uses
the existing write lock and the journal writer guards the generation.

The same bounded sweep checks unarchived running catalogue rows against saved
inactive activity. A running candidate requires a synced running observation.
The transaction rechecks the execution watermark and collector state. Only
disconnected polling may revisit current-generation activity. Targeted journal
writes carry `ValidatedEnvelope.is_targeted` so they advance the cursor without
advancing the workspace observer receipt time.

Use `select_stale_active_candidates` for one bounded page of typed
`CandidateProjection` and `ActivityCatalogueRow` values. The storage adapter
`candidate_projections` decodes saved JSON into those typed inputs.
`StaleActiveCandidate` records the expected execution watermark.
`CandidatePlanner` rotates later eligible rows into subsequent pages, then
stably puts unarchived work first within each page. `ProjectionEvidence` and
`is_stale_active_projection` decide stale runtime policy; the storage adapter
`projection_evidence` validates saved JSON keys, including the legacy watermark
through `projection_activity_watermark`. `ReconcileStamp` captures the
generation, expected watermark and time; `build_reconcile_envelope` gives its
targeted observation a deterministic stream identity. `stale_active_read.py`
classifies each typed read into an eligible observation or fixed rejection
reason; `stale_active_diagnostics.py` counts rejections and logs without
session identities. The reconciler retains the commit and publication fence.
`StaleActiveScheduler` owns periodic pacing and retry while the reconciler owns
the catalogue revision and commit fence.

Search `operation=stale_active_reconcile` for one aggregate diagnostic per
nonempty sweep. The fixed `unavailable`, `ineligible`, `not_synced`,
`catalogue_changed`, `rejected`, and `committed` counters distinguish rejected
reads from accepted commits. `rejected` covers missing, removed, and otherwise
ineligible projections as well as moved watermarks. These bounded counts and
elapsed milliseconds contain no session, workspace, generation, transcript, or
exception identity. Storage outages retain one fixed warning and retry after
the scheduled interval.

`ishiban/background_schedule_policy.py` owns pure, immutable `ScheduleScan`
state, page continuation checks, retained match bounds and `ScheduleAdvance`
decisions. Every `ScheduleScan` transition (`resume`, `discarded`,
`checkpointed`, `completed`) returns a proposed replacement instead of mutating
its input, so a bounded read stays a query. `ishiban/background_schedule.py` is
the bounded schedule-list adapter. Its `advance_schedule_scan` read never
mutates the `ScheduleScan` it is given; it returns the proposed replacement in
`ScheduleAdvance.scan`, with IDs, availability and a fixed failure kind.
`read_background_tasks` forwards that proposal as
`BackgroundTaskLookup.schedule_scan`, and `BackgroundTaskTracker.update` — the
owning command — commits it. Its inputs travel in one typed
`ScheduleScanRequest(scan, known_session_ids, deadline)` rather than loose
keyword arguments. The adapter accepts an injected deadline for deterministic
tests and logs fixed reset reasons returned by policy. Each refresh reads at
most 32 pages within 20 seconds; a scan rejects offsets above the signed 64-bit
range. Collector scans retain only IDs in one current catalogue, including when
that set exceeds 8,192 matches or 4 MiB of ID bytes; a changed ID set restarts
the scan rather than accumulating matches across catalogue versions. Standalone
probes keep the 8,192-ID and 4 MiB match caps. No partial set replaces the last
complete schedule result. An expired deadline checkpoints validated pages for
the next refresh, including when it expires before the next page arrives.
Invalid continuations, failed reads, and exceeded standalone match bounds
discard the checkpoint while retaining the last complete result. Since Lody
slices a fresh sorted list on each offset request without a snapshot token, a
multi-page match set is published only after two consecutive complete scans
agree. The verification uses the same page and time caps per refresh and can
checkpoint across refreshes; one-page scans publish immediately. A changed
catalogue ID set also discards the pending verification. On collector restart,
`storage/background_sources.py` validates saved rows before
`BackgroundTaskTracker.hydrate_from_sources` restores automation, schedule and
native memberships independently. The tracker retains each source until its
next successful read. Native sweeps rotate through eligible sessions, with at
most 64 status requests per sweep. The sweeper owns a private lock and its
`publish_catalogue` method serializes catalogue and native publication. A
status read from an older catalogue revision is discarded before publication.
When a catalogue publication fails partway, `publish_catalogue` invalidates the
cached revision and entries before the error propagates. That fences native
decisions captured before the failure and prevents native writes against a
cache that no longer matches committed rows; only a later complete publication
refreshes the cache. The storage writer applies a native provenance change
against the current nonremoved projection inside its write transaction,
preserving newer observer title, machine and archive facts. Only confirmed
persisted-idle status can establish native background work. Pure candidate
selection, rotation and the domain-shaped `LiveStatusCandidate` live in
`background_policy.py`; the Lody adapter translates wire sessions into those
candidates. `native_status_reader.py` owns the single bounded typed status read,
`read_native_status_outcome`, and never logs per-session failure detail;
`native_sweep_batch.py` owns bounded probe tasks and the aggregate warnings. A
sweep submits at most four native workers to the shared semaphore. This keeps a
page of 64 probes from consuming another reader's deadline in the queue. With
`collect --poll-only`, `collector_retry.run_polling` records disconnected
health before starting the same catalogue and targeted readers used during
backoff. It owns them until shutdown and opens no workspace stream. The command
retains workspace locking and the generation fence.

`live_background_probe.py` retains the current catalogue and applies guarded
membership changes. `collector_retry.py` owns storage retry and injected
90-second pacing. `CollectorOptions.live_sweep_sleep` is independent of
`sleep`, which owns refresh and storage retry pacing, so native sweeps cannot
consume a retry clock or wait queue. Tests can inject a tracker, background
reader, sweeper factory and native sweep sleep independently.
`LiveBackgroundSweeper.publish_native_status` checks a captured revision while
holding the private publication lock. The collector enforces that revision
fence before the storage writer applies native provenance.
`collector_publication.py` commits resolved catalogue entries before the
sweeper sees their revision. These helpers serve collector observation only;
other readers should use the public projection.

`CatalogueEntry` rejects a background flag that disagrees with its source list.
`BackgroundTaskTracker.sources_for` returns unique labels in the canonical
`automation`, `schedule`, `native_background` order. The public serializer
alone elevates idle activity. Board filters read that effective public state.
When the browser retains lazy idle evidence across unknown metadata,
`carryActivity` recomputes the effective state from the new source flag without
changing durable observer evidence. The `retainedActivityState` rule in
`src/client.ts` mirrors `effective_activity_state` for presentation only. The
server projection remains authoritative and the browser does not persist that
mirror.

Background probe warnings use fixed `deadline`, `protocol`, `cli` and
`unavailable` categories without exception text or identities. Schedule resets
use `catalogue_changed` or `scan_changed`; standalone bounds use `capacity`.
Tracker availability transitions warn once per unavailable interval. Native
failures are summarized once per sweep with an unavailable count bounded by 64.
Cancellation propagates without a warning. The local diagnostic scope is
registered in
[ADR 0011](adrs/adr-0011-bounded-observability-for-lookups-and-recency.md).

Observer and catalogue subprocesses use fixed argument vectors without a shell.
Their protocol lifecycle requires asyncio pipe streaming; the collector owns
bounded stdout, a draining stderr task, cancellation, termination, and reap.
Raw stderr is never persisted. GitHub lookups admit only validated GitHub PR
URLs and issue bounded read-only GraphQL queries. No generic command-execution
helper or public adapter is introduced by these private runtime modules.

SQLite WAL, foreign keys, busy timeout, and explicit transaction isolation are
configured by `ishiban/storage/`. Collector startup applies Alembic migrations
to the journal. API startup uses `Store.initialize(migrate=False)` to verify
the existing Alembic head without upgrading the journal. API startup fails if
the schema is missing or outdated; start the collector to apply migrations
before starting the API. Wheels include the canonical `migrations/` tree at
`ishiban/migrations/`; embedded initialization uses those installed scripts
with an in-memory Alembic configuration. Source checkouts retain the top-level
script tree and `alembic.ini` fallback. Embedded migrations preserve the
application's logging handlers; standalone Alembic commands retain their own
console setup. Do not delete a journal to resolve a transient source error.
Source stream/sequence identity deduplicates replay; the independent local
journal ID is the public SSE cursor. The workspace-filtered `read_cursor` query
is shared by snapshot reads and `Store.current_cursor`; use the latter when a
caller only needs the replay boundary, such as SSE reset validation. Metadata
and durable evidence generations remain separate during reconciliation.

Observer protocol validation admits only nonnegative epoch milliseconds within
the JavaScript date range, including the upper bound `8_640_000_000_000_000`.
Reject invalid values before advancing the stream position. The inspector also
guards date conversion for previously retained values; a safe numeric value can
still be outside the supported date range. This display fallback leaves stored
evidence unchanged.

The storage serialization module owns decoded JSON string-field access and UTC
journal timestamps. These helpers are private to persistence; reuse them for
storage readers and writers, rather than introducing a general application
utility layer. Session lookup uses the same transaction-bound projection loader
in detail reads and writes. Snapshot and incremental-turn projections share one
private turn-field encoder, including optional-key omission. Frontend table,
list, and exception marks share `SessionSelectionProps` so keyboard trigger
identity and thread openability travel through the same callback contract.
`src/ui/session-mark.tsx` owns that contract, `conditionOf`, `markFacts` and
`UpdatePulse`; `src/ui/pr-target.ts` owns `primaryPrTargetOf` and the shared
target formatter. `scripts/build-web.mjs` materializes the domain's
`DEFAULT_BRANCH_FALLBACK` assignment from `ishiban/primary_pr.py` as
`src/ui/primary-pr-branch.generated.json` before bundling, so the browser's
assumed-default label follows the classification rule. The generated file is
committed for standalone Bun tests, which check it against the Python source.
`src/ui/session-list.tsx` owns the roomy list view that `board-table.tsx` no
longer exports. `src/ui/board-marks.css` renders the top-right corner cut-out
for `data-non-default-pr-target="true"` only on Compact and larger densities
(`.ishiban-board:not([data-density="overview"])`) and on list controls. The
same stylesheet applies the desktop `data-bank-count` grid tracks to every
density, including Comfortable. Its 64rem minimum bank width stays in the
horizontal scrollport when two or three banks exceed the viewport.

`src/ui/panorama-banks.ts` owns panorama bank partitioning.
`repositoryTileRows(repository)` returns the greatest workflow-stage tile-row
count. Each stage wraps five marks per row, and every repository needs at least
one row.
`rebalancePanoramaBanks(repositories, targetTileRows =
PANORAMA_TARGET_TILE_ROWS)`
returns `[[]]` for empty input. It makes up to `PANORAMA_COLUMN_LIMIT`
contiguous non-empty banks and keeps alphabetical repository order. It uses the
fewest columns that keep every column within the target. If that target cannot
be met, it minimizes peak height and then the sum of squared heights.
`src/ui/board-model.ts` calls this module for panorama mode. Matrix mode keeps
one continuous bank. The import cycle is intentional: the bank module uses the
board model's stage helpers, and `createBanks` calls the bank partitioner after
module initialization. `tests/panorama-banks.test.ts` owns the brute-force
minimum-peak oracle. `src/ui/thread-navigation.ts` maps a middle-button gesture
to one open request without selecting the mark.

`src/ui/reveal-selected-mark.ts` measures the current scrollport and selected
mark. A right-edge reveal keeps its left spacing when room permits; on a narrow
pane it may spend that spacing to show the whole mark, stopping before the
repository label's pinned edge. The pure geometry tests cover moving and pinned
labels separately.

`src/ui/repository-links.tsx` owns the read-only GitHub URL validation used by
table rows, workflow exceptions and the inspector. Its local owner check admits
managed-user shortcodes and legacy owners with several underscore-separated
segments within GitHub's 39-character name limit, but rejects consecutive
hyphens. Repository segments ending in `.git` are withheld because the
resulting Issues and Pull Requests paths are not valid GitHub pages. Keep this
policy at the link boundary; source repository identity remains unchanged.

`src/ui/task-annotations.ts` passes a typed field-specific write to the local
annotation `PUT` request, so concurrent status and note edits cannot replace
one another. `annotationForFamily` is the root-first lookup for the single
board mark, list item, and newly opened annotation control. The Session Viewer
reuses `annotationForFamily` and `additionalAnnotationsForFamily` and labels
every annotation by its original session. The inspector pins its primary editor
to the task ID chosen when opened. It mounts only annotated secondary member
editors, retains them after a saved row is deleted, and uses original task IDs
for independent writes. The note dialog pins its target ID when opened and
keeps its draft if the selected annotation changes. Only the annotation editor
group uses the workspace and stable inspector-selection key to reset draft
ownership when selection changes; the docked inspector element and its title
lookup stay mounted across selections. The primary editor retains existing
field IDs; additional editors use distinct labels and field IDs. A status-only
save keeps a dirty local note draft while updating its saved-note baseline.
Demo saves merge only the edited field with the locally saved annotation,
matching the live API field update contract. These helpers are scoped to family
annotation display, not journal reconciliation or annotation migration.

Use Radix UI primitives for interactive widgets. The observatory and roadmap
share `TaskMenuTrigger` for Shift+F10, the Menu key and right-click. The
roadmap actions button uses the same trigger. The roadmap owns the
`@radix-ui/react-toast` provider so clipboard feedback survives menu dismissal
and clears when the document changes. Each copy result gets a separate
`Toast.Root` in the shared viewport. Closing or timing out removes only that
result, even when the same task is copied twice.

The API worker serializes annotation commits and SSE baseline registration
under one broadcaster lock. It reads the baseline before registering its
subscriber, so a failed sidecar read cannot leave a queue behind. The sidecar
reads annotation rows and the durable revision within one SQLite transaction
for both GET routes and the SSE baseline. Every save or clear advances that
revision without advancing the observation journal cursor. The storage
adapter's private note normalizer checks source text before trimming and is
reused only by annotation writes. `Store` passes its injected `wall_clock` to
`TaskAnnotationsStore`, so annotation `updatedAt` uses the same controllable
UTC time source as other store writes. The sidecar logs a revision-column
migration at info level. The annotation API logs a capacity rejection at info
level with workspace and limit, and one warning per overflowing broadcast with
subscriber and overflow counts and the fixed queue bound. Neither signal
contains a task ID or note. `AnnotationRevisions` is specific to the browser
annotation transport: it tracks ordered SSE progress and only local responses
still awaiting that stream. Authoritative stream or baseline progress prunes
those pending entries, including clears, so tombstones do not accumulate across
a long-running tab. Live save responses require a revision even when the
annotation is cleared. `tests/task-annotation-fields.ts` is test-only: its unit
and Chromium fixtures share partial-field merging.
`tests/task-annotation-fetch-fixture.ts` owns the board annotation tests' typed
annotation PUT decoder, sidecar stand-in, revision sequence and HTTP responses.
Each unit test resets it before use; Chromium keeps its own server fixture and
revision sequence. `tests/client-annotation-event-checks.ts` contains only the
annotation stream assertions used by `tests/client-source-events.test.ts`; it
does not provide a general SSE fixture. The `requireSnapshot` assertion in
`tests/board-fixtures.ts` is shared by board-store and live-stream tests after
their fixture has loaded.

`board.css` insets selection and keyboard-focus outlines on every mark,
including marks without a status. `task-annotations.css` owns only the dashed
status halo and inset glow, so a plain selected or focused neighbour leaves
that halo visible at Compact and Roomy density without changing pulse layers.

Run `bun run build` after frontend changes; the resulting bundle is what Falcon
serves and what browser validation must inspect. The real-browser suite is
opt-in (`ISHIBAN_BROWSER_TESTS=1 bun test tests/board-layout.browser.test.ts`)
and is not part of the default `make test` lane, so run it for visual changes
such as the non-default PR target cut-out. `make test` includes Python
unit/integration tests, pytest-bdd provenance scenarios, Hypothesis journal
properties, Bun renderer tests, and generated browser projection replay. Use
agent-browser for keyboard/inspector/filter/reconnect checks and accessibility
audits; use css-view to verify computed semantic tokens and five-column mark
grids rather than assuming CSS source declarations took effect.

The opt-in Chromium suites require `agent-browser`, the Python environment and
a built bundle:

```sh
make build build-web
ISHIBAN_BROWSER_TESTS=1 bun test \
  tests/board-tooltip.browser.test.ts \
  tests/board-layout.browser.test.ts \
  tests/board-interface-state.browser.test.ts \
  tests/board-middle-click.browser.test.ts \
  tests/board-reveal.browser.test.ts \
  tests/task-annotations.browser.test.ts
```

Scope that environment flag to these files. The geometry suite serves built
assets with synthetic snapshots and real SSE. It also drives the application's
live-to-demo-to-live controls, checking distinct data, connection state, stream
closure and lazy-observer cleanup before live work resumes. Its fixture helpers
belong only to these application and layout scenarios. The preference suite
starts the real Falcon server with a private migrated database, ephemeral
loopback port and unique browser session. It saves visible controls, reloads
through the actual snapshot endpoint and checks restored controls, plus absent
and tampered-cookie defaults. It starts no collector or Lody read. Its server
watchdog derives from the same setup, sequential test and cleanup budgets: 10
minutes 20 seconds in total, with bounded shutdown. Setup failure also releases
its private state. Both suites close their own browser/server resources and
skip by default. Geometry checks cover horizontal overflow with and without the
inspector, compact evidence visibility, and task-bounded list pulses with
reduced-motion support.

The middle-click suite serves one grouped family through
`tests/family-board-server.ts`, waits for an available child-recency lookup,
and confirms the inspector and the new browsing context share the child-tab
destination. It performs a genuine middle-button gesture with `agent-browser`'s
`mouse move`, `mouse down middle` and `mouse up middle` commands, then checks
one opener request, no selection, no duplicate tab and an inert empty
placeholder. It requires the `mouse`, `tab <id>`, `tab close <id>` and
`tab list --json` commands available in agent-browser 0.34.x, and fails when
`agent-browser --version` reports an older release. The probe cases record
`window.open` calls so the exact external Lody URL and features are verified
without leaving the loopback origin. A final case enables the probe's
pass-through mode, so the same recorded call invokes the native opener;
middle-clicks the child mark; waits for a second real tab at the exact
child-tab URL; confirms that tab settled without a duplicate; checks the
inspector stayed closed; then restores the native opener and closes that tab.

The suite cannot use `--allowed-domains 127.0.0.1`: agent-browser 0.34 fails to
attach its network controls to a popup created under that restriction, which
also discards the application tab. `network route` is not a substitute either,
because agent-browser 0.34 registers routes on the active page session only, so
a popup's first request bypasses them; a loopback probe confirmed the request
still reached its destination. `tests/egress-proxy.ts` therefore starts a
recording proxy that refuses every request, and the session launches with
`--proxy <loopback url> --proxy-bypass 127.0.0.1,localhost`. Chromium sends an
HTTP `CONNECT` request for each HTTPS destination, so the proxy contains the
application tab and any popup. The real-tab case waits for the recorded
`lody.ai:443` tunnel, which proves the popup reached the proxy rather than the
network, while the canonical destination stays unchanged. Ordinary `click`
still exercises real left-button selection and the inspector's link identity.

`tests/native-browser-environment.ts` owns the shared opt-in switch and
restores Bun's native globals once after the Happy DOM preload. Each native
suite uses it: independently unregistering Happy DOM failed when they ran
together in one Bun process. Keep this setup confined to the native browser
suites so normal renderer tests retain Happy DOM.

`tests/browser-command.ts` owns the native suites' CLI children, the preference
suite's one-shot database bootstrap and its real-child regressions. It caps
each output pipe at 64 KiB, gives commands a 20-second lifetime in these
wrappers, and bounds reaping separately to two seconds. Hook and test budgets
allow teardown before the runner expires. Keep this helper out of browser
application code and use the production process adapter for Python-owned
commands.

`tests/browser-session.ts` is the shared agent-browser boundary for the native
suites. It owns the uniquely named CLI session, the 20-second per-command
lifetime, the `tabs`/`countTabs` view of real browsing contexts, and
`browserJson`, which decodes each evaluation result against the caller's Effect
schema instead of returning unchecked JSON. Its `openBrowserAtBoardViewport`
opens the fixture and then sets the shared board viewport.
`tests/board-layout-probes.ts` provides typed scrollport and selected-mark
geometry probes for the reveal tests. `tests/board-layout-visual-cues.ts`
groups Chromium cut-out, review glyph and activity-key assertions for the
layout suite only. `tests/fixture-boundaries.ts` owns the loopback fixtures'
retained SSE streams and built-asset responses. `tests/middle-click-probe.ts`
owns the recording `window.open` and middle-button probe used by the
middle-click suite; the suite restores the native opener and removes the probe
listener after every case. Keep these helpers confined to browser verification
rather than importing them into application code.

## Local workflow

The public entrypoint for formatting, linting, typechecking, tests, and
spelling is `make all`. Narrower Make targets may be invoked when investigating
a specific failure, and changes should be reconciled with the aggregate gate
before being considered complete.

`make lint` checks tracked and untracked Python sources discovered by Git,
including sources under hidden action directories. It runs Ruff 0.16.8,
Interrogate for 100% docstring coverage, Pylint, the DF12 Python lint plugin,
Ambrleaks on `tests/`, the strict Skylos gate and Vulture on test helpers, the
shared Nose duplication gate, and workflow/action validation. The application
requires Python 3.14 or later. Pylint's base sweep runs on managed CPython
3.14, the selected project baseline. The DF12 Python Lints v0.4.0, Ambrleaks,
Skylos, Vulture, and duplication tools run as isolated tools on Python 3.14.

With default Git source discovery, `fmt`, `check-fmt`, `lint-python`, and
`typecheck` stop with a diagnostic before running tools if Git or repository
metadata is unavailable. GNU Make 4.2 or newer captures one Git result and
checks its `.SHELLSTATUS` immediately; the tools share that captured source
list. `help` and `build` do not depend on source discovery; initialize the
generated project with `git init` before its first quality-gate run.

Rust-enabled projects declare only the PyO3 module initializer as a runtime
entrypoint. The native import tests exercise that boundary, and unused sibling
functions remain blocking.

`make typecheck` runs `ty`, pinned at `0.0.56`: unpinned installations broke
repositories when ty 0.0.56 landed. Bump the pin deliberately — update the
version and fix any new diagnostics in the same pull request.

Ruff treats `msgspec.Struct` annotations as runtime dependencies. Keep nested
review and pull-request types importable when the decoder resolves their
fields. This avoids per-import exceptions in the GitHub adapters.

Ruff and `ty` run from isolated tools on Python 3.14; their versions are pinned
to Ruff 0.16.8 and `ty` 0.0.56. `make check-fmt` and `make fmt` also check or
apply Markdown table formatting with mdtablefix 0.6.1.

`make lint-actions` validates YAML under `.github/` with yamllint 1.38.0,
workflow syntax with actionlint, composite actions with action-validator, and
shell scripts with shellcheck. `make markdownlint` runs markdownlint-cli2 and
the spelling gate. Spelling uses `typos-config-builder` with scope `all`.

Run `make audit` as the dependency vulnerability gate. It runs `pip-audit` for
Python dependencies and `bun audit` for the JavaScript lockfile. Rust-enabled
projects also run `cargo audit` from the `rust_extension` crate directory.

## TypeScript tooling

Install Bun 1.4.x before running the JavaScript gates. CI and `package.json`
pin Bun 1.4.3; `make install-js` rejects other release lines and installs the
committed `bun.lock` with `--frozen-lockfile`. Oxlint's JavaScript plugin host
uses Node.js 24 or 26; CI pins Node.js 24.11.1. With nvm, `nvm use 24` selects
the matching release line. Both installed release lines pass the tooling suite.

The shared Make targets include both language toolchains. The narrower targets
are useful while developing the frontend or maintaining the lint plugin:

| Target              | Purpose                                                  |
| ------------------- | -------------------------------------------------------- |
| `make install-js`   | Install locked JavaScript development dependencies.      |
| `make fmt-js`       | Apply Biome formatting.                                  |
| `make check-fmt-js` | Check formatting without linting or writing files.       |
| `make lint-js`      | Run Biome and type-aware Oxlint.                         |
| `make typecheck-js` | Run TypeScript with no emitted output.                   |
| `make test-js`      | Run Bun tests, property checks, and bundle verification. |
| `make audit-js`     | Check the JavaScript lockfile for known vulnerabilities. |

Table 1: JavaScript and TypeScript quality gates.

Biome uses Simulacat's formatting and rule configuration: two spaces,
120-column code, single quotes, semicolons, and no trailing commas. It enforces
70-line functions, at most four parameters, and cognitive complexity eight.
Oxlint adds McCabe complexity eight, nesting depth three, and the local df12
predicate and documentation rules, alongside `unicorn` and `ai-deslop` rules.
Type-aware checks use the pinned `oxlint-tsgolint` backend. Temporary
suppressions must explain the invariant and link to the planned removal.

`tsconfig.json` covers TypeScript and TSX in `src/` and `tests/`, with strict
checking, exact optional properties, checked indexed access, explicit
overrides, and bundler module resolution. The imported plugin and its fixtures
remain JavaScript, checked by both linters and the Bun behavioural tests. No
legacy JSDoc baseline is imported.

The standalone HTML in `reference/` is supplied design material and stays
outside the JavaScript tool scopes. The live frontend belongs in `src/`; its
code must pass the same gates as the tooling tests.

`tools/oxlint-plugin-df12/` is an imported implementation of the established
df12 rules, split into predicate complexity, JSDoc validation, and internal
JSDoc helpers to meet the repository's 400-line file limit. Those helpers are
private to this plugin, and `tests/fixtures/oxlint.js` is private to its tests;
neither is an application utility or public API. Preserve the plugin's bundled
MIT licence when copying it elsewhere. The
[tooling decision](adrs/adr-0001-typescript-tooling.md) records its provenance,
dependency pins, and scope.

Bun 1.4.x owns JavaScript testing and bundling. The tooling suite verifies the
bundle API using a disposable TypeScript entrypoint. `make build-web` bundles
the application entrypoint and semantic stylesheet into the packaged
`ishiban/web/` directory; the Python `make build` target installs the Python
package separately, and a release wheel already contains that bundle.

## Automation scripts

The [Scripting standards](scripting-standards.md) document provides guidance
for adding or updating helper scripts. New and updated scripts are expected to
use `Cyclopts` for command-line interfaces, `cuprum` for typed and
catalogue-bound external command execution, `pathlib` for filesystem paths, and
`cmd-mox` for tests that mock external executables.

Script changes should update the scripting guide when they introduce a new
convention, command catalogue, testing pattern, or operational expectation that
future contributors need to follow.

### Vendored Cuprum guides

`docs/cuprum-users-guide.md` and `docs/cuprum-v0-2-0-migration-guide.md` are
verbatim upstream imports at Cuprum tag `v0.2.0-beta3`, commit
`2d1b6e25303c8357caf5e7d1d271c7e9641fbcc1`. Do not edit them by hand. They were
generated with `scripts/vendor_tagged_guides_cli.py` from
`agent-helper-scripts` at revision `70fb9207bc61e73b085ea4e4219cfd303d0a8f4c`,
run from this repository root against an upstream checkout of `leynos/cuprum`
at that commit:

```shell
uv run --script ../agent-helper-scripts/scripts/vendor_tagged_guides_cli.py \
    --tag v0.2.0-beta3 \
    --repository leynos/cuprum \
    --source ../cuprum/docs \
    --output docs \
    --map users-guide.md=cuprum-users-guide.md \
    --map v0-2-0-migration-guide.md=cuprum-v0-2-0-migration-guide.md
```

The tool converts upstream-relative links to revision-pinned URLs, links
between the two vendored guides become local links, and the generated
provenance note records the tag. The tool refuses to convert a source that
already carries the note, so a refresh must remove the previous outputs first;
it never overwrites a vendored copy in place.

To move to a newer release:

1. Determine the new release tag and its full commit:
   `git -C ../cuprum fetch --tags`, then `git -C ../cuprum rev-parse <new-tag>`.
2. Check out that commit in the upstream `../cuprum` checkout.
3. Delete the two vendored outputs:
   `git rm docs/cuprum-users-guide.md docs/cuprum-v0-2-0-migration-guide.md` (or
   `rm` them before the first commit).
4. Rerun the command above with `--tag` set to the new tag and, when the
   migration guide's filename changes for a new major series, a matching
   `--map`.
5. Verify the new provenance note names the new tag, and commit the regenerated
   files and the updated commit SHA in this section.

#### Known gaps in the vendored guides

The vendored text is upstream's, so a documented behaviour that differs from
the implemented one is corrected upstream and refreshed here, never patched in
place. Known divergences at `v0.2.0-beta3`:

- **Relative executable bindings.** The users' guide says a separator-bearing
  relative binding with no `cwd` is "taken as relative to the process's own
  directory". In practice `allow_relative=True` normalizes the binding through
  `PurePath(...).as_posix()`, so `./tool` becomes `tool` and is then resolved on
  `PATH`. A caller can silently run a different, `PATH`-installed executable.
  Any such executable must be anchored to an absolute path before binding, as
  `_anchored_executable` in `ishiban/commands.py` does: it resolves the
  containing directory and keeps the final component verbatim. Resolving only
  the directory removes `..` segments, which Cuprum rejects even with
  `allow_relative=True`, while avoiding `resolve()` on the whole path, which
  would replace a symlink's `argv[0]` with its target. Recorded upstream as
  `cuprum#831`; refresh the guide only after that text changes.
- **Timeout overshoot.** The users' guide lists the cleanup allowances and
  implies they bound a timed run's overshoot. A blocked `observe` hook can keep
  the run open after the child exits, because that final wait is outside the
  configured timeout. This repository registers no such hook, but its reads can
  still exceed a caller-facing deadline for a second reason: the post-SIGKILL
  reap of a `D`-state child is unbounded. That is the documented exception in
  `AGENTS.md` and [ADR 013](adrs/adr-0013-cuprum-command-execution.md), so
  treat a deadline as a bound on ordinary reads, not a hard ceiling.
- **Capture spill lifetime.** The users' guide says a spilled stream's text is
  in the file its record names, but the default `keep_file=False` removes that
  file before the run returns; only `keep_file=True` keeps it readable.
- **Inherited stdio.** The stdio table maps an inherited stream to `echo`, but
  `echo=True` mirrors through a pipe and can truncate long lines. The
  inheritance mode is `StdioTarget.inherit()`, which cannot be combined with
  capture or echo.

Both are recorded as upstream documentation defects alongside `cuprum#830` and
`cuprum#831`; refresh the vendored text when upstream corrects them.

### Vendored Femtologging guides

`docs/femtologging-users-guide.md` and
`docs/femtologging-v0-2-0-migration-guide.md` are verbatim upstream imports at
Femtologging tag `v0.2.0-beta1`, commit
`5b3c5abe2e2f5fae9ca5217c0cac3a982861a3ed`. Do not edit them by hand. They were
generated with `scripts/vendor_tagged_guides_cli.py` from
`agent-helper-scripts` at revision `826ba3803b1d750d5c26d410ed254996fb9d9f16`,
run from this repository root against an upstream checkout of
`leynos/femtologging` at that commit:

```shell
uv run --script ../agent-helper-scripts/scripts/vendor_tagged_guides_cli.py \
    --tag v0.2.0-beta1 \
    --repository leynos/femtologging \
    --source ../femtologging/docs \
    --output docs \
    --map users-guide.md=femtologging-users-guide.md \
    --map v0-2-0-migration-guide.md=femtologging-v0-2-0-migration-guide.md
```

The conversion, provenance note and refresh procedure are the same as for the
Cuprum guides above: the tool converts upstream-relative links to
revision-pinned URLs, links between the two vendored guides become local links,
and it refuses a source that already carries the note, so a refresh removes the
previous outputs first. To move to a newer release, resolve the new tag's full
commit, check it out in the upstream checkout, delete the two vendored outputs,
and rerun the command with `--tag` set to the new tag and a matching `--map`
when the migration guide's filename changes.

#### Pinned wheel and provenance

The release pin is `femtologging==0.2.0b1`, recorded exactly in
`pyproject.toml` and `uv.lock`. The installed CPython 3.14 manylinux x86_64
wheel is
`femtologging-0.2.0b1-cp314-cp314-manylinux_2_17_x86_64.manylinux2014_x86_64.whl`
with SHA-256
`ecffec727358aa37bce18579707a5636420e3b35d76d3cbf9cdf9872ad8677dc`; the same
`.publish.attestation` records the build as `refs/tags/v0.2.0-beta1` at commit
`72870631c8e8862e09624a723ca123bf7b2bdf60`, the tag's direct parent. The only
difference between that parent and the tag commit is release packaging,
documentation and tests, so the wheel's runtime source matches the tag apart
from non-runtime files. Record this provenance separately from the wheel
digest: the attestation names the parent, the guide import is pinned to the tag.

#### Unsupported interpreters

Published wheels cover CPython 3.12, 3.13 and 3.14 only, including the free-
threaded variants of none of them. A 3.15 or free-threaded interpreter has no
matching wheel and resolves to a source build that needs `rustc`, `cargo` and
`maturin`. Because the project declares `requires-python = ">=3.14"` with no
upper bound, a resolver free to choose 3.15 or a free-threaded build would fail
or silently fall back to that source build. The development interpreter is
therefore pinned to `3.14` in `.python-version`, which `uv sync` honours, so
the local venv matches the CI lanes (all pinned to 3.14) and installs the
wheel. Treat 3.15 and free-threaded builds as unsupported until upstream
publishes those wheels.

## Release packaging and pipeline

The production browser bundle is built into `ishiban/web/`, which is ignored by
Git and selected as a Hatch artefact for both the wheel and the sdist.
`pyproject.toml` lists exactly `index.html`, `app.js`, `styles.css`,
`favicon.ico`, `favicon.png` and `coderabbit-rabbit.svg`; the sdist
additionally uses an explicit source allowlist so tests, documentation, CI
configuration and private state cannot travel. Alembic migrations remain
force-included at `ishiban/migrations`.

The API test decodes both served favicons with dev-only Pillow. It loads the
180×180 PNG and every 16×16, 32×32 and 48×48 ICO entry, so a valid file
signature alone cannot hide a truncated or malformed image. Pillow is not a
runtime package dependency.

Python package modules travel only when their paths appear in
`scripts/release_package_files.py`. Adding a module under `ishiban/` without a
manifest entry makes the inspector reject the archive as an unexpected member;
`tests/test_release_dist_inspect.py` compares the manifest with the source tree.

`ishiban/web_resources.py` resolves the bundle through `importlib.resources` and
`serve` keeps the resource context open for the whole Uvicorn lifetime, so a
loader that extracts to a temporary directory cannot remove the assets while
they are served. `--web-root` selects an alternative directory for development
or tests; the working directory never supplies assets implicitly.

`make build-web` installs the locked frontend dependencies with Bun 1.4.x and
runs `scripts/build-web.mjs`. `make build-release` depends on it, builds the
sdist and wheel with the pinned `build` frontend, and runs the distribution
inspector. `make test-dist` additionally installs the direct wheel and the
wheel rebuilt from the sdist into clean environments and exercises the
installed CLI, packaged migrations, asset bytes and shutdown. Those tests are
marked `distribution` and deselected by the default suite. Their helpers are
`tests/distribution_support.py` for ephemeral ports and journal waits,
`tests/installed_artefact_support.py` for building, installing and collecting,
and `tests/installed_server_support.py` for serving and comparing assets. The
`packaging==26.3` development pin is the independent version oracle for the
release version property tests.

The release scripts are the documented exception to the Cyclopts and Cuprum
scripting baseline: `scripts/release_assets.py`, `release_staging.py`,
`release_github_upload.py`, `release_provenance.py`, `release_version.py`,
`release_gh_version.py`, `release_assets_cli.py`, `release_package_files.py`,
`release_dist_archive.py`, `release_dist_assets.py`, `release_dist_rules.py`,
`release_dist_inspect.py` and `release_telemetry.py` use only the Python
standard library, because the job holding the PyPI OIDC credential must not
resolve third-party code. Network access stays in the workflow's `curl` and
`gh` steps. The scripts run under the workflow's pinned Python 3.14, and
`make build-release` runs the distribution inspector over the built archives.

The release workflow and its contracts are recorded in
[ADR 0011](adrs/adr-0011-packaged-frontend-and-release-pipeline.md) and the
operator procedure in [Release process](release-process.md). The ported tests
run the checked-in workflow steps against `tests/release_fake_tools.py`
stand-ins for `gh` and `curl`, and the reusable build is covered separately.

The Makefile resolves `BUN_DIR` from the selected `BUN` and prefixes it on the
child `PATH`, so a nested `bun test` or a real-Bun pytest child uses the same
version as the outer command. This matters when another Bun installation is
earlier on the inherited `PATH`.

Duplication exceptions for the ported release tests are recorded in
`pyproject.toml` with the reviewed reason for each family. They cover import
scaffolding and independent per-job scenario setup, not shared algorithms; the
executed step helpers and provenance parser remain single implementations.

## GitHub Actions

The generated repository includes GitHub Actions workflows and local composite
actions under `.github/`.

- `.github/workflows/ci.yml` runs on pushes to `main` and on pull requests. It
  sets up Python 3.14, installs `uv`, validates the generated `Makefile` with
  `mbake`, installs CLI tools, then runs `make build`, `make check-fmt`,
  `make lint`, `make typecheck`, `make markdownlint`, and `make audit` except
  for Dependabot pull requests via `if: github.actor != 'dependabot[bot]'`. The
  Markdown target includes repository-wide spelling. CI provisions Go and
  Rust/Cargo toolchains for installing CLI tools, then delegates coverage
  generation to the shared coverage action. Rust lint and test tools are
  installed and `rust_extension/Cargo.toml` is passed to coverage only when the
  Rust extension is enabled.
- `.github/workflows/audit.yml` runs `make audit` against the default branch
  weekly as the compensating control for the Dependabot CI bypass.
- `.github/workflows/act-validation.yml` runs rendered workflow validation in a
  separate workflow. It installs `act`, checks Docker availability, and runs
  `make test WITH_ACT=1` outside the coverage path.
- `.github/workflows/release.yml` runs when a `v*.*.*` tag is pushed. It checks
  the tag against `pyproject.toml`, builds and tests the browser bundle and
  distributions, attests exactly one wheel and sdist, creates or reuses a draft
  GitHub Release, publishes to PyPI through Trusted Publishing, and reconciles
  both destinations before publishing the release. See
  [the release process](release-process.md).
- `.github/workflows/build-wheels.yml` is the reusable `workflow_call` build.
  It pins Bun 1.4.3, builds the frontend, runs `make test-dist`, inspects the
  wheel and sdist against the packaging contract, and uploads a `distributions`
  artefact. It has no native matrix or composite build action.

- `.github/workflows/mutation-testing.yml` runs daily at 09:30 UTC and supports
  manual dispatch. It delegates to reusable workflows from
  `leynos/shared-actions`; stagger the generated cron schedule before adopting
  it alongside other repositories.

  The mutmut job is generated only when the minimum Python version is 3.13 or
  newer because the shared workflow helpers require Python 3.13 or newer.

- `.github/actions/release-telemetry` writes the fail-open phase record and
  uploads it for 90 days; it never blocks a release.
- `.github/dependabot.yml` enables dependency update pull requests for GitHub
  Actions and Python packages. Rust-enabled projects also receive Cargo updates.
- Actionlint 1.7.12 predates GitHub's `concurrency.queue`; `make lint-actions`
  ignores only that diagnostic until
  [actionlint#654](https://github.com/rhysd/actionlint/pull/654) ships.

CI provisions Go 1.27 before installing Actionlint 1.7.12, whose minimum is Go
1.25; module caching is disabled because the project has no Go module. It also
provisions stable Rust/Cargo for the `mdtablefix` `cargo-binstall` installer in
both pure-Python and Rust-enabled projects. These prerequisites do not change
the selected `python_version` application baseline. In Rust-enabled projects,
the Rust lint and test cache uses the `rust_extension -> target` workspace
while retaining the tool-cache directories; Rust-specific cache configuration
and tools remain conditional on the extension.

The `CS_ACCESS_TOKEN` secret must be configured when CodeScene coverage upload
is required. The main coverage publisher checks for it in a `codescene-token`
step and skips the upload when it is absent; the uploader pins its own CLI, so
no digest variable or refresh workflow is needed.

## Shared spelling configuration

Run `make spelling` to enforce en-GB-oxendict spelling. The shared
`typos-config-builder` gate regenerates `typos.toml` from the live estate
dictionary in `leynos/agent-helper-scripts` and the `typos.local.toml` overlay
on every run, then checks all repository content. A word added to the shared
dictionary therefore needs no change here, and `typos.toml` must never be drift
checked in continuous integration. `typos.toml` is generated output, but it is
tracked: commit the regenerated file after a `make spelling` run changes it.
The local cache that keeps the gate usable when the authority is temporarily
unreachable is ignored by Git. Add only narrow project-specific terms and
exclusions to `typos.local.toml`; never edit generated `typos.toml` by hand.

The builder requires Python 3.14 or newer, so the Makefile passes
`--python 3.14` to `uv tool run`; keep it when the interpreter matrix changes.

Every other uv call goes through the vendored `scripts/uv_gate.py` helper
(`UV_GATE`), which `make` runs with `python3` 3.9 or newer. It finds `uv` on
`PATH` (outside `~/.lody`), uses the global uv cache and runs offline first
with at most one online attempt; there is no `UV` override. `make build` runs
`prepare`, so a stale `uv.lock` fails the build instead of being rewritten.
`scripts/uv_gate.py` is the shared-actions helper copied byte for byte: update
it by copying the canonical file, never by editing it, and it is excluded from
the Python targets and from the duplication gate. A `uv` that reports only
`Git operation failed` for a Git source missing from the cache is not retried
online by the helper: warm the cache once with `uv tool run` on that source.
The helper was verified here with uv 0.13.7, which names the offline reason for
a cold cache; an older uv needs that warm-up before the first `make` run.

## Proof-of-concept boundary conventions

The API marks responses `Cache-Control: no-store`. Browser assets currently
have stable filenames, so a local rebuild must not leave old interaction
handlers in a browser's heuristic cache. Fingerprinted production assets are
outside this spike.

The collector applies migrations to its selected state directory through an
injected SQLAlchemy connection. `tests/test_wheel_migrations.py` builds the
actual wheel and initializes its extracted package in an isolated interpreter
outside the checkout, checking the imported path, schema head and initial
snapshot. The same wheel runs the actual collector CLI against a dedicated fake
Lody stream, persists an observer event and shuts down on SIGINT. Owned process
groups are reaped if the test fails. This regression covers installed resources
and streaming lifecycle rather than substituting command responses for
packaging. Standalone Alembic commands use the synchronous SQLite driver and
target `.ishiban/observatory.sqlite3` relative to the checkout's `alembic.ini`,
independently of the caller's working directory. That repository-relative
target is intentionally separate from the CLI's XDG default: `alembic.ini`
stays unchanged, and operators run the collector instead when they want the
default location migrated. Create the `.ishiban/` directory first. A custom
collector `--state-directory` continues to use its injected connection rather
than the standalone URL.

Storage assertion shapes live in `tests/storage_contracts.pyi`. These static
contracts describe camel-case public JSON fields without constructing unused
runtime classes. The test helpers import them only for type checking.
`pytest-bdd` step decorators and Falcon lifecycle callbacks are documented
runtime entry points in the quality configuration; their implementations remain
subject to linting and behavioural tests.

## Enrichment command and query boundaries

[ADR 0009](adrs/adr-0009-enrichment-command-query-boundary.md) records the
accepted POC split. Classify every new route by effect, not by HTTP method:

- A retained-data query reads committed journal rows, events, health, the
  durable cursor or browser-supplied interface state. It may overlay the
  activity sidecar but must not start an upstream child or write durable state.
- A singular bounded enrichment read may start at most one fixed, read-only
  `lody` or `gh` child and may write only the activity sidecar. A batch may
  start one child per pending member within its concurrency bound. Keep each
  route's process, output, time, cache and concurrency bounds explicit.
- A collector command has no HTTP route. Only the collector writes the journal,
  advances collector generations and owns evidence generation.
- `POST` is acceptable for a bounded read that carries a JSON body; it is not
  permission to add a command, job or task dispatch.

Durable-effect rules:

- Do not append or rewrite journal events, advance the cursor or invent
  `lastEvidenceGeneration` from an API route.
- Do not let inspector title or agent reads change workflow stage, stage reason
  or PR associations; those remain collector evidence under
  [ADR 002](adrs/adr-0002-workflow-evidence.md).
- Keep validation before use: protocol version, workspace identity, session
  identity, known state and revision. Upstream results must report the
  requested workspace; sidecar writes are scoped by the configured store
  workspace rather than by a re-read workspace field.
- Shared SQLite permissions do not enforce collector-only ownership. Code
  review and tests enforce it.
- A new durable local effect needs an ADR. Reuse the existing activity sidecar
  where last-known runtime evidence is enough rather than adding another store.

Test seams:

- Use `opened_store`, `seed_unknown_sessions` and `remember_idle_activity` from
  `tests/storage_support.py` and `tests/batch_activity_support.py` for
  retained-data and sidecar scenarios.
- Use `tests/enrichment_boundary_support.py` for retained-data boundary tests.
  Its `retained_state` captures events, cursor and sidecar rows, `failing_spy`
  registers a failing `lody` or `gh` spy, and `stream_replay` reads a bounded
  events-route replay. A new boundary test should call these helpers rather
  than re-implement the spy and state capture.
- For retained-data queries, register `cmd-mox` spies for `lody` and `gh` with
  no expectations, call the route, then assert no invocations and unchanged
  journal events, cursor and every sidecar column.
- Use `ActivityResolutionOptions` for injected clocks and pass `clock` and
  `lookup` to `PullRequestTitles` for title-cache timing and reads.
- `LazyActivity` exposes neither an adapter nor a clock, so patch it, and the
  collector, at module level as `tests/test_lazy_activity.py` does for
  `_monotonic_time` and its cache bounds.
- Keep dedicated child executables for chunking, delayed EOF, transport
  teardown, deadlines and cancellation, where command-response doubles cannot
  exercise the contract.

## Verify Issue Studio

`src/ui/page-heading.tsx` is the one capability heading for Studio pages: an
eyebrow, a level-one title, a one-sentence description, right-hand edition
notes and optional actions. Use it for every Studio page so headings stay
consistent with the shared brand bar and tabs in `src/main.tsx`. Its classes
are prefixed `page-heading__` because page-scoped rules such as
`.gist .eyebrow` would otherwise override it. The board keeps its own
`.board-heading`, which follows the same layout but also carries workspace
identity and source health. Keep heading copy truthful to each page's read-only
or copy-only boundary.

Use `tests/studio_support.py` for ordinary Studio API, GitHub sync and
behavioural fixtures. It shares the GitHub App transport mock and scripts Lody
catalogues through `cmd-mox`. Keep chunking and framing tests on a real child.
Studio reads share the bounded Lody process adapter and the installation
transport with the board. The Studio service owns its own clients and cache for
one API worker. Selected-repository pagination belongs only to Studio GitHub
sync, while issue writes and Lody catalogue projections stay within their
respective remote-cache modules. The small projection helpers are local to
those boundaries. The Lody decoder's shared item-envelope helper applies only
to workspace-scoped catalogue lists; the GitHub repository list keeps its own
validated envelope. See the [cache design](studio-remote-cache-design.md).
`StudioLodyReader._read_catalogue` is the one bounded list-and-decode path for
agent configurations, roles, projects and MCP servers; keep the explicit
`list_machines` entrypoint for transport framing probes. The
`_base_catalogue_values` helper is scoped to the shared identity columns of
machine and agent configuration cache inserts. It receives each validated
cached row so the two distinct ID fields stay tied to their typed source. It
does not format user-authored task annotations. Role decoding applies its
non-negative count and revision normalization after validating the workspace
envelope. `StudioLodyReader._read_dispatch_batch` owns five concurrent bounded
reads; only a complete batch reaches the atomic cache replacement. Keep the two
unrelated typed declarations for agent configuration storage and fake lazy
response options separate, and keep import blocks local to the store, route and
enrichment-writer and stale-active reconciler boundaries. `LodySyncTarget`
binds each catalogue's cache kind and TTL; its shared outcome helpers record
only the watermark and redacted failure category after each resource-specific
read and cache replacement. Studio Lody sync uses
`ishiban.read_failure.read_failure_category` for the existing bounded Lody
deadline, protocol and CLI tokens. `remote_cache_lody.py` qualifies its
type-only row references through `studio_lody_decoders` to keep that import
boundary distinct from other storage modules.

## Duplication review

Studio shares provider fixtures, command construction for paged lists, response
formatting, watermark storage and the existing UTC clock helper. The reviewed
Nose matches retain explicit typing imports, labelled form controls, separate
query validation, resource-specific expiry periods and independent assertions
for access, failure and freshness. Revisit the named exceptions in
`pyproject.toml` when these contracts change.

The spike consolidates decoded string access, UTC timestamps, session lookup,
turn-field encoding, and board selection contracts. The remaining reviewed Nose
families are immutable migration declarations, explicit module imports,
independent test boundary reads, typed contract casts, Falcon injection
constructors, and short presentation or transport-state branches. The snapshot
and journal record dataclasses (`Envelope`, `JournalEvent`, `RecencyUpdate`)
retain independent validation boundaries despite their matching field shapes.
The generation-owned cache regressions share a local collector fixture for
reader setup and teardown, and their timestamp changes use the existing family
test helper. The single observed five-member `TYPE_CHECKING` allowance covers
only imports in `storage/store.py`, `api_routes.py`,
`storage/enrichment_writer.py`, `stale_active_reconciler.py` and the
cache-regression test `tests/test_collector_enrichment_cache_fences.py`. The
reconciler joined the family when the Roadmap routes widened the route imports.
It has no executable policy and must be rechecked if any member changes; see
[PR #108](https://github.com/leynos/ishiban/pull/108) and
[PR #111](https://github.com/leynos/ishiban/pull/111). The snapshot and
cursor-only store accessors retain their own initialization and transaction
wrappers; their shared cursor SQL is extracted. The transport tests share only
fetch-spy and virtual-clock ownership, keeping each failure scenario's
assertions independent. `tests/test_collector_storage_recovery.py` and
`tests/test_enrichment_boundary.py` share only typing-only imports. A two-file
allowance covers that pair alone, while a separate three-file allowance adds
`ishiban/storage/store.py` and background-task test imports; recheck each
allowance when any module in it changes. The tracker now lives in
`ishiban/background_state.py`, so its independent None guard is reviewed
against the workspace-state notice there. Collector wiring and retry imports
join the existing typing-only import family. Expected read-failure categories
are shared by `ishiban/read_failure.py`; GitHub and Lody keep separate warning
messages and may extend categories at their own boundaries. The targeted
storage operation and reconnect lifecycle test have one exact two-file
allowance for type-checking imports only; their runtime behaviour and
dependency ownership remain independent.

The PR enrichment module's `TYPE_CHECKING` imports also match independent
collector recovery, retained API boundary and background-task test imports.
Nose reported only declarations, with no repeated executable logic. Retain the
exact four-file allowance in `pyproject.toml` while the imports are needed.
Review it again when any member changes and remove it if the match disappears.
The allowance applies to the import layout introduced in
[PR #107](https://github.com/leynos/ishiban/pull/107).

The tooltip unit tests keep their skip-window cases in
`tests/task-tooltip-skip-delay.test.tsx`, while `tests/task-tooltip.test.tsx`
retains the remaining cases, so both modules stay within the 400-line limit.
The reviewed pair shares only the render harness and common imports, not
scenario logic. The exception is limited to that pair, must be rechecked when
either file changes, and must not extend to shared algorithms.

On-demand activity and inspector metadata retain distinct response schemas and
failure results, while sharing bounded subprocess ownership. Projection-only
and transcript-bearing reads use distinct existing queries under explicit
transactions. Their short transaction wrappers, injected resource constructors,
and independently arranged API/clipboard assertions are reviewed duplication
exceptions rather than reasons to couple unrelated contracts. Title-cache TTL
scenarios share one parametrized test for positive and negative expiry. Reader
tests share process creation and call-log polling while preserving different
observer/session-show envelopes. Brief setup and partial-result assertions
remain independent where the tests distinguish cache expiry, identity
validation, waiter cancellation, and service shutdown.

`tests/merged_output_process.py` adapts the existing bounded child reaper for
test command runners that merge stderr into stdout. Bun capture and executable
guide examples share it after their bounded readers stop. It drains discarded
output and preserves cancellation during teardown, including for an exited
child whose pipe is still open. Keep this adapter scoped to merged-output test
children; production process ownership stays in its existing adapter.

Collector startup tests keep their workspace-adjusted observer frames and
initial PR catalogue builders, controlled stream and bounded polling helpers
local to `tests/test_collector_startup.py`. They hold enrichment behind a
release event while asserting durable live ingestion, then verify that stale
metadata preserves runtime state. Catalogue metadata may advance a session's
local cursor after the observer event; the journal row retains its original
post-event projection. Startup remains `catalogue_ready` until initial
reconciliation succeeds or a handled source failure records a warning; a
retryable storage failure keeps that phase across attempts. The later
`following` source record follows all initial catalogue records in durable
order; the browser keeps that phase quiet while still applying live state.
Later metadata and runtime changes retain their normal cues. The local
subscription wrapper in `tests/board-startup-updates.test.tsx` connects the
real board to sequential `BoardStore` updates, testing that same startup order
without relying on React to batch frames. Keep that wrapper local to this
regression.

The owned catalogue refresher catches SQLAlchemy `OperationalError` and retries
with exponential delays from one to 30 seconds, resetting after success.
Cancellation interrupts the retry sleep and uses the existing task reaper.
Initial retries retain their catalogue and `catalogue_ready` phase until the
attempt settles; periodic retries retain `following`. A storage warning is
persisted when possible, otherwise a fixed diagnostic is logged without raw
exception details. `tests/test_collector_storage_recovery.py` keeps its fault
injection and controlled retry helpers local to the real-store recovery tests.
Both collector suites reuse `storage_support.observer_frame` to adapt committed
observer fixtures to their isolated `w1` workspace; keep this helper scoped to
those journal fixtures rather than general input rewriting.

`collector_retry.ingest_with_retry` owns only the commit of an already decoded
observer record. It retains the same event and raw bytes across retryable
storage failures before the next stream read; journal deduplication handles an
uncertain acknowledgement. Its backoff is cancellable and capped at 30 seconds.
The final stopped-health diagnostic cannot replace incoming cancellation. Keep
this helper at the observer commit boundary rather than turning it into a
general retry framework. Native-child ingestion tests exercise failures before
and after commit and cancellation while the first record remains uncommitted.

Generation allocation and disconnected-health writes use a collector-private
lifecycle retry with cancellable delays capped at 30 seconds. Its returned
integer is forwarded unchanged; only an acknowledged generation can own
observation and later health writes. A lost acknowledgement can leave a
committed connecting generation without an observer before the next allocation.
Cancellation during that uncertainty skips stale-generation final health and
logs a fixed diagnostic. Keep this retry scoped to collector lifecycle journal
commands. The append-only generation journal remains monotonic, and a later
start establishes the next quiet baseline without replaying upstream gaps. The
real-store lifecycle tests reuse `RefreshClock` from the collector storage
suite, as do the ingestion tests. It controls only these collector retry and
periodic waits; production clocks and browser scheduling remain separate.

The metadata-only restart BDD scenario runs two native read-only observers
through `Collector.run`, reaping the first before closing and reopening the
same journal. A distinct second stream must commit metadata under the new
generation before the real Falcon snapshot is checked for retained completion
and its original evidence generation. The scenario owns its runner, stores,
frame file and child processes; it does not call ingestion directly.

`tests/test_collector_ingestion_properties.py` runs 25 generated finite streams
and explicit controls through `_follow` and the real store. Each record has
independent repeated faults before and after commit. The reader refuses to
advance before acknowledgement; assertions check identical raw bytes on every
attempt, one committed row per sequence, source order and unknown v1 fields in
decoded journal payloads. It reuses the startup suite's controlled child and
the protocol suite's `event_line` only within these observer tests. Keep its
probe and fault model local to this property; native transport, cancellation
and backoff tests remain separate.

`tests/test_runtime_evidence_properties.py` drives the real store through 40
generated histories of at most 12 actions, plus explicit mixed-source and
restart examples. Its independent model checks every committed prefix across
persisted observations, metadata, catalogue updates, turn events and generation
changes. It checks runtime replacement and preservation, evidence generations,
activity cursors and PR context. Mutating metadata to erase state or a turn to
lose its evidence generation makes the corresponding assertion fail. The model
and action builders belong to this suite; they are finite test evidence, not a
formal proof or a second production policy implementation.

`tests/test_protocol_properties.py` reuses the existing `event_line` fixture
builder for 60 generated mixed histories and explicit controls. Valid prefixes
exercise each recognized observer record type. Invalid identity, sequence,
timestamp, JSON and payload records must preserve both stream-position fields;
the next valid record must still accept the unconsumed sequence. The
independent model tracks only accepted stream identity and sequence. Keep its
perturbation builders local to this decoder contract rather than duplicating
validation policy in production.

Rendered Board search tests use distinct family titles, IDs, repositories and
branches. Repository-only and branch-only queries must leave exactly the
matching family mark visible. Removing either matching field makes its
corresponding regression fail; the production search source is restored after
each control.

`tests/test_activity_sidecar_properties.py` drives the real store and activity
sidecar through 30 generated histories of at most 10 actions and four explicit
cases. Its independent model covers captured and delayed results, metadata-only
updates, newer executions and reopening. Every prefix checks the overlay,
retained metadata and journal ownership; lookup and restore cannot append
journal events or advance the cursor. Keep its `History` fixture local to this
sidecar contract and reuse the existing storage builders. The durable sidecar
has no expiry. The bounded `LazyActivity` request cache has a TTL; its cache is
an optimization and does not define the lifetime of persisted evidence.

`tests/test_cli_coverage.py` exercises Cyclopts option parsing with a cmd-mox
catalogue and the real collector, reconciliation, and store. Its bounded
observer replacement stops after one metadata reconciliation. The test-local
projection types assert the retained PR fields and resulting stage; keep them
local to this CLI contract. Native observer transport and cancellation remain
in the process suites.

`tests/test_cli_state_directory.py` owns the CLI state-location contract. It
runs the real commands from different working directories, checks relative and
absolute overrides, and verifies the marker guard, the read-only legacy notice,
the activity sidecar location and signing-key reuse. `tests/conftest.py` sets
`XDG_STATE_HOME` under each test's `tmp_path` for every test, so a command that
omits `--state-directory` cannot reach the developer's real state. `HOME` is
not overridden globally. `tests/test_state_directory.py` keeps the resolver
truth table with explicit environment maps, including the Hypothesis property
that an invalid XDG value always resolves to an absolute path. It also proves
that selection emits nothing, and it exercises the legacy probe and notice
through their query results and a caller-supplied `StringIO` stream instead of
patching `sys.stderr`.

`tests/test_user_guide_migration.py` keeps the published migration scenarios
together with their shared five-file fixture. Each scenario asserts a different
outcome: a successful move, preservation of a fresh default, an occupied
destination or backup, a symbolic link, an unset `HOME`, and an unusable
`HOME`. A generic scenario framework would hide the exact bytes, modes and exit
statuses this contract protects.

`pyproject.toml` records three reviewed CLI-test allowances. The
`tests/test_cli_state_directory.py` and `tests/test_cli_workspace_marker.py`
pair keeps its command-fixture imports and repeated fixture argument lists;
both modules use the command doubles in `tests/cli_state_support.py`, and an
import facade would obscure which contract each module verifies. The
`tests/lody_process_support.py`, `tests/test_cli_workspace_marker.py` and
`tests/test_release_publish_steps.py` group keeps one explicit private-directory
`mkdir`, while their fake-executable, marker and release-publish fixtures own
different contracts. The `tests/test_user_guide_migration.py` unit is covered
above. Recheck each allowance when its participating files change.

`tests/test_request_body_streaming.py` invokes the real ASGI route with
separate request frames and no `Content-Length`. It checks valid JSON at the
cumulative activity-body limit and rejection one byte above it before batch
decoding. Both removing the cumulative guard and replacing it with a per-chunk
check make this test fail. Keep its controlled sender and receiver local to
this body-limit contract; ordinary HTTP cases use the existing Falcon test
helpers.

`tests/session-updates-property.test.ts` drives the real update-cue hook with
two fixture sessions, controlled timers, and an independent operation-level
map. It checks 50 generated histories of 1 to 14 operations from 18 actions,
plus four explicit histories of up to 17 operations. Actions cover semantic and
revision-only changes, lazy enrichment, staggered 900 ms expiry, workspace
changes, and collector baseline resets. Each history owns its renderer and fake
timers and restores both in `finally`. Keep its clock driver and oracle local
to this cue contract; reuse the existing board snapshot fixture.

The readiness tests in `tests/test_api.py` inject SQLAlchemy read failures at
the bounded journal query: `/ready` must fail while `/health` remains live.
They separately confirm that a disconnected collector leaves a readable
database ready. Session-show rejection tests use `cmd-mox` and captured logging
to check safe categories, cache-hit silence and a quiet valid retry without
exposing private response fields.

Collector family recency is now derived from persisted journal projections, so
there is no browser recency hook or visibility lifecycle to model. The family
selection contract is covered by the pure candidate and family-graph tests;
collector writer tests cover stale-result rejection against execution and
message-evidence fences.

The public-preview and turn-transition property modules keep their own explicit
copy, typing and Hypothesis imports. Their exact file-pair exception covers a
reviewed seven-line declaration fragment, with no scenario or oracle logic. Do
not replace these dependencies with an import-only facade or extend that
exception to algorithms. The public-preview generator, typed preview reader and
fixed boundary witness stay local to
`tests/test_public_projection_properties.py`; they independently pin the public
100-turn limit and do not reuse the production digest implementation.

Each exception in `pyproject.toml` records its participating units or exact
files and its reason. Nose reports anonymous fragments without enclosing unit
names; those exceptions require file paths rather than function names. Review
these records whenever their files change, since native file matching can also
cover later fragments in those files. Do not add new copies or extend these
exceptions to unrelated files without another review. Frozen migrations must
remain independent of evolving model metadata, and source protocol records must
remain independent of journal-write records.

The family milestone shares browser-global fixtures, bounded frame decoding,
request deadlines, batch preflight and waiter cleanup. `CachedLodyReads` owns
the common bounded cache and task lifecycle for observation and session-show
reads; their adapters retain source validation and subprocess deadlines.
`CachedReadPolicy` supplies cache size, pending-read capacity, and success and
failure lifetimes. The keyword-only `is_success` predicate lets an adapter give
a non-`None` value that fails the predicate the shorter
`CachedReadPolicy.failure_seconds` lifetime. Without the predicate, every
non-`None` value keeps the success lifetime. The stale-active reconciler's
`LazyActivity` reader supplies this predicate so ineligible and unavailable
outcomes expire sooner. This helper is for read-only Lody lookups, not journal
writes or projection reconciliation. It reuses the cache-entry and
task-ownership primitives rather than implementing another registry.

After these extractions, reviewed residual families cover typed forwarding
methods, explicit imports, Falcon adapter declarations, independent clock/date
guards, and short test arrangements. The hook/board test pair is a shallow
module match with 15 shared lines, not a duplicate test algorithm; its scope,
viewport and revision assertions differ from the rendered workflow and pulse
assertions. Anonymous fragments require exact file keys because Nose supplies
no enclosing unit name. Those records are the narrowest available tool scope;
named forwarding and guard methods use exact function keys. Re-review them when
either file changes. Do not replace distinct capabilities or ownership
assertions with generic wrappers solely to change the detector's ranking.

The detail-page tests share one seeded API fixture, collector lifecycle tests
share one cached-PR setup, and coverage workflow tests share a local action
loader. `storage.reader._read_turn_page` owns the bounded keyset query,
lookahead and continuation; `read_detail` composes it with current session and
provenance reads. Workflow classification handles association eligibility and
active PRs, while `_classify_terminal` handles terminal evidence. The only new
Nose exception is the anonymous two-line nullable guard shared by
`detail_pagination.parse_turn_cursor` and
`storage.projections._turn_projection`. Nose cannot name these fragments by
function or range, so the exception names the exact file pair it supports. One
guard selects the API's first page; the other handles an absent stored turn. A
shared helper would couple unrelated contracts for trivial indirection. Revisit
the exception if cross-file duplication grows beyond that guard. The former
`Store.detail`/ `Store.session_projection` exception is removed because the
current scan no longer reports that family.

The client exposes its connection lifetime as `liveConnection`, an Effect
consumed by the cancellable `startLive` browser adapter. Scheduled retries
continue until the owner cancels the connection; transient failures update
visible transport health. Browser-managed EventSource reconnection retains its
stream, while a permanently closed source fails the scoped connection and
causes a fresh snapshot and stream after the retry delay. Tests supply Effect's
virtual clock to verify retry and cancellation behaviour without changing
production delays. The controllable EventSource fixture is confined to this
transport test and preserves the browser's connecting/open/closed states.

Protocol validators remain private to the Lody boundary. Compatibility,
process-local sequencing, session evidence vocabulary, and turn payloads have
separate checks; no generic application-wide validation framework is implied.
Journal ingestion validates identity and generation before routing to the
existing event-specific projection writers.

GitHub enrichment returns a private `_PullRequestLookup` with `records` and
`is_partial`. Its only production consumer is collector reconciliation. Each
bounded batch retains usable typed GraphQL fields, including after a nonzero
CLI exit, and a failed batch leaves other batches intact. Error objects retain
only failure markers; their messages are ignored. Partial enrichment keeps a
visible source warning. Fresh terminal catalogue statuses override older cached
active statuses while preserving a known PR title.

`CatalogueFramer` lives in the bounded CLI subprocess adapter and is reused by
every framed JSON read there, not only the catalogue reader. It scans incoming
bytes once to locate an object or optional array boundary. Its `allow_array`
option defaults to false; the Lody CLI reader opts in for automation wait lists
through `JsonReadOptions(allow_array=True)`. `JsonReadOptions` carries byte,
deadline, transport-log and root-shape bounds, and its defaults require a root
object. `read_json_value` with no options uses those same `JsonReadOptions()`
defaults, while `read_json_object` rejects arrays explicitly. The protocol
decoder then validates the entire buffered document exactly once. This
preserves completion before transport EOF without repeatedly copying and
parsing partial buffers. Framing alone never establishes JSON validity.
Generated chunk-boundary tests cover quoted delimiters, escapes, UTF-8, and
root completion.

Transient update cues belong to the board's private session-update hook. They
compare accepted projection revisions, expire through an owned cleanup timer,
and reset when the workspace changes. Density, filters, and panel selection do
not become observation events. Pulse overlays leave task-button identity and
keyboard focus intact; a repository or stage move may replace a button, so
focus restoration follows the session identity instead of an obsolete node.

The inspector is a native complementary region with explicit close and focus
restoration behaviour. Its desktop grid reserves a right-hand column; narrow
viewports stack the panel. The board owns its scroll viewport, including while
the inspector is open. The former modal-only Radix Dialog dependency is removed.

The default-branch cache keeps explicit expiry pruning at each mutating boundary
(`remember`, `record_use` and `seed`) so lookups stay side-effect free. The
repeated one-line call is deliberate, and that allowance covers only this unit;
recheck it when those boundaries change.

`ishiban/github_query.py` and `src/ui/session-updates.ts` share only a one-line
null guard. Default-branch query selection and latest-turn comparison are
unrelated surfaces across languages, so recheck that pair when either function
changes rather than adding a cross-language abstraction.

The Alembic revisions `0001_initial_journal.py` and
`0002_repository_default_branches.py` keep their standard downgrade sequence
explicit and historically immutable. Recheck that pair when either revision
changes; a shared helper would couple independent revision scripts.

An import-only allowance covers `tests/test_pull_requests.py`,
`tests/test_collector_pr_target.py` and
`tests/test_collector_primary_retention.py`. Each collector suite names its own
boundary, and the retention suite was split out to keep every module within the
line limit; a shared import facade would obscure which boundary failed. Recheck
that trio when any of the three modules changes.

`src/ui/board-model.ts` and `ishiban/primary_pr.py` share only a two-line
empty-result guard across unrelated domains: a browser provisional notice and a
Python primary-PR selector. Recheck that pair when either function changes; a
cross-language abstraction would couple independent surfaces.

The raising lookup double in `tests/github_lookup_support.py` and the raising
transport in `tests/test_github_pr_failures.py` share only an async raise.
Their return contracts differ (`_PullRequestLookup` versus a
`GitHubResult`/exit tuple), so sharing them would require casts or a fictional
protocol. Recheck that pair when either function changes.

`ishiban/inspector_api.py`, `ishiban/collector_enrichment.py` and
`tests/storage_support.py` share only typing-only import scaffolding at
unrelated store/reader, cache/domain and storage-fixture boundaries. Recheck
that trio when any module changes; a shared import facade would obscure which
boundary failed.

## Formatted task tooltips

`@radix-ui/react-tooltip` 1.4.1 owns passive mark facts alongside the Radix
context menu for local task annotations. `src/ui/task-tooltip.tsx` owns both
the single `TaskTooltipProvider` rendered inside `BoardDisplay` and the
`TaskTooltip` wrapper applied to real marks. The provider sets `delayDuration`
and `skipDelayDuration` from the exported `TASK_TOOLTIP_DELAY_MS` (150 ms) and
`TASK_TOOLTIP_SKIP_DELAY_MS` (300 ms). Moving between adjacent marks while a
tooltip is visible hands it off immediately, preserving hoverable content.
Keyboard focus opens instantly. Only pointer hover waits. Add no per-root
`delayDuration` override, so every mark shares one delay policy. `TaskTooltip`
composes `Root`, `Trigger asChild`, `Portal` and `Content` over the existing
native button. There is no wrapper element, so the mark keeps its accessible
name, `data-*` identity, selection and inspector ARIA attributes, click
handler, and `rootId` ref registration. Each `TaskContextMenu` tracks its own
open state and provides it only to its mark's tooltip. While the menu owns
keyboard focus, the tooltip root closes and its portal is absent. This prevents
the tooltip's dismissible layer from consuming the first Escape meant for the
menu. A normal later focus or hover may open the tooltip again. The private
`useTooltipOpenState` and `useTooltipPointerHandlers` hooks are scoped to this
wrapper. They keep menu suppression and pointer handoff together with the
trigger handlers while the component renders the Radix structure.

Tooltip facts are pure. `taskTooltipFacts(family, repositoryName, generation)`
in `src/ui/board-model.ts` reads the family's root context for the title and
workflow stage and its selected tab for activity, condition and evidence.
Workflow stage, activity, condition and evidence provenance stay independent
fields; nothing is inferred from another. `conditionOf` and
`provisionalSelectionNotice` also live there, and the inspector reuses the
notice formatter so its wording and the tooltip's agree. Opening a tooltip
makes no Lody, GitHub, recency or activity request, so it cannot move the
durable cursor, create a pulse or take over bounded enrichment. Synthetic demo
families stay outside every live read.

`BoardFilters` selects only query, activity and archive fields from the board
view state for pure filtering. `ProvisionalRecency` selects the two existing
family recency flags for the shared tooltip and inspector notice. These type
aliases serve the board presentation only and add no persisted state.

Portal content mounts under `document.body`, clear of `.board-scroll` and the
sticky repository column. `side="top"`, `sideOffset` and `collisionPadding`
handle viewport edges, and `board-tooltip.css` bounds width and height with the
`--radix-tooltip-content-available-width` and
`--radix-tooltip-content-available-height` variables while wrapping long
titles. The visual body is `aria-hidden`; the mark's own accessible name
already names the repository, title, stage, activity, condition and evidence, so
`Tooltip.Content` carries only the applicable provisional notice followed by
the inspector hint. Radix exposes that text through the trigger's
`aria-describedby` only while open. No focusable content or raw HTML enters the
tooltip. `z-index: 40` clears the sticky board layers at 1 and 2 and stays
below the focused skip link at 50; `pointer-events` stay enabled so pointer
travel into the tooltip keeps it open, and reduced-motion preferences suppress
the entry animation.

Radix's dismissable layer listens for Escape on the document capture phase and
calls `preventDefault` when it consumes the key. `BoardLayout` therefore
returns early on an already-prevented Escape, so the first press closes only
the tooltip, and a second press closes the inspector and restores focus to the
mark. Do not stop propagation or change focus restoration to achieve this
ordering.

The opt-in Chromium suites share one browser harness.
`tests/browser-session.ts` owns the named `agent-browser` session and its
cleanup, `tests/tooltip-board-server.ts` is the tooltip fixture server,
`tests/fixture-boundaries.ts` provides the board fixture responses and
observation publishing shared by the suites, and
`tests/tooltip-browser-helpers.ts` holds the tooltip driver operations.
`tests/tooltip-pulse-helpers.ts` exposes `pulseBrowserHelpers`, which proves
pulse and task-mark identity across tooltip states. `tests/manual-timers.ts`
provides `installManualTimers`, a scoped manual clock for deterministic timer
assertions. `tests/board-tooltip.browser.test.ts` holds the tooltip cases and
`tests/board-layout.browser.test.ts` the geometry and pulse cases. Exercise
hover through the CLI's real pointer rather than a synthetic event, and assert
`data-state`, portal ancestry, `elementFromPoint` layering and computed colours
instead of trusting a snapshot alone. Run the opt-in suites with the
`ISHIBAN_BROWSER_TESTS=1 bun test` command above. The `isBrowserEnabled` switch
in `tests/native-browser-environment.ts` is read at module load, so a suite
that forgets to guard its lifecycle would launch a browser even when the suites
are meant to skip; keep every hook inside its
`describe.skipIf(!isBrowserEnabled)` body.

## Selected task reveal

`useRevealSelectedMark` receives paired `boardScrollRef` and `markNodesRef`,
the selected family ID, whether the inspector is open, and an injected motion
preference reader. It scrolls only when the selected mark is mounted in the
open inspector's board pane. `board.tsx` owns both refs and passes the scroll
ref through `board-layout.tsx`. `useBoardFamilies` derives task families;
`Board` resolves the selected family before the reveal hook runs.

`measureRevealScrollGeometry` reads the selected mark, sticky `12rem`
repository column and pane client edge, including a reserved vertical scrollbar
gutter. It uses the sticky cell as the left obstruction once that cell reaches
the pane edge. Later banks can move across the pane without limiting the
selected mark's right margin. The pure `computeRevealScrollLeft` aims for a 32
px right margin or a 12 px left margin where space permits. A near-width mark
reduces the left margin so its right edge stays visible. When a later bank's
repository cell pins during a reveal, the target also keeps the selected mark
clear of that cell's final right edge. Movement clamps to the pane's scroll
range. Each `useRevealSelectedMark` instance owns its pending reveal state
through a ref. The scroll applier receives that state explicitly, so one hook
cannot cancel another hook's smooth reveal even when both use the same pane.
`Board` supplies the browser's `prefersReducedMotion` reader; the hook passes
its result to the scroll applier. Tests inject a fixed reader independently of
the global browser API. These state and measurement helpers serve only board
selection reveal. Other scroll controls should use their own state. The unit,
property and opt-in `board-reveal.browser.test.ts` suites cover geometry,
cancellation and motion.

## Inspector navigation and turn diagnostics

`serve` passes the marker's configured workspace selector to the snapshot API
as optional `workspaceSlug` navigation metadata. The inspector accepts a
slug-shaped selector distinct from the opaque workspace ID for HTTPS links;
otherwise it uses Lody's canonical workspace-qualified native session URI. Both
URL formats were checked against the installed CLI and public Lody app router.
IDs are encoded, the origin is fixed, and demo sessions omit the link. Restart
the API after updating this routing metadata.

Ishiban accepts an optional `error` string on a turn projection or turn-finish
envelope. This is a forward-compatible extension, not a claim that the
installed Lody observer emits the field. Failed-turn errors are capped at 4,096
characters in the existing projection JSON and replay payloads. No relational
schema migration is needed. The shared turn encoder takes a typed `Turn` so
snapshot and incremental paths use the same optional-field policy. A restarted
or successful turn does not inherit an earlier error. React renders diagnostics
as text; source/transport errors remain independent collector health evidence.
Older journals and missing error fields remain readable. The current CLI's
observer and visible-history output omit the underlying provider diagnostic;
there is no transcript scraping or additional history polling in the runtime.

## Preference cookies and cached activity

[ADR 003](adrs/adr-0003-interface-state-and-lazy-activity.md) defines the
separation between the journal, browser preferences, and direct activity reads.
The `interface-state` endpoint accepts only bounded, validated
density/presentation updates. itsdangerous signs a msgspec MessagePack
dictionary with a versioned salt; the private key in the state directory
survives API restarts. Snapshot responses restore preferences from that cookie.
The React preference hook owns ordered writes and save status; no
initial-render write or localStorage cache is needed.

The production-app test in `tests/test_interface_state.py` carries an actual
saved cookie into the snapshot endpoint and checks both non-default values.
`tests/board-saved-preferences.test.tsx` checks those values through the
rendered controls, board attributes and selected presentation. These cases
complement the endpoint round-trip and hook tests: removing either snapshot
integration step makes its corresponding regression fail.

`LazyActivity` remains the bounded read-only observation adapter used by the
on-demand activity API and by collector enrichment. API lazy results are
restored from the separate activity sidecar and do not append journal rows.
Collector enrichment passes its private execution fence into the reader's cache
key, then commits verified persisted results through the guarded enrichment
writer. These paths share the reader but retain separate provenance and write
ownership.

Inspector browser requests use query-carried identities:
`/api/v1/session-agent?sessionId=<encoded-id>` and
`/api/v1/session-pull-requests?sessionId=<encoded-id>`. Paged details expose
`/api/v1/session-detail?sessionId=<encoded-id>` with the existing optional
`turnCursor`. The pull-request route is split by method: POST is the explicit
memo-refresh command (seed shared defaults, record uses, run the bounded lookup
and return typed partial/failure state), while GET reads only the session
projection for identity and cursor, then the cached titles and stack facts.
These routes reuse the existing responders and exact session-ID validation,
preserving bounded reads, partial outcomes and legacy path routes. Do not
interpolate opaque IDs into browser URL path segments: dot segments are
normalized even after `encodeURIComponent`. Lody web links retain a selected
tab in the query; if their root path ID, or a native link's selected ID, is a
dot segment, show an unavailable-link notice instead of guessing an external
route. `src/ui/lody-link.ts` is the single canonical destination owner for both
the inspector and middle-click navigation. `resolveLodyLinkTarget` validates a
session, its displayed activity tab and workspace routing metadata;
`resolveFamilyLodyLink` supplies a family's root context and selected member;
and `openLodyThread` is the only place that calls `window.open`, using a blank
target with `noopener,noreferrer`. Keep these helpers scoped to Lody thread
navigation, not general URL rewriting, and reuse them instead of duplicating
path or query construction. Copying the raw CLI identity remains supported.

`src/ui/thread-navigation.ts` owns the pointer gesture contract. A middle
`mousedown` suppresses the browser's autoscroll only when the family has an
openable destination; a middle `auxclick` opens once and never selects. The
mark's `click` handler ignores non-primary buttons, so pointer handling and
keyboard activation retain the ordinary inspector route. Demo sessions,
dot-segment identities and other unavailable destinations report no openable
thread and make no `window.open` call. Empty placeholders are non-interactive
spans outside this contract.

Both singular Lody readers place their options before `--` and pass the exact
session identity as the final operand. This includes option-like identities
such as `-example`; accepting an opaque ID at an HTTP boundary must not turn it
into a CLI option. Query-route tests use `cmd-mox` to check the complete
argument vector, while the activity reader's native-process regression retains
its bounded transport and cleanup coverage.

### Operator diagnostics and the Femtologging boundary

`ishiban/diagnostics.py` is the only module that imports Femtologging
(`femtologging==0.2.0b1`), as decided in
[ADR 014](adrs/adr-0014-femtologging-diagnostics-boundary.md). It owns three
things:

- **Logger acquisition.** Call sites keep their module logger names, such as
  `"ishiban.collector"` or `"ishiban.cached_lody_reads"`, because those names
  are part of the ADR 0011 contract, but they acquire the logger through
  `diagnostics.get_logger(name)` so only the boundary imports Femtologging.
- **Level policy.** Femtologging loggers keep their own level and never inherit
  a parent's, so `configure_levels()` names every governed logger: the
  collector and stale reconciliation summaries at INFO and other diagnostics at
  WARNING. The list is `known_logger_names()`; serve-only loggers and the shared
  `github_pr`/`github_transport` pair are deliberately absent until serve
  adoption, because configuring them for `collect` without `serve` would drop
  their serve-side records.
- **Handler lifecycle.** `install_stderr_handler()` attaches one bounded
  stderr handler to the Femtologging root at the `collect` CLI boundary, never
  on import, and `shut_down()` flushes (bounded to Femtologging's two-second
  deadline) then closes it on every exit path.

Design constraints that must hold:

- Third-party loggers (Uvicorn, Alembic, SQLAlchemy) stay on the standard
  library. The boundary never touches the stdlib root logger or `logging`
  itself.
- Messages are final strings. Femtologging has no `%`-style lazy formatting, so
  call sites build the text with an f-string. Guard expensive context behind
  `isEnabledFor` where it matters.
- The handler queue is bounded (1,024 records). When it fills, Femtologging
  drops the record and counts it on the emitting logger's `get_dropped()`; it
  does not block the caller or the event loop, and its own drop warnings go
  straight to stderr rather than back through the application queue.
- `tests/conftest.py` bridges Femtologging records into pytest's `caplog`
  through `StdlibHandlerAdapter`, and wraps `caplog.at_level` so a narrowed
  level also governs the Femtologging loggers. Tests that read `caplog.records`
  or `caplog.text` directly call `diagnostic_assertions.drain()` first; tests
  that use `assert_warning_contract` need no separate call because it drains.
  This keeps every allowlist, redaction and level assertion unchanged.

### Lookup and recency diagnostic contract

[ADR 0011](adrs/adr-0011-bounded-observability-for-lookups-and-recency.md)
reconciles the PR #9 Observability warning with the accepted local-diagnostic
boundary. Table 1 is the complete warning allowlist: a warning that is not
listed here is not part of the contract. One rejected load emits at most one
warning from each module that owns a boundary. A partial GitHub App batch can
therefore emit one transport timing warning and one PR lookup warning. A failed
native probe and its unavailable retained source can also emit one tracker
transition warning.

| Owning logger                   | Condition                                                                         | Exact message                                                                                                                                                                     |
| ------------------------------- | --------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ishiban.cached_lody_reads`     | Admission rejects a new key; first capacity warning in the interval               | `Lody metadata unavailable category=capacity`                                                                                                                                     |
| `ishiban.cached_lody_reads`     | A later capacity warning reports the rejections suppressed since the previous     | `Lody metadata unavailable category=capacity suppressed=<n>`                                                                                                                      |
| `ishiban.cached_lody_reads`     | A load raises `TimeoutError`                                                      | `Lody metadata unavailable category=deadline`                                                                                                                                     |
| `ishiban.cached_lody_reads`     | A load raises `lody.ProtocolError` or `msgspec.DecodeError`                       | `Lody metadata unavailable category=protocol`                                                                                                                                     |
| `ishiban.cached_lody_reads`     | A load raises `OSError`                                                           | `Lody metadata unavailable category=cli`                                                                                                                                          |
| `ishiban.session_show`          | `session show` returns an `ok` value other than true                              | `Lody metadata unavailable category=negative`                                                                                                                                     |
| `ishiban.session_recency_api`   | A projection read raises `sqlalchemy.exc.OperationalError`                        | `Session recency unavailable category=storage`                                                                                                                                    |
| `ishiban.pull_request_details`  | A GitHub lookup raises `TimeoutError`                                             | `PR titles unavailable category=deadline`                                                                                                                                         |
| `ishiban.pull_request_details`  | A GitHub lookup raises `msgspec.DecodeError` or `ProtocolError`                   | `PR titles unavailable category=protocol`                                                                                                                                         |
| `ishiban.pull_request_details`  | A GitHub lookup raises `OSError`                                                  | `PR titles unavailable category=cli`                                                                                                                                              |
| `ishiban.pull_request_details`  | GitHub App configuration, PEM mode, or token authentication fails                 | `PR titles unavailable category=auth`                                                                                                                                             |
| `ishiban.pull_request_details`  | No active GitHub App installation covers the requested owner                      | `PR titles unavailable category=not_installed`                                                                                                                                    |
| `ishiban.pull_request_details`  | GitHub installation rate limit is exceeded                                        | `PR titles unavailable category=rate_limited`                                                                                                                                     |
| `ishiban.pull_request_details`  | GitHub HTTPS endpoint returns an HTTP or transport failure                        | `PR titles unavailable category=http`                                                                                                                                             |
| `ishiban.pull_request_details`  | The adapter reports a partial result                                              | `PR titles incomplete category=partial`                                                                                                                                           |
| `ishiban.github_pr`             | A GitHub PR batch raises `TimeoutError`                                           | `GitHub PR lookup unavailable category=deadline`                                                                                                                                  |
| `ishiban.github_pr`             | A GitHub PR batch raises `ProtocolError` or `msgspec.DecodeError`                 | `GitHub PR lookup unavailable category=protocol`                                                                                                                                  |
| `ishiban.github_pr`             | A GitHub PR batch raises `OSError`                                                | `GitHub PR lookup unavailable category=cli`                                                                                                                                       |
| `ishiban.github_pr`             | GitHub App configuration, PEM mode, or token authentication fails                 | `GitHub PR lookup unavailable category=auth`                                                                                                                                      |
| `ishiban.github_pr`             | No active GitHub App installation covers the requested owner                      | `GitHub PR lookup unavailable category=not_installed`                                                                                                                             |
| `ishiban.github_pr`             | GitHub installation rate limit is exceeded                                        | `GitHub PR lookup unavailable category=rate_limited`                                                                                                                              |
| `ishiban.github_pr`             | GitHub HTTPS endpoint returns an HTTP or transport failure                        | `GitHub PR lookup unavailable category=http`                                                                                                                                      |
| `ishiban.github_pr`             | The lookup reports a partial result                                               | `GitHub PR lookup incomplete category=partial`                                                                                                                                    |
| `ishiban.github_app_transport`  | A GraphQL batch is incomplete or fails                                            | `operation=github_transport command_class=graphql deadline_class=45s outcome=<partial\|deadline\|protocol\|auth\|not_installed\|rate_limited\|http\|error> elapsed_ms=<0..60000>` |
| `ishiban.collector`             | A primary base ref is classified without a repository default branch              | `PR target default branch unavailable category=fallback`                                                                                                                          |
| `ishiban.collector`             | A shared default-branch read raises `OperationalError`                            | `Shared default branches unavailable category=storage`                                                                                                                            |
| `ishiban.collector`             | A shared default-branch write raises `OperationalError`                           | `Shared default branches not saved category=storage`                                                                                                                              |
| `ishiban.inspector_api`         | A shared default-branch read raises `OperationalError`                            | `PR target defaults unavailable category=storage`                                                                                                                                 |
| `ishiban.background_tasks`      | An automation read fails or its daemon is unavailable                             | `Background probe unavailable source=automation category=<deadline\|protocol\|cli\|unavailable>`                                                                                  |
| `ishiban.background_schedule`   | A schedule read fails                                                             | `Background probe unavailable source=schedule category=<deadline\|protocol\|cli>`                                                                                                 |
| `ishiban.background_schedule`   | A checkpoint or verification is invalidated                                       | `Background schedule checkpoint discarded category=catalogue_changed`, `Background schedule scan reset category=scan_changed`                                                     |
| `ishiban.background_schedule`   | A standalone scan exceeds retained match bounds                                   | `Background schedule scan discarded category=capacity`                                                                                                                            |
| `ishiban.background_state`      | A previously available source becomes unavailable                                 | `Background source unavailable category=<automation\|schedule>`                                                                                                                   |
| `ishiban.live_background_probe` | A bounded sweep has failed or unusable status reads                               | `Native background sweep probes unavailable category=<deadline\|protocol\|cli\|unavailable> count=<1..64>`                                                                        |
| `ishiban.storage.remote_cache`  | Corrupt or schema-mismatched disposable cache file is rebuilt cleanly             | `Remote cache reset category=storage`                                                                                                                                             |
| `ishiban.studio_service`        | Studio GitHub App sync fails with a bounded transport, auth, or storage error     | `Studio GitHub sync unavailable category=deadline\|protocol\|auth\|not_installed\|rate_limited\|http\|storage`                                                                    |
| `ishiban.studio_service`        | Studio Lody catalogue sync fails with a deadline, protocol, CLI, or storage error | `Studio Lody catalogue unavailable category=deadline\|protocol\|cli\|storage`                                                                                                     |

_Table 1: Complete warning allowlist for lookup and recency reads._

Only `suppressed=%d`, bounded native sweep `count=%d`, and the capped GitHub
GraphQL `elapsed_ms=%d` vary. GitHub App batch timing is DEBUG for `ok`, INFO
for `cancelled`, and WARNING for incomplete or failed batches. It is emitted
once at the shared `GitHubAppTransport.read_pr_batch` boundary, so a standalone
read does not double-log. One absolute 45-second deadline covers installation
discovery, token exchange, group reads, retries, and semaphore waits. A later
group that exhausts the deadline leaves earlier valid group data available.
`github_app_batch.py` merges available installation siblings;
`github_app_diagnostics.py` classifies their result and records identity-free
timing. A missing requested alias or pull request counts as partial even when
GraphQL returns no errors. These helpers are internal to the App transport and
are not general HTTP or telemetry APIs. A collector-owned message is built as a
final f-string, for example `LOGGER.warning(f"... suppressed={count}")`,
because Femtologging has no `%`-style lazy formatting; the shared serve-side
loggers still use parameterized logging until serve adoption. Either way a
message carries no argument tuple or string concatenation at the call site. A
zero-exit GraphQL response is still `partial` when any requested repository
alias or PR record is missing; the transport does not need a GraphQL error to
report this timing at WARNING. The lookup separately records its partial-result
category while keeping any returned sibling records. The suppressed value is a
positive integer: the warning that starts a new interval either omits it or
reports the count from the previous interval. No other variable data enters a
message.

A load that produces an allowlisted warning logs once at its owning boundary. A
silent outcome, such as a lazy observation whose envelope has `ok` other than
true, logs nothing. A foreign workspace or session in `session show` and an
invalid history timestamp raise `ProtocolError`; `cached_lody_reads` converts
that to the shared `protocol` category and does not log the identity. The
explicit negative acknowledgement is logged by `session_show` because the
command itself succeeded with an unavailable result. A cached unavailable
result adds no warning and starts no CLI read.

Diagnostics never include `exc_info`, `stack_info`, exception text, session
IDs, workspace IDs, PR URLs, payloads, raw stdout or stderr, or tracebacks.
They do not infer authentication failures from an ambiguous CLI failure; that
distinction is an open rollout question in ADR 0011.

Capacity warnings are limited to one per reader in each 30-second monotonic
interval (`CAPACITY_WARNING_INTERVAL_SECONDS`). The next warning reports the
number of rejections suppressed since the previous one without retaining their
identities. There is no background timer and no close-time flush, so a
suppressed count is reported only when a later warning is admitted. The
interval state is process-local and resets on restart.

The following outcomes are silent by design:

- a positive or negative cache hit;
- a closed reader, which returns no result without starting a child;
- a successful load;
- known, missing or non-unknown activity identities, which produce immediate
  `null` frames without a warning;
- a batch activity member whose sidecar write raises `OperationalError`, which
  becomes `null` without a warning under the accepted ADR 0009 limitation;
- a lazy observation whose envelope has `ok` other than true, a protocol
  version other than 1, a foreign workspace, a non-persisted source, an unknown
  state, an unsupported freshness or invalid turns, which returns `None` and is
  negative-cached; and
- a failed configuration-name read in inspector agent metadata.

Unexpected exceptions, such as a programming `RuntimeError` or `TypeError`, are
not in the allowlist. They propagate to the caller, are not cached and are not
logged as an allowed category. The shared task's done callback removes the
failed task, so a later read retries.

Cancellation is normal control flow, never a warning category. It is therefore
not observable from diagnostics: an absent warning means a success, a cache
hit, a closed reader or a cancellation. Cancelling one waiter does not cancel
the shared load for its siblings. Closing a reader cancels and reaps its owned
loads without a warning.

ADR 0011 Table 3 binds trace ownership for any future instrumentation. The
request span owns the HTTP boundary and each batch member owns its own span.
Projection reads are children of their member or request span. A shared load is
service-owned and must be detached from its first waiter; waiters record links
rather than parenting the load. Subprocess spans carry only command class,
deadline class and outcome category. Cancelled spans end as cancelled, not as
errors. Partial results keep member spans independent. The collector and API
are separate trace roots because no trace context crosses the SQLite journal
boundary. The current `singleflight_task` inherits its creator's `contextvars`
through `asyncio.create_task`, so future instrumentation must detach it
explicitly.

`JournalWriter.health` persists `lastError` into the journal and public
projection, capped at 500 characters, so it is a durable diagnostic surface
rather than a private log. Collector `ProtocolError` messages are fixed by
construction and may flow into health. A new `ProtocolError` whose message
could embed source data, an identity or a payload must be mapped to a fixed
message before the health write; exception text from other error types never
becomes `lastError`.

`tests/diagnostic_assertions.py` encodes Table 1 and the redaction rules. A new
warning requires the warning site, this table and the helper to change in the
same commit.

Inspector agent metadata uses a separate bounded reader and 128-entry TTL
cache. The only exported fields are agent type, configuration ID and
configuration name; configuration commands never use `--show-secrets`. The copy
control uses the Lody projection's session ID directly, not `acpSessionId`.
Clipboard failures are reported accessibly. Missing PR names are fetched only
for the selected session and cached separately; this includes terminal PRs and
cannot change workflow classification. Inspector stack facts share the existing
bounded GitHub lookup and TTL cache, even when all associated PRs already have
titles. The collector consumes the same adapter facts through domain
`PullRequestStackFacts` and persists only the derived primary-PR target
provenance, not the stack facts themselves. The shared URL admission helper
retains the first five distinct canonical PR URLs in source order and is local
to inspector reads. The POST refresh returns its typed partial/failure state;
the GET title response retains its title map and adds nullable base/head
branch, fork and merge-time facts plus the session revision. The Effect
boundary validates workspace, session and revision before using them. The
inspector title hook shares one request and identity check between its POST
refresh and GET read, scoped to that one route; other inspector routes keep
their own typed response contracts. No stack facts enter the journal or browser
preferences.

`src/ui/pr-stack-order.ts` selects known graph tips: a same-repository,
non-fork base/head branch match identifies a prerequisite. Tips use active,
merged, then closed/unknown lifecycle priority, chronological merge time and a
stable URL tie-break. Repository identity ignores owner/name casing while
branch matching and original URL keys remain exact. A cycle without tips uses
that same fallback. GitHub can retarget dependent branches after prerequisites
merge, so lifecycle priority is a fallback rather than proof of dependency. The
inspector prefers the session's persisted `primaryPrUrl` while that PR remains
associated, then falls back to the stack-top selector. `primaryPullRequest` in
the same module is the one implementation of that choice: the inspector passes
the stack facts it has read, and the board tooltip passes none, so both name
the same PR whenever they can. Selection precedes title lookup, preventing a
late prerequisite title from replacing the chosen PR. The exact title becomes
the linked heading, followed on its line by the grey PR number, with the
session title below it. `pullRequestNumber` parses PR numbers from URLs for the
heading, the PR list and the tooltip. `src/ui/inspector-pull-requests.tsx`
renders the inspector heading and PR list. The selector's local
`hasLocalStackFacts` predicate narrows both PRs' facts to an explicit non-fork
observation before either branch identity is used. It belongs only to stack
selection; unknown or missing fork evidence cannot prove a dependency.

The shared bounded JSON-object reader belongs only to read-only CLI adapters.
Catalogue, activity and metadata readers supply their own limits and perform
their own typed decoding. It closes stdin, detects a complete root object once,
and reaps the child without waiting indefinitely for transport EOF.

Lazy activity is retained through metadata and persisted-source unknown
updates, reconnect snapshots and full reloads. Incoming metadata and event
cursors still advance. [ADR 004](adrs/adr-0004-persist-on-demand-activity.md)
defines the persistent cache and execution-watermark precedence. Direct lazy
results still suppress their own pulses.

`storage.activity_cache.ActivityCache` owns only derived runtime observations
in the journal's `.activity.sqlite3` sidecar. `Store.snapshot`, `Store.detail`
and `Store.events` remain raw readers. `Store.activity_snapshot` and
`Store.restore_activity` prepare API views; `Store.remember_activity` checks an
execution watermark before rebasing and caching and returns a freshly checked
view. API replay decorates its own copies, preserving the stored event and its
cursor. The sidecar uses SQLAlchemy and bounded upserts without a journal
migration. Sidecar creation uses SQL-level `IF NOT EXISTS` and bounded
asynchronous retries for SQLite busy/locked errors during initial WAL setup,
allowing the API and collector to start concurrently. Other startup failures
propagate immediately. Generated cache-ordering tests vary execution watermarks
and Unicode metadata to check invalidation, metadata preservation and
projection immutability.

The cache and journal retain separate initialization guards because they own
different engines. Their short guards, explicit envelope fixtures and
independent cache-ordering/eligibility assertions are reviewed duplication
exceptions. Browser reconnect tests share a parametrized metadata/persisted
case while keeping newer-execution and workspace-reset assertions separate.

Configuration reads may opt into the installed CLI's known Remote Streams
transport chatter. The shared reader discards only that recognized prelude and
uses the exact root-object boundary; other readers retain strict whole-buffer
JSON decoding. Unknown prelude text is rejected. Raw transport text and
configuration environment values are not retained in the metadata cache.

Skylos does not propagate reachability from the interface-state Falcon handlers
through the injected signer or their body/mapping helpers. Four exact qualified
symbols are recorded as runtime entry points, with their actual callers in the
configuration reasons; no name-wide whitelist is used. API tests exercise these
paths through real Falcon requests. Shared reader fixture option types in
`tests/lody_reader_fixtures.py` belong only to the activity and agent reader
tests; they are not application data contracts.

`tests/lody_process_support.py` shares executable-script creation and call-log
reading between those two reader suites. Each suite retains its own protocol
fixtures and assertions. Its native-child tracker is limited to lifecycle
tests: it observes handles from the real adapter for one fake executable and
reaps leftovers if a test assertion fails. Catalogue and collector tests assert
termination and reaping before that fallback cleanup; a child that ignores
SIGTERM exercises the adapter's real SIGKILL deadline. These tests require a
dedicated child rather than an ordinary command-response mock.
`tests/deferred.ts` supplies controlled asynchronous completion for
browser-hook tests without production timing delays.
`tests/documentation_examples.py` loads marked fences from the published users'
guide for integration and behaviour-driven tests. It enforces this guide's
strict marker/fence contract, not general Markdown rendering. External setup
tools are mocked; collect and serve use the real parser with isolated runtime
edges. A Make dry-run checks the Act environment flag without running Act.
`tests/interface-state.type-test.ts` supplies compile-only assertions for the
supported preference type boundary; it is never executed. Density and
presentation are the only persisted preference keys, and the public
`InterfaceStateControls` callbacks are the supported type boundary. The fixture
accepts all five densities and all three presentations, rejects cross-field,
unsupported and arbitrary-string values with one `@ts-expect-error` directive
per call, rebuilds an `InterfaceState` from the callback parameter types, and
rejects fresh persisted-state literals with a presentation stored as a density,
a density stored as a presentation, a missing key or an unknown key. The generic
`commitPreference` key/value constraint stays private on purpose: production
callers pass literal keys through the two public wrappers, so the fixture
checks the callback and schema types rather than the helper's generic
signature, without widening the application API. A union key could pair a
density with a presentation in principle, but no caller supplies one and the
server validates the payload at runtime. PR-title identity tests wait for JSON
consumption and a task tick before asserting that foreign workspace or session
results are ignored; a matching identity remains the positive control. The
turn-transition property checks 100 generated histories of at most 30 events
across four identities, comparing every prefix against an independent
last-operation model. These checks also retain session/PR context and input
immutability. The family-graph property uses an independent
transitive-reachability model for roots and exact membership, including absent
parents, cycles and paths into cycles. Its generated graphs have one to nine
nodes; explicit controls cover the edge shapes. The collector family property in
`tests/test_enrichment_candidates.py` independently checks that reversing
catalogue order preserves family grouping, and that selected families have at
least two members. The CLI lock contention test holds real ownership, proves
rejection before source reads or journal creation, and then proves acquisition
after release. Ordinary Lody responses use the installed command fixture. The
bounded-frame property exercises finite UTF-8 chunk partitions and malformed
siblings, complementing the named limit tests without claiming a formal proof.
The recency-packing property drives the real browser hook with distinct
eligible Unicode IDs, including JSON escaping and length boundaries. It checks
exact membership, count and encoded-byte limits over 50 generated cases and
three fixed controls, retaining per-case cleanup and deadlines.
`availableRecencyResponse` in `tests/family-browser-fixture.ts` supplies strict
available-member frames for the transport and packing suites, using current
workspace and execution watermarks. Tests with different per-member history
retain their own response fixtures.

`tests/controlled-event-source.ts` owns the browser EventSource substitute for
live-connection tests. Transport recovery and source-event validation reuse its
replay URL, ready state, close count and scoped global installation; it does
not implement journal replay or validate event payloads. Tests call the public
`liveConnection` and assert applied evidence or snapshot recovery. Family
timestamp tests construct numeric instants independently and encode
offset/fraction variants, so their ordering oracle does not reuse the
production timestamp parser. These finite generated checks complement the
separate graph-reachability oracle.

`tests/bun_test_capture.py` owns the bounded Bun child lifecycle shared by the
recency, inspector-request and observed-timestamp cross-runtime contracts. It
limits merged child output and a private POSIX FIFO to one MiB each while the
child runs, preserves the 20-second timeout, and kills and reaps incomplete
children. `tests/capture-writer.ts` writes these private contract payloads with
an explicit byte-offset loop: Bun 1.4.3's `Bun.write` duplicated bytes under
FIFO backpressure. Real-child tests exercise both size limits, cleanup and
patterned multibyte payloads through a small pipe. Callers retain their own
input fixtures and semantic assertions; these helpers serve cross-runtime test
capture, not application subprocesses. See the
[capture debugging record](debugging/debugging-plan-2026-11-11-multibyte-capture.md)
for the bounded counterexample and transport comparison.

[ADR 005](adrs/adr-0005-batched-activity-and-update-cues.md) records the legacy
bounded activity transport and quiet update-cue rules. The activity endpoint
accepts at most eight IDs in an 8,192-byte body and emits independent NDJSON
results; each encoded frame, including its newline, is limited to 1,048,576
UTF-8 bytes. An oversized result has a typed `response_too_large` marker, while
an identity that cannot fit its marker is rejected with HTTP 413 before
streaming. The single-session query route
`GET /api/v1/session-activity?sessionId=<encoded-id>&includeKnown=true`
supports opaque IDs and returns current known evidence without another Lody
read. These activity and recency routes remain bounded on-demand interfaces;
the board receives proactive enrichment from the collector over SSE.

The recency endpoint accepts up to eight session IDs in an 8,192-byte UTF-8
JSON body and returns independent NDJSON outcomes. Successful empty history is
`latestHistoryAt: null`; unavailable reads have a distinct outcome. Each result
is bound to workspace, session ID and `lastActivityEventId`. Both endpoints
validate members independently so one unavailable result does not discard valid
siblings. `ishiban.bounded_batch` shares only bounded request-body decoding,
frame preflight and waiter cleanup; response schemas and member error semantics
remain endpoint-specific.

## Session family projection

[ADR 007](adrs/adr-0007-session-tab-families.md) defines logical grouping by
`parentSessionId`. `src/session-families.ts` derives `rootId`, stable root
context, selected activity member, and the unmodified session members. It is a
presentation model; do not rewrite API projections, journal identities, or
activity-cache keys to use the family root. The board uses root context and
selection while preserving each tab's actual session identity. Root journal
updates map to the family pulse; recency-only selection changes remain quiet.
`recencyFactsFromSnapshot` in `src/session-families.ts` derives `RecencyFact`
values from persisted session projections. The pure `src/recency-facts.ts`
helpers keep current confirmation separate from retained last-known history;
they do not issue requests or own a cache. A child whose root disappears
remains available as a family rooted at the surviving present-record chain.

A stored selected tab ID is also an alias for its current family. Resolve the
alias after containment enrichment and derive the root used by marks and focus
restoration; do not reset selection just because a catalogue parent link
arrives after the observer's standalone record.

`ishiban.session_show.SessionShowReader` owns shared session-show subprocesses
for inspector agent metadata and family recency. It verifies workspace and
session identity, keys work by actual session ID and execution watermark,
limits the service to two CLI children, caches successes for 300 seconds and
failures for 30 seconds, and bounds the queue-inclusive operation to 45
seconds. Shutdown cancels and reaps outstanding reads. Agent configuration
display-name lookup remains inspector-triggered. This cache is process-local;
durable activity facts continue to belong to the separate activity sidecar. The
CLI argument vector places options before `--` and preserves the exact session
ID after it. A successful show envelope must explicitly supply
`latestHistoryAt`; null confirms empty history, while an omitted field makes
the read unavailable.

Collector callers package stored message time, private execution fence and
message-evidence revision in `ShowReadEvidence`. Inspector callers omit it.

`ishiban.activity_enrichment.CollectorEnricher` wires enrichment into the
collector lifecycle. `EnrichmentCandidatePager` in
`ishiban.enrichment_selection` selects typed candidates from stored projections
and rotates pages capped at 64 candidates per kind.
`ishiban.enrichment_readers` adapts injected and owned Lody readers to explicit
fence and message-evidence ports for each sweep. Its `OwnedReaders` alias names
the activity and show reader pair shared only by this enrichment lifecycle.
`EnrichmentSweepExecutor` in `ishiban.enrichment_sweep` owns reader lifetimes
and guarded quiet commits. Its private `_CountedWorker` binds one candidate
processor and counts its quiet commits in this executor only.
`run_bounded_workers` limits enrichment tasks to two at once; the four-slot
Lody semaphore is shared with the collector's other probes. Status decoding
returns `StatusFacts` only for a successful response matching the requested
session. `classify_confirmed_idle` is pure policy: only persisted idle without
an active turn confirms idle. An unavailable status leaves contradictory
activity unknown for a later sweep. The CLI adapter keeps the opaque session ID
after `--`, so leading-dash IDs are values rather than options, and uses the
bounded JSON reader's byte and deadline limits.

`typed_enrichment_projections` is the adapter from untrusted stored projection
mappings into selector inputs. Keep `enrichment_candidates` pure: it owns
eligibility, ordering and contradiction policy; `enrichment_families` resolves
present catalogue parent links deterministically and handles cycles. The
selectors do not access storage, subprocesses, or clocks. Storage writers own
transactional fences and quiet journal commits. The Hypothesis family-order
property checks order independence and excludes singleton families.
`tests/test_enrichment_candidates.py` also checks that rotating selectors
eventually visit every eligible candidate and that the worker pool never
exceeds its concurrency cap. The Hypothesis state machine in
`tests/test_collector_enrichment_fences.py` changes message evidence, unknown
turns, executions and generations around captured activity and show reads; an
obsolete write must leave the projection and journal cursor unchanged.

Collector enrichment passes the private execution fence into its owned
`LazyActivity` cache key. It also keys owned `SessionShowReader` reads by that
fence and the stored message-evidence revision. The revision changes on each
stored `lastMessageAt` transition, including null-to-time-to-null, and the
recency writer checks it within the guarded transaction. These private keys
prevent a long-lived cache from replaying a result rejected in an earlier
sweep. They do not change the public activity watermark, the bounded cache
policy, or the two-argument interface of injected test readers. See
[ADR 0014](adrs/adr-0014-collector-enrichment-and-sse.md) for the decision.

`ishiban.bounded_batch` shares only the activity and recency endpoints' bounded
request-body decoding, frame preflight, and independent waiter start and reap.
Each endpoint still owns its response frame, member error semantics, and final
size check. Session-show subprocess ownership remains with `SessionShowReader`.

The browser no longer owns unknown-activity or family-recency request queues.
Those reads belong to the collector and are journalled; the legacy activity and
recency HTTP routes remain bounded on-demand interfaces. See
[ADR 0014](adrs/adr-0014-collector-enrichment-and-sse.md).

The dead-code configuration records the batch handler's exact bounded decoders
and msgspec request type as runtime entry points; Falcon dispatch is not
propagated by Skylos.

Collector enrichment reaches `EnrichmentSweepExecutor._run_sweep` through
`CollectorEnricher._executor`. The sweep gives its counted activity and recency
workers to `run_bounded_workers`, and `LazyActivity` gives its clock and loader
to `CachedLodyReads`. Skylos does not follow these factory and callback edges,
so the exact live symbols are registered as entry points with their callers in
`pyproject.toml`. The configuration does not accept other symbols by name.

The batch decoder and preference endpoint share
`request_body.read_bounded_body`, which accumulates HTTP bodies only. Each
caller supplies its own byte limit and diagnostic and owns JSON decoding. This
helper is restricted to bounded JSON API requests; CLI transport ownership
remains separate. Semantic cue comparison stays separate from animation
mutation, with a single unchanged-object fast path before comparison.
Queue-bound tests share their fake-service setup; browser batch tests share
controlled board setup. Batch API tests reuse session seeding and cache setup
from `tests/batch_activity_support.py` and retain independent assertions.

Command-response fixtures use the dev-only `cmd-mox` 0.2.0 dependency and the
plugin registered in `tests/conftest.py`. The exact `pytest_plugins` runtime
entry-point name joins `pytestmark` in the Vulture configuration. Prefer its
`cmd_mox` fixture for ordinary CLI outcomes and assert the recorded arguments
and invocation count. The fixture owns replay, verification and cleanup; do not
duplicate those lifecycle calls. Dynamic responses use a command spy with an
`Invocation` to `Response` handler. The batch ASGI test still launches real
shim subprocesses, without writing a private executable or parsing call logs.
Keep dedicated real process fixtures for tests of transport chunking, delayed
EOF, timeout and cancellation behaviour that command-response mocks do not
model.

Code-health cleanup separates the CLI reader into bounded raw chunks, the
optional recognized transport prelude, and `CatalogueFramer` completion.
`ishiban/commands.py` runs every external command through Cuprum. Each call
enters a scope holding only `ISHIBAN_CATALOGUE` and binds the logical program
to the caller's executable, so a test fixture path exercises the same path
production uses. A bounded JSON read uses `live_bytes`: Cuprum's
`start_bytes()` live byte streams, drained stderr, and a three-second
`cancel_grace` before SIGKILL. Leaving the block terminates and reaps the child
even when it would have lingered. `read_json_value` takes `JsonReadOptions`
(byte cap, deadline, transport prelude and root-array allowance);
`read_json_object` is its object-only specialization, so both share one framing
and one `stream_failure_guard` translation of a live stream failure into
`ProtocolError`. Cuprum reports teardown through its structured `observe()`
events, so this repository reads the real child's exit signal rather than
patching Cuprum internals. Cancellation waits for that teardown before
propagating; Cuprum keeps the caller's `CancelledError` unchanged and reports a
cleanup failure as a `teardown_error` event rather than as the cancellation's
cause. Generic task cancellation continues to use `task_ownership`; it does not
supply process termination or pipe-error handling. The two test harnesses that
deliberately start a raw `asyncio` child (the user-guide command runner and the
Bun FIFO capture) keep a test-only teardown in
`tests/merged_output_process.py`. Protocol validation uses ordered
feature-local rules so first-error selection stays stable across decoding and
evidence checks.

`storage.activity_projection` owns pure cached-runtime validation and overlay;
`storage.activity_cache` retains SQLite lifecycle and transaction ownership.
The pure helpers are confined to this derived-runtime feature.

Idle SSE heartbeat tests drive the real event-tail generator against a private
store. Their bounded poll-wait driver belongs only to the stream test fixture;
it substitutes the API module's local asyncio dependency while leaving the
shared scheduler unchanged. It yields through the event loop and verifies wire
comments, cursor stability and activity reset without adding a runtime clock
interface.

The batch API partitions current projections once before cache restoration and
pending observations. The PR-title lookup owns its timeout and cancellation;
inspector PR rows and session facts remain presentational. These helpers are
scoped to their existing features and preserve journal and browser contracts.

`PullRequestTitles` accepts optional `clock` and `lookup` dependencies for
deterministic cache and adapter tests. Omitted dependencies resolve at
construction to the monotonic clock and existing read-only GitHub adapter.
`refresh` is the explicit command that performs the bounded lookup, writes the
memos and returns `TitleRefresh`; `read` and `stack_for` are read-only queries
that never perform I/O, prune or change recency. The default-branch memo is a
separate `InspectorDefaults` wrapper with seed, record-use, remember and get
operations; `PullRequestTitles` exposes only the purpose-shaped
`default_branch` lookup. The lookup deadline, positive and negative TTLs,
partial-result diagnostics and successful sibling results remain owned by this
reader. These Python dependencies are not new CLI or browser settings.

`resolve_activity` takes frozen `ActivityResolutionOptions` for known-result
retrieval and an optional `clock_ns` callback. The callback returns epoch
nanoseconds, floored to integer milliseconds only after a valid activity read.
Omitting it retains the call-time system wall clock, separate from the reader's
monotonic TTL clock. The record keeps these per-resolution choices together
within the function's argument bound; it belongs only to the shared single and
batch activity resolver and is not a serialized request or general clock API.
HTTP fields, journal ownership and cache expiry remain unchanged.

### Coverage instrumentation

PR and main coverage use `.github/coverage-constraints.txt` for the action's
separate dependency installation. The verified pytest 9.1.0/SlipCover 1.1.0
combination avoids the unsupported pytest assertion-cache hook. Coverage runs
serially because the current xdist instrumentation misses dynamically loaded
Alembic migration hits; normal unit tests retain their parallel execution. The
known instrumentation-activation warning is an error in coverage lanes. Revisit
the pytest pin when upstream compatibility and serial/xdist migration checks
both pass; the investigation is recorded in
[the PR discussion](https://github.com/leynos/ishiban/pull/9#issuecomment-6771868675).

Both coverage lanes provision Bun 1.4.x and the locked JavaScript dependencies
before generating coverage. The Python contract suites launch real `bun test`
processes for native Bun capture and browser-to-ASGI boundaries, so a coverage
environment without Bun fails those tests rather than skipping them. The main
publisher uses the same pinned setup-bun reference and Bun version as `ci.yml`,
then runs `make install-js` before the coverage action; neither step is
conditional.

The user authorizes a one-time reset of the historical cached Python baseline
to zero during this delivery. This preserves measurement scope and the
one-percentage-point ratchet tolerance. The next successful main publisher
establishes a new measured baseline; future scope or tool changes still need
comparable measurements or an explicit baseline policy decision.

The main coverage job runs only when `github.ref` is `refs/heads/main`,
including manual dispatch after a token-authored automerge. It forces the
shared action to publish the measured baseline on that manual path; the
pull-request lane never publishes a baseline. A manual dispatch from another
ref is skipped by the job guard. The next authorized main update must verify
that the publisher actually saves the measured baseline instead of
bootstrapping zero again. An unexpected cache miss still uses the authorized
zero bootstrap, so it is not evidence that measured publication succeeded.

A coverage artefact uploaded after a failed suite does not prove a baseline
save. `actions/cache/save` logs a warning instead of failing when its upload
breaks, and the publisher derives `ratchet-cache.save=saved` and
`baseline save: saved` from the step outcome. Require the cache action's
`Cache saved with key:` confirmation, or a read-only `gh cache list` match for
the run's `ratchet-baseline-*` key, as evidence that the baseline was written;
the derived status messages alone are insufficient. When the saved value
matches the restored baseline, the save records that baseline rather than a
fresh measurement.

`cache_entries.peek_cache_entry` is the read-only lookup that returns a live
entry without touching LRU order or deleting an expired entry; the explicit
refresh command still uses `fresh_cache_entry` to touch and prune.

`cache_entries.fresh_cache_entry` shares only monotonic expiry and LRU touch
behaviour between activity and PR-title lookups. Each adapter retains its own
keys, entry payloads, clocks, positive/negative TTLs, capacity and async work.
A cached unavailable payload remains distinct from a missing or expired entry;
this helper is not a shared service lifecycle or persistence abstraction.

`SessionHistoryResource` owns its eight-entry, fifteen-second visible-history
cache. Its timer callback retains only the selection key and expiry, never
message text. Refresh and LRU eviction cancel displaced timers. The resource
tracks only the two concurrent load tokens allowed by its semaphore and lets
the newest read for a key populate the cache. The worker queries retained turn
rows for at most 250 explicit visible `author.turnId` values, scoped to the
selected workspace, session and board revision. It checks the revision after
the query. A two-mebibyte UTF-8 budget bounds the combined requested IDs. The
reader returns public facts and sorted IDs that cannot be resolved uniquely; an
exceeded byte or row limit suppresses all requested IDs. The browser rejects
these IDs before considering even current public turn facts, then matches
remaining rows by exact user or assistant turn ID. It never infers outcomes
from message text. This query serves only the selected session viewer and does
not mutate the journal. `storage.turn_fields.encode_turn_fields` is the shared
public-fact encoder for current projections and retained history. The retained
reader validates the JavaScript-safe duration and stored string error before
calling it; the encoder bounds failed errors and preserves an empty stored
error for retained history only. This storage module is reused only by the
projection writer and retained-history reader; it performs no database access.
`storage.turn_evidence.StoreTurnEvidence` is the read-only handle for these
exact-ID lookups. `Store` attaches it as `store.turn_evidence`, as it does
`store.enrichment`, so the history reader has its own boundary without adding a
public method to `Store`. Its `read` method checks initialization and opens one
read transaction per lookup; reuse it only for the session history reader.

Python Syrupy snapshots use `.ambr`; Bun snapshots use `.snap`. Pytest ignores
the Bun extension during unused-snapshot discovery, while both runners retain
their own snapshot assertions and unused Python snapshot checks.

`detail_pagination` owns only the versioned, bounded continuation encoding and
identity validation for session-turn pages. Version 2 hashes a structured
workspace/session pair and carries an event ID plus rank within that event's
turn group, so token size ignores identifier length. `storage.reader` counts
that rank under the same SQLite transaction and collation used by the ordered
100-turn page. Continuing scans from the event ID and skips the rank, which can
shift under concurrent writes; version 1 tokens require a first-page restart.
`Store.detail` owns its read transaction, and the Falcon route maps malformed
cursors to HTTP 400. The cursor is a position in current materialized state,
not a replay cursor or frozen snapshot.

`public_projection.public_session` is the sole transport copy boundary for
active-turn previews. It runs after activity sidecar overlays in snapshot,
detail, SSE, and single and batch activity responses. It selects a stable
100-turn preview and derives exact count, truncation, and a full-set digest
from user turn identity, state, and error. Stored projections and sidecar cache
entries stay complete. This response bound does not limit private JSON, SQL
decode work, process memory, or individual field byte length. See
[ADR 006](adrs/adr-0006-public-turn-previews-and-cursors.md) for the trade-off
and reuse scope.

`tests/board-fixtures.unknownRuntime` supplies only the shared unknown activity
fields for board pulse and client retention tests. Each test keeps its own
collector metadata, revision transitions, and assertions. It is not a general
session or catalogue fixture.

## Roadmap collection

[ADR 0017](adrs/adr-0017-collector-roadmaps.md) describes the shared cache. The
CLI owns one `roadmap_worker` context outside the Lody reconnect loop.
`cli_directories.py` shares the directory flags and current-directory lookup
between the two commands. Studio discovery uses the same configuration and
workspace as the collector. The worker closes its own discovery service before
the CLI releases the borrowed GitHub transport.

Keep `roadmap_collection.py` and `roadmap_resolution.py` independent of
database, process, HTTP and clock implementations. The former owns the
`ChangeFeed` and publisher contracts. The latter binds head, text and rendering
callbacks and the `Publications` port. These contracts serve only linked
roadmaps. Test event acknowledgement and revision selection with in-memory
ports. Use `tests/test_collector_roadmaps.py` for adapter and lifecycle
coverage and `tests/features/roadmap_collection.feature` for delivery before
the first page read.

## Roadmap template compatibility

The [prompt bank decision](adrs/adr-0016-roadmap-prompt-bank.md) covers local
storage. Use the same Markdown outline for source excerpts in the structured
ledger and fallback. The Mapsplice export supplies the selected anchor. The
outline retains numbered ancestor introductions and the selected block only.
The structured draft uses the export's own task prerequisites even when the
source excerpt contains a nested detail's requirements. The Markdown fallback
recognizes task-owned inline and hard-wrapped `Requires` clauses, including
phase anchors, while excluding nested details, code, link destinations, HTML
tags and section references. It keeps the original source lines in the prompt.
For Mapsplice v4, keep linked repository matching and cancellable reads in
`src/ui/gist/revisions.tsx`. Use `external.ts` for section and range expansion
in both views. The source index supplies ordered tasks and section groups. For
example, an upstream step `6.1` expands only within the chosen upstream commit.
Exercise both views with `tests/gist-revisions.test.tsx`.

The fallback is a conservative outline; Mapsplice validates full roadmap syntax
when its export is available. `roadmap-requirements.ts` is scoped to this
outline and shares fence classification between task selection and its
single-pass prerequisite scan. The browser sends these as data to the local
worker. Fallback draft memory is keyed by workspace, presentation mode,
repository, roadmap path and source blob. Within that blob, the task's source
position is the draft key, so duplicate numbered anchors do not share edits. An
outline with no numbered tasks has no draft. This memory is local to the
mounted Roadmap page and is separate from the structured ledger's anchor-keyed
drafts.

`src/ui/gist/model.ts` indexes numbered structural details alongside phase,
step and task anchors. A detail's checkbox is its own completion evidence;
phase and step completion still rolls up counted tasks only. `views.tsx` lays
out all tasks and structural anchors that participate in a dependency with a
bounded topological pass. Unknown prerequisites have no edge. Cyclic members
remain in the first column, with source order preserved within each layer. A
self-reference loops through the 24-pixel right margin with two endpoints on
its box edge, so the box does not conceal the dependency. The layout is
presentation-only and does not change the Mapsplice export or task status
policy. Edge styling reads `index.complete` for each prerequisite, and
selected-node emphasis comes from the same `Controls.selected` value as the
ledger. The layout helpers serve only this graph view. Roadmap browser unit
tests share `tests/gist-roadmap-fixtures.ts` to decode small task sets through
the production Effect schema. This fixture serves graph and branch-link tests
with a single phase and step.

The same model indexes current Mapsplice task numbers for session
cross-linking. Structural anchors are excluded from branch and title matches.
Its branch-prefix matcher checks at most the 120-character generated branch and
chooses the longest exact indexed anchor. It does not search arbitrary branch
substrings. The existing dotted-token matcher still handles session and PR
titles. `IssueStudio` supplies repository-scoped sessions before `Roadmap` calls
`links`. Keep this helper local to the ledger. Prompt generation uses the
worker's own deterministic branch rule.

The worker merges YAML header fields and an optional `defaults` mapping, then
applies project settings. A missing document override inherits `references`. An
explicit empty list clears it. The renderer supplies `project`, `project_name`,
`task`, `branch`, `sections`, `phase`, `step`, `roadmap` and `roadmap_excerpt`.
The original vault filters are `code`, `prefix`, `suffix`, `sentence_join`,
`shq` and `slugify`. Jinja also supplies `default`. Keep templates free of
includes, calls and nested loops. Use `tests/test_roadmap_prompts.py` and
`tests/roadmap-bank.test.tsx` when changing the contract. The sandbox's loop
and test checks stay local to `roadmap_render.py`; the browser's wrapped-title
parser stays local to the Markdown fallback. Their helpers preserve these two
validation boundaries and are not shared parsers.

### Browser behaviour scenarios

Run `bun test tests/roadmap.features.test.ts` to exercise Studio in Happy DOM.
The Bun test entry point registers `@aboviq/bun-test-cucumber` for browser
features under `features/`. Keep the Python scenarios in `tests/features/`. The
roadmap steps mount Studio and record HTTP requests so that adding linked
projects cannot silently reintroduce browser collection.

Run `make install-js` before invoking the Python roadmap behaviour test
directly. Simulacat starts a loopback Git history fixture from Simulacat Core.
The scenario supplies repository paths and revisions, substitutes installation
authentication and the exporter, and drives the application's REST and GraphQL
transport over HTTP. The collector closes the transport before the first page
read. Keep application-specific expectations in the scenario.

The pull-request and Issue Studio behaviour tests use the same Simulacat
launcher with an Ishiban-owned script, `tests/github-app-scenario.ts`.
`tests/simulated_github.py` owns its lifetime and supplies the test key and
installation data. The script uses GraphQL to inspect repository aliases,
records only installation IDs and owner names, and can simulate a rate limit
after a cache has warmed. Ordinary transport unit tests keep their in-process
fixtures.

The roadmap menu shares the ledger's session matching and Lody link resolver.
Use the Bun roadmap scenarios for fragment, filter, clipboard and menu
behaviour. The React test harness uses the explicit cleanup entry point so a
scenario can retain the mounted page between steps. The Python ExecPlan
scenario uses the local Simulacat GitHub App script to check branch priority,
fallback and numeric boundaries. The picker projection in `roadmap_summary.py`
is specific to the repository list. It never publishes source state or requests
another repository.
