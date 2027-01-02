# Developer guide

This guide explains the contributor workflow for the Ishiban proof of concept.

## Policy dependencies

[ADR 0018](adrs/adr-0018-observation-and-board-boundaries.md) assigns policy
and adapter responsibilities. The import tests inspect direct syntax in policy,
identity, observation, family and recency modules. Extend their allowlists only
after reviewing the dependency direction. These checks do not detect arbitrary
runtime effects. Keep their helpers local to the tests. The Python import
allowlist permits only `dataclasses` and `typing` in `refresh_policy` and only
`dataclasses` in `workspace_identity`.

Backend and browser navigation policies pair a root and tab only when both
allow opening and share a provider, route type and workspace. The browser
rechecks this after grouping sessions from separate frames.

`tests/policy-imports.test.ts` permits contract types throughout the checked
browser policies. Families can import `historyTimestamp` and `RecencyFact`.
Cues can read the owning source with `sourceFor` and board transitions can
apply a supplied receipt time with `withReceipt`. Keep source health,
navigation and recency facts independent of other runtime modules.

The same test covers the roadmap calculations in `src/ui/gist/`: `model.ts`,
`external.ts` and `unlocks.ts`. They can import types from the contracts and
`format.ts`. Decode an export in `format.ts` and read Demo data from
`samples.ts` before calling them. `src/unlock-policy.ts` imports nothing, and
only `unlocks.ts` among these modules may call it. The test also rejects
browser globals such as `fetch` and `localStorage`, which need no import.

Run `make architecture` to check the Python package with
[Hecate](https://github.com/leynos/hecate) and exercise the rules on small
packages. The `make lint` target runs the same check locally and in continuous
integration (CI). The Makefile pins the checker to a Git commit. The tool
runner warms its cache before the offline policy tests. The application does
not depend on Hecate.

Edit [architecture.toml](../architecture.toml) when introducing a module or
changing a dependency. Assign a new top-level module to the narrowest group
that owns its responsibility. A dotted prefix includes its descendants. For
example, the storage package covers its migration modules. An unclassified
module fails even if it contains no imports. Keep the explicit top-level
prefixes so that this check remains effective.

For a forbidden edge, find the importer and line in the `HEC001` diagnostic.
Move the dependency to an adapter or pass the required facts through a port.
For example, a workflow rule can accept a pull request fact without importing
the GitHub client. Add a negative case to `tests/test_architecture_gate.py`
when narrowing a boundary.

The `retry` group cannot import `collector_health`. Supply a callback when a
failed refresh needs to publish a warning. The health adapter can invoke the
retry helper but cannot construct collector wiring.

Board health and navigation policies cannot import presentation adapters. The
`links` group supplies the native link check at composition and formats export
URLs. Board queries cannot import it, read adapters or projections. The
presentation adapter can use queries and projections without storage. Only the
activity resolver needs read results to reconcile sidecar evidence. Exports
receive public projections from the API and cannot call board queries.

[ADR 0021](adrs/adr-0021-studio-dependency-boundaries.md) lists the Studio
groups. Put a rule over plain values in the matching facts group, such as
`roadmap_facts`. Decode a provider response in `github_decoding` or
`lody_decoding`, and return facts. Write SQL only in `ishiban/storage/`.
Convert a cached record to JSON in `studio_payloads.py`. Within Issue Studio,
keep Falcon imports in `studio_http` and Jinja or YAML imports in the prompt
modules.

These modules exchange cached GitHub data. All SQL for it stays in
`ishiban/storage/remote_cache*`:

- `github_facts.py` defines plain values without transport, SQL or HTTP types.
  Decoders return `IssueFacts` and `CommentFacts` for a cache write. The cache
  returns `IssueRecord`, `CommentRecord`, `IssueDetailRecord` and
  `RepositoryRecord`. `RepositoryAccess` carries one access decision.
  `GraphqlQuota` is the protocol for a remaining quota. `IssueQueryFilters` and
  `matches_issue_filters` select issues without a query.
- In `ishiban/studio_github_selection.py`, `_has_selection` skips suspended
  installations and those that cover every repository. `_selected_names` raises
  `ProtocolError` if the listing fills the page limit. When a listing fails,
  `SelectionInventory.access` returns `None` to preserve the last known rows.
  Otherwise it returns a `RepositoryAccess` decision based on the installation
  status and the selected repositories.
- `storage/remote_cache_issue_reads.py` reads issues through
  `list_cached_issues` and `read_cached_issue_detail`.
- `storage/remote_cache_repositories.py` reads repositories through
  `read_cached_repositories` and `repository_statuses`.
  `reconcile_repository_access` applies every access decision in one
  transaction, and `record_graphql_quota` stores the points left.

Place a new Studio module in one of these groups, or add a group to
`architecture.toml` and to the table in ADR 0021:

- `studio_providers` synchronizes GitHub and Lody data into the cache.
- `studio_workers` runs the collector's roadmap and event log workers.
- `roadmap_service` reuses, locks, logs and shapes roadmap reads.
- `roadmap_storage` stores roadmap exports apart from the rest of the cache.
- `cache_clock` holds the cache's time source, so configuration can replace it.
- `prompt_rendering` applies the YAML limits and the Jinja sandbox.
- `prompt_bank` checks revisions before it saves a template.
- `prompt_files` reads and writes the prompt files.

Two dependencies remain advisory. Domain serialization uses `msgspec` under
[ADR 0010](adrs/adr-0010-domain-serialization-boundary.md). The observer
diagnostics adapter uses `storage_call` and `StorageUnavailableError` from
`ishiban.storage.collector_boundary` to translate health write failures. The
warning covers all storage imports in that adapter. Investigate any other
target. The journal port rejects storage imports. Its health types belong to
`ishiban.source_health`. Review any new warning before extending a group. The
`reads` group includes `provider_sweep`. Direct imports of storage or
diagnostics fail the gate. Supply typed projections through `SessionQueries`
and reporting callbacks through `ReadEvents`. Give `ReadEvents` one callback
for each kind of record, such as a history failure. Report a new result of an
existing kind as another category of its callback, not as another field. The
`peer_enrichment` group forbids logging and storage dependencies. It delegates
guarded writes to `enrichment_commands`.

Hecate checks explicit external prefixes. The same gate runs
`tests/test_policy_imports.py` with exact per-module allowlists for the
`policy`, `ports`, `journal`, `workspace_identity`, `issue_text` and facts
groups. These reject even an unlisted framework such as FastAPI. Update the
allowlist alongside the group when adding a protected module.

The `workspace_marker` group permits the marker codec and plain identity
records. The `workspace_identity` group cannot import the marker adapter. The
CLI translates marker errors into Cyclopts diagnostics. A reverse import from
`workspace_state` into Cyclopts fails the gate.

Hecate can follow re-exports and inspect imports in functions and type guards.
It also emits unclassified edges for the bare package in
`from ishiban import domain`. Edge strictness stays off because a catch-all
`ishiban` group would hide new modules. The resolved submodule is still checked.

Ishiban enables `check_literal_imports` in `architecture.toml`. For example,
`importlib.import_module("ishiban.lody")` in `ishiban.workflow` triggers
`HEC001` at the call when `importlib` is bound by an ordinary import. The same
rule applies to an unambiguous alias of `import_module` inside a function.
Hecate reads the literal without loading the target. Computed and relative
names, including the optional Rust extension lookup, remain outside this check.
Keep the direct Python allowlists, TypeScript import tests and behavioural
checks for ownership, replay and cancellation.

Run the focused checks after installing dependencies. The empty Bun
configuration skips the usual browser preload.

```sh
.venv/bin/python -m pytest tests/test_policy_imports.py tests/test_workflow.py tests/test_primary_pr_target.py
bun --config=/dev/null test tests/policy-imports.test.ts
```

## Discovery and observation ports

Use `CollectorOptions(source_ports=SourcePorts(catalogue, observe))` to supply a
`SessionCatalog` and a `SessionObservation` callable. For a process-free test,
also disable GitHub lookups. The default composition in `collector_wiring.py`
binds the selector, executable and auxiliary Lody readers. Injected source
ports disable those auxiliary readers. Supplying both `source_ports` and
`background_reader` raises `ValueError`. Override the background reader only
with the default source. Each collector owns its process budget and background
task state independently of reader selection. The publication lock and revision
fences still apply to every source. Pass prior membership to `catalogue_facts`
only for partial refreshes. The primary source uses the legacy namespace.
Register other instances separately as described in
[source supervision](#source-supervision).

Set `CollectorOptions(auxiliary_tasks=False)` to run catalogue refresh without
quiet-session polls or recency enrichment. This setting leaves the catalogue's
own background lookup unchanged. By default both loops run for Lody. Supplying
`source_ports` never enables Lody reads. Registered provider readers can still
answer polls for activity and native status when auxiliary tasks are enabled.
Stale-active repair remains Lody-only.

Pass an `OfflineCatalogue` callable as `SourcePorts.offline_catalogue` when the
source can read its own cache without contacting its provider.
`refresh_catalogue` calls it only while `SourceHealth.blocked` holds a refusal.
Without one, it returns `ReconciliationOutcome.INCOMPLETE` and never falls back
to `SessionCatalog.discover()`, because an online read would renew the refusal.
A cached page never counts as recovery. `LodySource.discover_offline`
implements the port through `read_catalogue(..., offline=True)`, which adds
`--offline` so that Lody does not sync over Streams.

`SessionCatalog.discover()` returns a `CataloguePage`. Publish known rows from
partial pages under the publication lock. Update known enrichment members for
the committed prefix even if a later row fails on a complete page. The
collector notifies activity enrichment after a successful partial write. On
failure or cancellation, the writer reports only acknowledged rows before
releasing the lock. Only a fully published complete page can replace sweep
membership. Sanitize diagnostics at the source. Wrap the entire live observer
context with `stream_failure_guard` so late transport failures get a fixed
public message. Fence older reads and suspend native and stale-active polls for
touched rows until complete discovery. Omitted rows keep their previous
eligibility. A complete empty catalogue remains distinct from failure. Validate
workspace and unique identities before background lookups or publication.

A selector may be an alias. The adapter calls `CataloguePage.require_success()`
to reject failed or unnamed responses in constant time. The consumer calls
`require_workspace` to check the canonical ID against the store and reject
duplicate session IDs. After a partial write use
`CollectorEnricher.note_partial_catalogue` to refresh existing members. Only
`replace_catalogue` signals readiness. Use
`StaleActiveReconciler.invalidate_sessions` to fence the touched IDs and
`invalidate_catalogue` to discard the whole revision after a failed refresh.

`SessionObservation(workspace_id)` owns an asynchronous context manager. Each
attachment validates source identity, framing, sizes and sequence order. Yield
`Observation` for a validated lifecycle event or `SourceDiagnostic` for a
bounded, sanitized headline. Treat optional original bytes as opaque journal
provenance. Keep them unchanged across retries. The journal preserves JSON
objects verbatim unless they contain the reserved `provenanceBase64` key.
Encode such objects and all other bytes inside that field so the original bytes
can always be recovered. End of stream still signals source loss. Keep the
generation's sanitized refusal through attachment teardown so that backoff
continues to poll the catalogue. Cancellation takes precedence over teardown
failures and must close the iterator and reap the child and pump. The shared
scenarios in `tests/test_observation_ports.py` exercise both the memory
implementation and the CLI adapter. Both must release the attachment on
cancellation and restore a durable checkpoint after duplicate readiness. Retain
real-child tests for process lifetime and cancellation.

A partial publication emits `operation=catalogue.publish_partial` with
`session_count` and `incomplete=true`. An unexpected attachment failure logs
`Observer source failed.` with the exception class. The board shows the class
without the exception text. A recorded refusal still takes precedence when
deciding the reconnect delay.

## Source supervision

Run the [provider coexistence rehearsal](provider-coexistence.md) when changing
owner assignment, migration, replay, installed capabilities or browser
recovery. Use `tests/coexistence_support.py` for this rehearsal's controlled
Lody transport and simulated peer. It reuses the source supervision tests'
queue and reconnect gate. The scenario owns the collector task and reaps it
before closing the store. Use `tests/board-replay-fixture.ts` for Python-driven
Bun contracts that start a live board feed from one captured Falcon snapshot.
Supply any extra responses by exact request URL and check the recorded
requests. The fixture owns the controlled stream, fetch replacement, board
cleanup and cancellation. Keep retry scheduling and multiple baseline tests in
the client suites.

Compose a workspace through `ishiban.cli.collect_workspace` with a directory,
primary selector and `CollectorOptions`. For example, given a peer adapter's
port factory `build_ports` and an already verified workspace ID, configure a
second source as follows. Direct callers own the diagnostics handler for the
whole run. Install it once around the call to send diagnostics to standard
error. The `collect` command already owns this handler, so do not nest it.

```python
from ishiban import command_diagnostics

peer = AdditionalSource("local", "remote-workspace", build_ports)
supervision = SourceSupervision(additional_sources=(peer,))
options = CollectorOptions(supervision=supervision)
with command_diagnostics.owned_stderr_handler():
    await collect_workspace(directory, selector, options, workspace_id="w1")
```

The process lock covers all workers. The initial workspace ID must be verified
at composition time, loaded from a matching saved selector or discovered by the
primary CLI. With a known identity, neither provider needs to connect before
the other starts. The existing `ishiban collect` command still performs its
single-provider discovery. No IPC protocol or new CLI flag is assumed.

Read the marker once under `collector_lock` before discovery. A corrupt marker
stops startup before a provider lookup. `read_workspace_config` in
`ishiban/workspace_state.py` returns a `WorkspaceIdentity` or an absent marker.
The pure `needs_saved_identity` and `saved_collector_identity` functions in
`ishiban/workspace_identity.py` decide whether the saved ID can be reused.

The CLI passes the same saved identity and the requested one to
`_prepared_store`. This context manager calls `decide_workspace` and yields a
`WorkspaceConflict` before opening a database if the IDs differ. Otherwise, it
initializes the store and passes the `AcceptedWorkspace` to
`publish_workspace_config`. It closes the store even if publication fails. All
writers must respect the collector lock, which covers discovery, publication,
collection and shutdown.

`ishiban/workspace_console.py` owns the command-specific marker errors,
conflict message and readiness announcement. The `collect` command owns the
diagnostics handler before discovery and store initialization, because both can
warn.

`AdditionalSource.build` is a pure factory. It receives an asynchronous
checkpoint reader scoped to its provider and workspace, and returns
`SourcePorts`. Do transport work inside those ports. Re-read the position on
each attachment if the transport supports replay. A busy checkpoint read
retries on the source's own cancellable clock. Keep provider instance names
stable and free of credentials. `MAX_SOURCES` limits the supervisor to four
distinct providers, including the primary. Each has one reserved observer and
one refresh worker. `MAX_REFRESHES` permits two concurrent catalogue refreshes.
Each admitted refresh gets 120 seconds before cancellation. Await cleanup
before releasing the permit, including the unbounded Cuprum reap documented in
[ADR 013](adrs/adr-0013-cuprum-command-execution.md). Sleep and retry outside
the permit. While refused, reserve the next poll time before starting the read.
The monotonic deadline belongs to the source and survives observer generation
changes. Bind targeted readers by exact instance and upstream workspace. Each
additional observer starts its own polls after readiness and drains them before
backoff. The primary excludes all attached instances from its retained peer
schedule. The workers share the same four-reader budget. See
[ADR 0015](adrs/adr-0015-collector-enrichment-and-sse.md).

`source_budgets` in `ishiban/source_budgets.py` divides targeted slots among
the default CLI and configured activity, recency or background readers. Count
each instance once, including retained owners without a live observer. A sole
owner keeps all four slots. Two get two each. Three get two, one and one in
configuration order, starting with the default CLI when enabled. With four or
more owners each can queue one read on the shared semaphore.

`SharedAdmission` acquires a local slot before entering the shared queue. Pass
this same gate to all primary sweepers and select each peer's gate after
resolving ownership in `SessionReads`. The 45-second deadline includes both
waits. Cancellation during the second wait releases the first slot. A shielded
loader keeps both slots until it exits. Each observer polls one session at a
time, so its polls hold at most one slot.

If a configured workspace conflicts with the stored identity,
`SourceJournal.begin_generation` commits a `disabled` phase and a fixed
diagnostic before raising `SourceIdentityError`. The transaction advances the
generation once to fence pending writes. No worker receives that generation.
Repeated conflicts leave the cursor unchanged. The original upstream workspace,
replay positions and session bindings survive. Starting with the original
identity advances to a new generation and clears the diagnostic.

Use `Collector.primary` for the primary worker. Use
`Collector(store, scope, binding)` to construct a bound worker. The factories
`primary_scope` and `peer_scope` in `ishiban/source_supervision.py` bind each
`SourceScope` to its lifecycle, refresh policy and catalogue operation. The
standalone `supervise` function owns the worker tasks. The worker consults the
injected `SourceScope.cancellation_pending` probe before calling the pure
`map_source_failure` and logging its category. Cancellation ends the attempt
without a retry warning.

Keep `CollectorOptions` at composition. `CollectorBinding` pairs those options
with the workspace and bound observer during construction. Give each scope only
its `SourceSettings` (sleep hook, GitHub flag and additional sources) and the
collaborators it uses. For example, a peer has no additional sources.

`ObserverGeneration.follow` in `ishiban/observer_generation.py` consumes a
single stream. Keep ingestion separate from failure mapping so a rejected write
cannot start the auxiliary tasks. The generation owns those tasks from the
first accepted ready record until exit and reaps them before reconnecting.

`Collector.primary` defaults to the current task probe at composition time.
Peer workers inherit the same callable and evaluate it within their own task.
Keep task ownership imports out of `source_supervision.py`.

The `SourceLifecycle` port in `ishiban/observation_journal.py` defines
generation start, ingest, catalogue and health commands. Both `Store` and
`SourceJournal` implement it. Retry and observer diagnostics use this port.
`ObservationJournal` adds checkpoint queries and identity reservation. Before
consulting retained facts, `Collector.reconcile` calls the read-only
`SourceScope.validate_catalogue`. Only the peer path then calls
`reserve_peer_identities` to reserve sessions and parents under the generation
fence. Use `owner` for read-only lookup.

In `ishiban/source_workers.py`, `build_worker(primary, source)` constructs the
peer journal, ports and collector. `refresh_catalogue` owns discovery and
primary background hydration. `SourceHealth.publication_page` applies the
refusal rule for catalogue completeness. Pass the resulting page to
`reconcile_catalogue` and translate the returned `ReconciliationOutcome` with
`catalogue_warning` in `ishiban/collector_health.py`. The primary restores
retained background evidence even with an injected source and no background
reader. `SourceSupervision` in `ishiban/source_supervision.py` groups
`additional_sources`, `read_budget` and `background_loader`. Configure provider
and GitHub adapters separately. Supply an asynchronous zero-argument loader of
session IDs and source sets. The default adapter decodes a stored snapshot.
External background probes remain separately optional.

`bind_observer` in `ishiban/collector_wiring.py` binds ports and
`ObserverPolicy` together at primary and peer composition. With `source_ports`,
the observer uses provider-only readers and enables targeted reads when both
`auxiliary_tasks` and `sweep_readers` are enabled. Without `source_ports`, the
Lody observer uses executor-owned readers and `auxiliary_tasks` controls
targeted reads. `ObserverPolicy.kind` identifies the selected adapter as
`ObserverKind.LODY` or `ObserverKind.INJECTED`. The reporting functions in
`ishiban/observer_diagnostics.py` choose the refusal label, exit text and
transport fallback from that kind. An injected primary uses the same neutral
wording as a peer.

`RefreshSchedule` in `ishiban/refresh_policy.py` computes a refusal delay from
the supplied monotonic time. Only admission of a refused poll advances the
deadline. For example, after admission at zero, cancellations at 60 and 180
seconds leave 240 and 120 seconds of delay. Neither moves the next poll from
300 seconds. A healthy refresh bypasses that wait and preserves the deadline.
`refresh_outcome` classifies an early poll, an expired refresh deadline, a
provider failure or an identity conflict without inspecting exceptions.

`RefreshRunner.run` in `ishiban/source_refresh.py` sleeps before taking a
shared slot and samples the clock again after admission. The runner owns the
timeout and returns a typed `RefreshResult`. `Collector._refresh_once`
translates the result with `catalogue_warning` just before building the health
report. Inject `clock` and `sleep` to test pacing. A provider's own timeout
counts as `unavailable`. Only expiry of the runner's budget counts as `timeout`.
`ishiban.diagnostics.source_failure_category` supplies the bounded class name
for both refresh and observer failures.

Enrichment commits and cached activity overlays use `SourceGeneration.writable`
to check the stored generation and phase. A disabled source permits neither
operation. A disconnected source retains its evidence but cannot start a new
live read.

`RefreshDiagnostics.note` records a bounded count without writing a log. The
primary and peer factories bind a `RefreshSink` for tagged warnings to
`RefreshReports`, which coordinates the counters and the sink. Use a recording
sink in tests to check the category independently of wording.
`collector.scope.refresh.reports.diagnostics.outcome_counts()` exposes
per-worker counters `source.refresh.timeout`, `source.refresh.unavailable`,
`source.refresh.deferred` and `source.refresh.disabled`. Each saturates at
2,147,483,647 and expires with the worker. Share
`diagnostics.increment_outcome` only between fixed-label observer backoff and
refresh counters. Unknown labels cannot extend the counter set. These remain in
process because the local collector has no metrics exporter. Operators can use
the following bounded records without access to process memory.

- Search collector warnings for `operation=source.refresh` with
  `category=timeout`, `unavailable` or `disabled`. An unavailable refresh adds
  `error_class` from `source_failure_category`. This is a class name of at most
  64 characters, falling back to `Exception`. Never log exception text.
- The 16-digit hexadecimal `provider_tag` comes from `identity_tag`.
  Concurrent observers append this tag to refusal and failure warnings.
  Single-source observer messages keep their original form.
- After one or more deferrals, the next admitted refresh emits one tagged
  warning with `category=deferrals` and the cumulative `total` for that worker.
- An INFO record with `operation=source.health decision=independent`,
  `provider_tag` and `state` identifies a secondary phase transition. Stale and
  repeated phases produce no transition message. The journal notifies its
  injected reporter only after the transaction commits. A failed projection or
  commit emits no transition.

Use `tests/test_source_health_decisions.py` to verify that snapshots, source
views and generation reads preserve the stored state. The generated sequences in
`tests/provider-baselines.test.ts` check that a peer restart, disablement or
disappearance clears only its own activity cues.

A complete catalogue replaces only its own sweep membership. Partial pages and
refused observers may refresh known rows but cannot remove omitted members.
Only explicit removal events tombstone sessions. The owner and generation are
checked before family allocation and again before publication. Each source has
separate retry, readiness, diagnostic and cleanup state. `collector.sources`
carries additional health records in snapshots and server-sent events (SSE).
`providerInstance` on a secondary session selects the matching generation for
evidence labels and startup pulse suppression. Use `board_health` at the
snapshot, replay and export boundaries to apply the same aliases as
`public_session`. A missing peer phase cannot supply a current generation.

## Public board projections

`BoardSources` in `ishiban/board_navigation.py` supplies the primary workspace
slug, navigation policies and names of installed operations. `ApiReaders`
satisfies this contract at composition. Board queries never bind or invoke a
provider. Configure a peer's `NavigationPolicy` separately from its readers.
For example, an archived workspace may still have a public web destination
after its live reads are retired.

`session_access` returns a `BoundSession` or `UnboundOwner`. The former carries
operations and an optional `WebDestination` or `NativeDestination`. Inject
`is_native_linkable` at composition so the policy can withhold `open` when a
native URL would exceed its limit. `public_projection.public_board_session`
serializes these decisions without changing the operations.

`ishiban/board_health.py` derives connectivity, freshness and aggregate status
from `SourceStatus` and `BoardHealth`. `ishiban/health_projection.py`
translates between stored fields and these records and renders the public
aliases and diagnostic notice. Keep wire field names and diagnostic text out of
health decisions.

Use `BoardPresentation.snapshot` after activity restoration. It passes public
identities to `BoardQueries.snapshot` and renders the typed access decisions
alongside health derived from the committed collector record. The queries make
no upstream calls. Registry ownership is immutable, so a post-snapshot lookup
can batch up to 500 public keys per SQLite query without racing a reassignment.
The current API composition supplies the installed operations on replay.
Reconnect with a fresh snapshot after changing that configuration. Pass the same
`BoardPresentation` instance as the `board=` argument to `EventsResource` so
replay and snapshot use the same capability inventory. In tests,
`replay_events` in `tests/board_replay_support.py` supplies the default primary
composition. Construct the board explicitly for peer capabilities.

`StoredSessionRegistry.owners` translates database failures to
`StorageUnavailableError`. Both board queries propagate that error without
publishing a partial mapping. The Falcon adapters report one warning per failed
response through `board_api.report_owner_failure`. This server-only warning
uses the `ishiban.board_api` logger from the
[diagnostics boundary](#operator-diagnostics-and-the-femtologging-boundary).
Search for `operation=session_binding.owners` and
`category=storage_unavailable`. `batch_size` counts the projections in the
affected response or replay batch. The workspace tag permits correlation
without logging identities. Snapshot and dashboard export share
`board_api._board_snapshot`. They and session detail return HTTP 503. An open
SSE stream ends before acknowledging the failed batch, so clients can replay it
from the last received cursor.

`diagnostics.read_outcome_counts()` exposes process-local totals keyed by
`session_binding.owners.<surface>`. The four surfaces are `snapshot`, `session`,
`export` and `events`. Each failed response or interrupted stream increments
one counter once, regardless of batch size. Counters saturate at 2,147,483,647
and reset on restart. The local API has no metrics exporter. For a longer
window, count the matching warnings in captured server logs. For example, count
interrupted streams in a saved log with the following command.

```sh
grep -Fc 'operation=session_binding.owners category=storage_unavailable surface=events ' server.log
```

Do not group counts by workspace tag, batch size or session.

A public `lastError` notice indicates a collector diagnostic. Check the local
`collector_state.last_error` for the primary source or
`source_generations.last_error` for the affected secondary source using its
workspace and provider instance. Match the public alias with
`public_provider_name`. Keep the stored detail out of browser responses and
logs. An owner-query outage leaves these health records unchanged.

Treat the order of `snapshot.sessions` as part of replay consistency.
`read_snapshot` orders public session IDs by SQLite's binary collation on UTF-8
text. `replaceSession` in `src/board-transitions.ts` inserts discoveries at the
matching position and replaces known rows in place. Its `precedes` comparison
uses Unicode code points, preserving prefixes and distinct normalization forms.
JavaScript's default UTF-16 ordering can disagree for supplementary characters.
This comparison applies only to the snapshot array. Keep event delivery in
cursor order and family presentation under its own ordering rules.

- `providerInstance` identifies the owner. Older sessions without it belong to
  `lody-default`. Every other instance receives a stable `source:` alias
  followed by the SHA-256 digest of its UTF-8 key. Even a single word can be a
  private hostname. Aliases prevent direct disclosure, but predictable names
  can be guessed. Choose opaque instance keys and keep credentials separate.
  Health responses replace raw errors with a fixed notice. A session with a
  missing binding serializes as `unbound:` with no actions or destination. It
  cannot borrow the primary generation.
- `supportedActions` lists installed provider reads (`activity`, `agent`,
  `recency`, `history`) and `open` when a destination exists. `history` grants
  visible messages; the locally retained evidence history, annotations and
  associated pull requests have independent lifetimes. Missing owners and
  unconfigured instances expose no provider actions. Connectivity can change
  independently of installed capabilities.
- Use `providerLabel` in `src/source-health.ts` to display `providerInstance`
  or `Unspecified` when the field is absent. Keep this fallback separate from
  the server's `lody-default` binding for legacy sessions.
- Call `supportsAgentDetails` in `src/source-health.ts` before starting an
  inspector agent request. Require `agent` in any explicit `supportedActions`
  list. If the list is missing, allow the read only for an absent
  `providerInstance`. `supportsRead` applies the same rule to the session
  viewer's messages.
- Supply `ApiReaders(navigation={(instance, workspace): policy})` with
  `policy = NavigationPolicy(public_slug="team")` only for an explicitly public
  web destination. The `navigation` descriptor supplies a fixed `kind`
  (`lody-web` or `lody-native`), public `workspace` and original `externalId`.
  The browser constructs the destination after checking both family members.
  Only legacy frames omitting all three provider fields use the old ID route.
- `collector.aggregateState` is `healthy` for following sources with no
  diagnostics, `offline` for all offline, `connecting` for all starting and
  `degraded` otherwise. The primary and each additional source report
  `connectivity` and `sourceFreshness`. Freshness is `unknown` before a first
  receipt, `current` while following and `stale` otherwise. This is a phase
  indicator. `lastReceivedAt` is the receipt time of the latest observation
  recorded in the journal for that source. Only observation frames carry
  `receivedAt`. An unchanged metadata snapshot advances the source checkpoint
  alone. It emits no frame and leaves the published time intact. Use evidence
  generations to assess individual sessions.

The Falcon adapter `board_api.DashboardDumpResource` handles `GET /.json`. The
export module groups the same public projections after the query. Pass these
bounded sessions directly to `build_dashboard_dump`. Applying the preview limit
twice would lose hidden turns from the count and revision. The selected
activity supplies the task's capabilities and navigation. `family_destination`
checks both members before building a link from their external IDs. It uses the
legacy ID route only for older projections without any provider fields.

Check MCP parity for snapshot and replay identity, supported actions, source
diagnostics, freshness and inspector outcomes.

## Durable session ownership

Use `Store.registry.bind(ref, parent_external_id=...)` for discovery and
`Store.registry.owner(session_id)` for lookup. The registry owns one Ishiban
workspace and shares its store's write lock. An unknown ID yields `None`. Never
substitute the default provider for a missing or offline owner. Keep instance
names stable when changing endpoints or retiring an installation. Reserve
`lody-default` for the original Lody instance.

The identity policy in `ishiban.session_registry` selects legacy references
from validated domain records. `public_candidate` preserves the original
namespace and otherwise uses the injected ID factory. A candidate never
overrides an existing owner. The SQLite adapter shares `reserve_session`
between independent discovery and transaction-local writes. The store supplies
the same ID factory to the registry and journal writer. Do not call the public
`bind` method inside a journal transaction. It acquires the same lock and would
commit separately.

The current Lody journal writer binds raw IDs within its transaction. A public
key collision or contradictory embedded ID aborts the transaction. Migration
retains current and historical parent identities. Bind external IDs before
writing projections and use public IDs for relationships. The registry has no
deletion or reassignment operation. Downgrading requires an online check that
the earlier schema can reconstruct every binding. An unrecoverable binding
blocks downgrade, even for a retired provider.

### Owner-scoped session reads

Pass additional reader sets through `ApiReaders.providers` at API composition
and `CollectorOptions.provider_readers` at collector composition. Each
`(provider_instance, upstream_workspace)` key owns a `ReadCapabilities` value.
Configure separate adapter caches per key. The application closes its default
Lody readers at shutdown. Callers retain the lifetime of additional adapters.

Pass `session_queries(store)` to `ApiReaders.bind` in `ishiban/api_readers.py`.
The `SessionQueries` port exposes ownership, generation, projection and sweep
membership. Keep writes outside this port. Its `projection` query returns a
plain domain `SessionProjection` for a present session. Decode stored rows with
`session_projection(row)` in `ishiban/storage/session_queries.py`. The
generation query passes the recorded `ExternalSessionRef` to
`Store.current_generation(owner)`. The store binds `read_generation` from
`ishiban/storage/source_fence.py` to the local workspace. It shares the
`SourceFence.current_generation` check with `SourceJournal`. Within
`ishiban/storage/session_queries.py`, only the separate
`native_publisher(store)` command adapter creates a journal handle to publish a
guarded native update.

Activity responses also need the display fields captured at that revision. Use
`captured_projection(row)` to pair plain facts with the original row in the
adapter's `CapturedProjection`. Only adapters may call `projection_row(view)`
to copy the outer mapping. Treat nested values as immutable. See
[ADR 0010](adrs/adr-0010-domain-serialization-boundary.md).

The guard in `tests/test_policy_imports.py` rejects storage and SQLAlchemy
imports in `session_reads`, `session_read_fence`, `session_read_results`,
`activity_resolution`, `provider_sweep` and `native_probe`. The ownership and
read ports translate storage faults at their adapter boundaries.

Construct `AgentDetailsResource(reader)` in `ishiban/inspector_api.py` and
`SessionRecencyResource(reader)` in `ishiban/session_recency_api.py` with the
shared `SessionReads` instance. Both obtain typed projections through
`reader.queries.projection`. Pass `show=True` to `SessionReads.lookup` for
agent details and recency, and `show=False` for activity and native background
status. Select the flag by operation even when two capabilities share a
callback.

Use `read_provider` in `ishiban/provider_read.py` for activity, agent, recency
and background reads. It validates responses and translates provider failures
into typed outcomes. Import `ReadResult` and `ReadStatus` from
`ishiban/session_read_results.py`. The coordinator delegates evidence checks to
`session_read_fence`. Only a missing pin (`None`) permits a fresh generation
lookup.

`SessionReads.events` accepts a `ReadEvents` reporter. Direct callers can use
the silent defaults in `ishiban/session_read_results.py`. In production,
`ApiReaders.bind` and `CollectorReaders` inject `READ_EVENTS` from
`ishiban/session_read_diagnostics.py`. Provider sweep admission uses the same
reporter. Keep logger selection, severity and identity tags in the diagnostic
adapter. The result's `reason` distinguishes skipped reads and invalid
payloads. Use `failure_category` for CLI or protocol failures.

Inspect the status of each `ReadResult` before using its value. `ReadStatus`
distinguishes available, empty and partial results from missing sessions,
unsupported operations, unavailable reads and stale evidence. For example, a
verified empty history is `ReadStatus.EMPTY` even though it supplies no
timestamp.

In `ishiban/session_reads.py`, pass a `ReadOperations` value through
`SessionReads.operations` to substitute a specific step. `resolve_owner`
selects the owner, `bounded_read` covers permit acquisition and the provider
call with one deadline, `check_fence` rejects stale evidence and
`public_activity` translates the result back to its public ID.

In `ishiban/session_read_fence.py`, call
`capture_fence(owner, projection, generation=..., show=...)` before the read.
Use the resulting `ReadFence` for its cache revision and call
`stale_reason(queries)` afterwards. A changed generation yields `generation`. A
missing projection or changed operation-specific evidence yields `evidence`.
Only `None` permits the result. The fence compares `activity_revision` and
`enrichment_revision` for all operations. Metadata reads also compare
`message_revision`. After a message change they use `event_revision` in the
cache key, so restoring an earlier timestamp cannot revive an older result.

#### Activity requests

`mount_activity` in `ishiban/activity_api.py` shares one `ActivityResolver`
between both HTTP resources. Construct it with
`activity_resolver(store, reads)` from `ishiban/activity_sidecar.py`. This
adapter translates storage failures to `StorageUnavailableError` from
`ishiban/domain.py`, also exported by `ishiban/storage/collector_boundary.py`.
Pass a `facts` callback to `ActivityResolver` to extract a domain projection
from each view. The sidecar adapter selects the captured facts. A test with
plain domain projections can pass the identity function, as in
`tests/test_activity_resolution.py`. Keep decisions about which catalogue facts
survive an observation in `domain.retain_activity`.

In `ishiban/activity_resolution.py`, `ActivityResolver.query` calls
`query_activity` for stored evidence only. It never invokes a provider or
writes the sidecar. `ActivityResolution.pending` carries the previous
projection only for an unknown session without a cache hit.
`StoredActivity.cached` records the adapter's verdict.

Use `needs_activity` in `ishiban/domain.py` to select unknown activity. Both
the resolver and `Store.remember_activity` apply this predicate so a concurrent
change to a known state prevents a late save.

Pass a pending projection to `ActivityResolver.observe_activity` for a fallible
live read through `SessionReads.activity_result` without saving it. The
single-session GET calls `ActivityResolver.resolve_and_remember_activity` to
query first, observe only when needed and invoke the sidecar command
`ActivityResolver.persist_activity(outcome)` for fresh evidence. A rejected
save is stale. A missing local projection maps to HTTP 404.

`query_activity` and `ActivityResolver.query` propagate
`StorageUnavailableError` when projection lookup or sidecar restoration fails.
This stops the operation before observation or persistence.
`ActivityResolver.persist_activity` can raise the same error during a save.
`resolve_and_remember_activity` propagates either failure to
`SessionActivityResource.on_get`. Both GET aliases return HTTP 503 with the
fixed description `Session activity storage is unavailable.` Never include
exception text or SQL in the response.

`ActivityResolver.prepare_batch` applies the same eligibility rule without
contacting providers. Its `ActivityBatch` separates `cached` projections,
`immediate` null results, `pending` session IDs and `failed` members with
storage errors. The HTTP adapter emits null frames for failed members and
starts bounded reads only for pending IDs. A failed bulk restore affects only
its candidates.

In `ishiban/storage/activity_cache.py`, hold `ActivityCache.generation_guard`
across the legacy generation transaction to serialize restarts with saves. Pass
the legacy journal as `legacy=` to `ActivityCache.remember` for a generation
recheck under the sidecar writer lock. It returns `True` for an accepted save
and `False` for a rejected revision or generation.

#### Quiet-session polls

`ishiban collect` shares one pace across provider queues. See
[ADR 0015](adrs/adr-0015-collector-enrichment-and-sse.md#2026-12-26-paced-queue-for-quiet-sessions)
for the rules. Each module owns one part:

- `ishiban/quiet_queue.py` is pure. `QuietQueue` holds the order, the waits and
  the final answers. `replace` takes the latest scan, `next_due` names a
  session, and `finish` takes the `PollOutcome`. It uses monotonic seconds that
  the caller supplies.
- `ishiban/quiet_selection.py` is pure. `quiet_session` picks the one `PollKind`
  that can help a stored `QuietRow`. It excludes archived and removed rows.
  `PollRoutes` keys each peer capability by provider and upstream workspace.
- `ishiban/storage/quiet_rows.py` filters out archived and removed rows to
  reduce decoding work. `PollMetadata` carries the joined columns, including
  the upstream workspace from the session binding.
- `ishiban/storage/session_activity.py` decodes the facts whose change counts
  as an update. They include the private execution fence and message revision,
  so a value that changes and returns still counts. `activity_key` encodes them
  for storage. Turn identities use a JSON array of the two IDs and the state.
- `ishiban/read_pacer.py` holds the pace. `ReadPacer` takes a clock and a sleep
  function.
- `ishiban/quiet_polls.py` runs the loop. `QuietPoller` owns the provider's
  queue. `note_rate_limit` pauses the shared pacer. `UnsavedOutcome` holds the
  last outcome until storage accepts it. The `PollPorts.report` and
  `storage_retry` callbacks default to the identity-free diagnostics in
  `enrichment_sweep_logging.py`. Tests can collect a `PollReport` directly.
- `ishiban/poll_admission.py` repeats a poll's checks once it holds a process
  permit. Each `QuietPoller` owns one `PollGate`, and `PollGate.guard` wraps a
  shared semaphore in a `SharedAdmission` for the poll readers.
- `ishiban/storage/settled_sessions.py` stores final answers, unless an update
  overtook them, and the last finished turn that had its check. `quiet_rows`
  reads both back. Permit checks and stored keys use one 64-character revision
  for all active turns. The storage adapter sums SHA256 digests of the encoded
  user turn ID, assistant turn ID and state modulo 2²⁵⁶. Reordering turns or
  updating duration leaves the key unchanged. A sibling finishing invalidates a
  pending read even when the latest turn stays the same. Empty active sets keep
  the previous key format. The public preview uses different facts under
  [ADR 006](adrs/adr-0006-public-turn-previews-and-cursors.md).
- `mark_finished_turn_in_place` in `session_activity.py` runs with each session
  commit. The pure `quiet_queue.observed_turn_end` requires a terminal turn
  within one observer generation. The mark lets the first scan find it behind
  an old message time. `public_projection.py` removes the mark.
- `resolved_state` in `ishiban/runtime_evidence.py` turns a synced `unknown`
  with a completed last turn into `idle`. Use it wherever a rule needs the
  state of an `ObservedSession`, because the journal keeps the raw answer. When
  changing the rule, raise `SETTLED_RULE` in `runtime_evidence.py`, so that
  sessions settled under the old rule are asked about once more.
- `SessionReads.polled_activity` lets a peer's `unknown` answer reach the poll,
  which settles it. On-demand reads use `activity_result`, which rejects it.
- `ishiban/storage/poll_facts.py` is the queue's whole view of storage: two
  queries and the commands `settle` and `record_checked_turn`.
  `CollectorPolls.record` saves final answers and asks
  `QuietSession.should_record_turn` whether the poll used a turn check.
- `ishiban/collector_polls.py` connects the loop to the services.
  `CollectorPolls.run` takes one `PollGeneration`, and `GenerationPolls.read`
  sends each session to one service.

Build `CollectorPolls` once for each collector and keep it across generations.
A new pacer for each generation would let every reconnect start a read early. In
`source_workers.build_worker`, pass the primary's pacer to every peer. Keep its
`poll_lock` from admission through completion, even during a slow permit wait.
The pacer's `PollSelection` compares one scan from each active generation. Use
it only for quiet polls. Submit the scan under the lock, then release the lock
before awaiting the choice so peers can submit theirs. Leaving the
participation scope on disconnect or storage failure withdraws that provider
and releases any peers that were waiting for it.

Every CLI process that a poll starts needs its own slot. A poll that confirms a
contradiction starts a second process, so wrap that reader in
`paced_idle_reader`, which calls `ReadPacer.follow_on`. When adding a poll
kind, do the same for any later process it starts.

Give every poll reader a semaphore from `QuietPoller.gate.guard`. It takes the
shared permit first and then runs the last check for a rate limit or an update.
A poll that starts a process under an unguarded limit would skip that check. Do
not await anything else between the permit and the process, because the facts
could change again. Family recency and on-demand reads use the shared semaphore
directly, so the check never applies to them. The common limit lives in
`session_read_ports.COLLECTOR_LODY_CONCURRENCY`.

Each read binds its own `PollAttempt` with a context variable. Shielded loaders
inherit their originating attempt even when a new generation starts.
`SessionReads.lookup` translates `PollDeclinedError` to `ReadStatus.DECLINED`.
The poller checks the attempt before recording an outcome, so a refusal leaves
the session due on both the direct and provider paths.
`provider_enrichment.ActivityResult` carries the scheduling outcome, commit
count and ownership refusal for both primary and peer activity. Catalogue
publication receives only the `LiveBackgroundSweeper.sweep_entries` query.

`ObserverGeneration` calls `on_rate_limit` when a `SourceDiagnostic` has
`is_rate_limited` set. `LodySource` sets it from the sanitized headline. A
source with another transport must set it for its own rate limits.

The queue does not cover the catalogue, family recency or on-demand reads. Do
not add another periodic sweep over sessions. Give the queue a new `PollKind`
instead.

Use `CollectorOptions.poll_pacer` for monotonic waits and
`CollectorOptions.poll_clock_ms` for wall time in milliseconds. To move both
together in a test, use `VirtualTime.pacer()` from
`tests/quiet_poll_support.py` and add its elapsed milliseconds to a fixed
epoch. The helpers `probe_all`, `reconcile_all` and `enrich_unknown` call one
service for every session it admits, without the queue.
`tests/test_quiet_queue.py` and `tests/test_quiet_polls.py` hold the properties
for order, waits and pace. `tests/test_quiet_poll_end_to_end.py` runs real
child processes. Use `_pending_check` in the queue tests to start with a
finished turn whose prompt check is still outstanding.

#### Collector publication

A custom `CollectorOptions.live_sweeper_factory` accepts named arguments
`workspace`, `executable`, `tracker` and `routing`. Bind `SweepRouting` at
construction. Supply owner reads, an ownership predicate and a separate
`PublishNative` command. A standalone sweeper without owner reads has no
durable execution basis.

`NativePublisher` in `ishiban/native_probe.py` accepts one `NativeUpdate`. For
peer results, bind `ProviderSweep.persist_background` to the `PublishNative`
callback returned by `native_publisher(store)` in
`ishiban/storage/session_queries.py`. The sweep supplies the captured owner and
generation to the command. A rejected commit leaves the tracker unchanged.

In `ishiban/collector_publication.py`, pass `sweep_publication` as a deferred
loader to `LiveBackgroundSweeper.publish_catalogue`. It loads retained peer
rows under the native publication lock so a concurrent probe cannot replace
them mid-refresh. `SweepPublication` combines the successfully published
primary rows and retained peers. Under the same lock the collector notifies
stale-active repair of primary rows and activity enrichment of both sets.

`BackgroundTaskTracker.reconcile_native` in `ishiban/background_state.py` takes
entries keyed by public session ID. It replaces native membership for those IDs
and preserves omitted IDs. A retained peer with a native badge therefore
remains eligible for a clearing probe.

For a provider-only sweep, call `provider_only_readers()` from
`ishiban/enrichment_readers.py`. Its legacy activity and recency callbacks
return no result without starting a process. Registered peer reads still use
their owner's ports.

In `ishiban/storage/enrichment_writer.py`, construct a `WatermarkObservation`
from `envelope`, `generation`, `expected_activity_event_id` and the optional
`expected_enrichment_fence_id`. Pass it to `Store.reconcile_stale_observation`.
The store binds the first argument of
`reconcile_stale_observation(store_enrichment, observation)`. Check for a
committed cursor or rejection before reporting a repair.

Call `enrichment_refusal(connection, scope, generation, session_id)` from
`ishiban/storage/enrichment_commit.py` inside the write transaction. The
`StoreEnrichment` scope identifies the writer and provider. Continue only when
the result is `None`.

In `ishiban/storage/session_registry.py`,
`accepts_enrichment(connection, workspace_id, session_id, provider)` checks the
binding for that provider. Pass the same provider instance as the write scope.
A legacy binding must also match the expected upstream workspace and external
session ID.

In `ishiban/storage/background_sources.py`, `retain_peer_native_status` keeps a
peer's native badge across catalogue refreshes. `merge_native_sources` changes
only the native contribution on the current peer row. Treat `None` as a refusal
when its source list is unreadable.

In `ishiban/storage/journal_writer.py`, pass the accepted entry and provider to
`catalogue_event` for metadata or `native_event` for native membership. Build
the latter from the merged entry so replay preserves concurrent schedule
changes.

Use `committed_cursor` from `ishiban/storage/replay.py` to look up a receipt by
workspace, provider, stream and sequence. Pass `provider_instance` for peer
events. An existing cursor makes replay a no-op. `read_collector_row` and
`read_attachment` in `ishiban/storage/health_queries.py` return `None` for
absent rows. Snapshot reads can still present a stopped collector. Use
`require_collector` and `require_attachment` when a missing prerequisite must
abort the transaction with `MissingHealthError`.

`ishiban/history_time.py` shares `valid_history_time` and `MAX_TIMESTAMP_CHARS`
across adapters. Recency needs only a bounded timestamp with a time zone. It
grants no transcript access.

For collector work, `provider_sweep()` in `ishiban/provider_sweep.py` returns
`None` for absent or legacy owners, unavailable providers and missing
generations or projections. A `ProviderSweep` holds the captured generation,
owner and typed projection. Its `persist_background` method returns a native
commit on success or `False` when identity or publication checks reject the
update.

For peer activity and recency, `EnrichmentSweepExecutor` selects
`ProviderEnrichment` in `ishiban/provider_enrichment.py`. Supply a
`ProviderSweep` and a source-scoped commit dispatcher. For activity this route
calls `SessionReads.activity_result` with the public ID and captured
projection. Only `ReadStatus.AVAILABLE` proceeds to the existing persistence,
freshness and idle checks. A missing sweep scope counts as an ownership
refusal. Every other read status contributes zero commits and emits a debug
record on `ishiban.collector` with `operation=provider_activity`,
`provider_tag`, `session_tag` and a fixed `category` of `unavailable`,
`unsupported`, `stale`, `missing`, `empty` or `partial`.

Recency accepts only available or verified empty history metadata. Both peer
routes reject stale results even when a payload is present. Without an injected
reporter, neither route emits diagnostics.

`Store.journal` binds `SourceJournal.begin_legacy` to `Store.begin_generation`.
This callback serializes a primary restart with on-demand activity saves. A
peer advances its own generation independently.

#### Read diagnostics and limits

Both agent GET aliases in `ishiban/inspector_api.py` distinguish a missing
session (HTTP 404) from a failed initial projection query (HTTP 503). A storage
fault before resolving the session emits an `agent.projection` warning and
skips the provider. A later read failure preserves the resolved workspace and
session IDs and returns HTTP 200 with `"agent": null`. Recency streams isolate
a failed initial lookup to an `unavailable` frame with `lastActivityEventId`
zero.

A single-session activity GET that returns HTTP 503 calls `activity_failure` in
`ishiban/session_read_diagnostics.py`. Its warning records
`operation=session_activity`, the storage error class and pseudonymous
workspace and session tags. A storage failure during batch preparation or
resolution emits `operation=batch_activity.projection`. The failed member
receives a null frame. Cached siblings remain available.

For `operation=session_read`, a rejected provider identity or payload emits one
debug record with `category=invalid_payload` and pseudonymous owner tags. A
genuine `None` response produces no such record. Never log the payload or raw
identities.

For `operation=session_read`, warnings distinguish `deadline`, `storage`, `cli`
(operating system errors) and `protocol` (invalid responses). The native
background sweep also counts peer CLI and protocol failures by category. Debug
records distinguish `unsupported` and `stale` results. A stale result names the
generation or evidence check. Both `session_read` and `provider_sweep` debug
records distinguish `provider_unavailable` from `missing_generation`. The
activity cache reports `stale_revision` for a rejected upsert and
`stale_generation` for a failed generation recheck. Expected retirement
produces no outage warning. Use these fixed categories and pseudonymous tags
for diagnosis. No metrics service is required.

Use `ishiban.diagnostics.read_outcome_counts()` in the running process to
obtain a defensive snapshot of read outcomes. The API and collector each start
at zero. Counts saturate at 2,147,483,647 and advance independently of the log
level. Only the following fixed keys are used. Never add provider, workspace or
session identifiers.

- `activity_cache.accepted` counts committed saves.
  `activity_cache.stale_revision` counts rejected upserts.
  `activity_cache.stale_generation` counts saves rolled back after the legacy
  generation changed. A rejected save returns a null session.
- `agent_projection.http_503` counts initial projection failures on both agent
  GET routes. Later failures retain the verified identity and return HTTP 200.
- `session_activity.http_503` counts single-session activity GET storage
  failures. `batch_activity.failed_member` counts affected members in HTTP 200
  streams. A failed member does not change the response status.
- `session_read.unavailable` counts unavailable owner reads, including
  storage failures. `session_read.deadline` and
  `session_read.provider_unavailable` are subsets of this count. Do not add
  them to the total. `session_read.stale` counts generation and evidence
  mismatches.
- `provider_sweep.provider_unavailable` and
  `provider_sweep.missing_generation` count peer probes skipped because the
  provider was unavailable or had no current generation, respectively.
- `session_history.unavailable` counts history reads and confirmations that
  ended in a missed deadline or a storage failure before or after the owner
  read. `session_history.deadline` is a subset of this count. Failures inside
  the owner read stay under `session_read`. `session_history.stale` counts
  selections whose revision or connection moved on.
- `session_history.cache_hit` and `session_history.cache_miss` count lookups in
  the visible-history cache. `session_history.cache_evicted` counts
  conversations displaced by the eight-entry limit, not expiry or refresh.
- `turn_evidence.unavailable` counts retained-turn reads that failed in storage
  and returned HTTP 503. `turn_evidence.empty_scope` counts conversations
  without turn IDs, which is normal. `turn_evidence.oversize` and
  `turn_evidence.incomplete` count lookups that exceeded the request or row
  limit. `turn_evidence.ambiguous` counts lookups with an ID that more than one
  turn supplies. The last four also produce a debug record that names only the
  category. Storage returns the limit in `TurnEvidence.limit`, and the history
  query service reports it through `ReadEvents.evidence_limited`.

Supply only supported activity, agent, recency and native background reads.
Each accepts an external session ID and an opaque integer cache revision. Cache
keys include private execution evidence. Agent and recency readers also refresh
on message changes, even if a timestamp later returns to its previous value.
After the first message change these readers conservatively use the local
projection event ID. The public watermark stays unchanged. Recency accepts only
verified metadata with a null history time or an aware ISO timestamp of at most
64 characters. This is the full recency contract for
[issue #139](https://github.com/leynos/ishiban/issues/139). Interactive history
uses the same owner route through `ReadCapabilities.history`, as
[issue #170](https://github.com/leynos/ishiban/issues/170) requires. Only the
Lody adapter supplies that capability; a peer without it reports the read as
unsupported. Do not give the observer access to transcript content.

`SessionReads.lookup` resolves ownership before consulting an adapter and
rechecks relevant revisions after a successful read. Each API application
shares four permits. The collector shares its existing semaphore with native
reads. A 45-second deadline covers both the permit wait and callback. Adapters
must propagate cancellation and reap their own resources. Raise
`UpstreamSessionMissingError` only for provider-confirmed absence. Return
`None` for an unavailable read. Unsupported operations, stale answers, verified
empty results and partial labels also remain distinct internally. Existing HTTP
routes retain their null, missing and unavailable responses. Activity returns
to the sidecar under the public ID. The CLI reader and injected readers use
`domain.is_persisted_activity` before publishing a result. Metadata, unknown
state or invalid turn evidence leaves that member unavailable. Only stale
activity reconciliation opts into persisted unknown states.

#### Retained peer evidence

Each complete primary catalogue publication also schedules retained peer
metadata from `StoredSessionRegistry.sweep_entries` for configured reader
pairs. An injected source with configured readers starts both sweeps after
readiness, with no default activity, history or native probes. Without those
readers, injected sources run only the catalogue refresh. Publish peer metadata
through `SourceJournal.catalogue` with the bound public session and parent IDs.
The writer retains the peer's confirmed native background membership across
metadata refreshes. Use `SourceJournal.native_provenance` for changes confirmed
by the native probe. A complete publication also seeds native sweep eligibility
from the retained entries, including older peers discovered after startup. For
peers, a matching tracker value cannot suppress the write check. Under the
generation and ownership guards the writer merges just the native result with
the current nonremoved row. Both primary and peer probes capture an
`ExecutionBasis` before reading. Pass that basis with the candidate entry in
`NativeUpdate`. Within the transaction, the writer compares the public session
identity, activity watermark and private execution revision with the current
row. Missing or superseded evidence rejects either sign of membership change.
Removal advances the private revision even if identical metadata reappears. A
`NativeCommit` includes the merged entry and whether the journal advanced. An
unchanged observation refreshes the tracker without counting a change. A
rejected publication leaves it untouched. `SweepPublication` adds these rows to
the activity, recency and native schedules only. The original writer and
stale-active repair continue to operate on primary rows alone.

Use `read_permit` at the lookup boundary and `shield_read` for the cached
loader. The permit follows a cancelled waiter's unfinished loader until it
exits. A nested cached read shares that lifetime without reacquiring the same
semaphore. The collector includes its captured source generation in secondary
cache revisions so a rejected answer cannot survive a reconnect.

`task_ownership.source_read_scope` yields a `ReadGroup` for one observer
attachment. The generation owner supplies the group to `LazyActivity` and
`SessionShowReader`. The adapters pass it to
`CachedLodyReads.read(key, group=...)`. The cache passes the explicit pair
`(group, key)` to `singleflight_task`. Two observers using the same adapter can
read the same key without sharing pending work. HTTP callers use the default
group `None`. Cancelling one waiter leaves its siblings' load running. After
the sweep tasks stop, the scope cancels and reaps only its remaining loaders
before backoff or shutdown. Cache entries remain keyed by session and revision.

For injected cached operations, supply `ReadCapabilities.for_group`. This
factory receives the generation's group and returns the complete set of
callbacks for that attachment. Bind the group when calling each shared cache.
`scoped_provider_reads` yields a frozen `GenerationReads` pairing the group
with a fresh `SessionReads` view. Each attachment has a read-only provider map.
The native and enrichment sweeps share the binding and the existing budgets.
Overlapping attachments never replace one another's callbacks. Ordinary
two-argument operations need no factory. HTTP requests use the original map.

Within `CachedLodyReads`, only the most recently started loader for a key may
publish its result. Each waiter still receives its own loader's answer. A
superseded success or failure cannot replace the newer value, extend its expiry
or restore an evicted entry. The adapter tracks one writer token per active
key, bounded by its existing in-flight limit. The winning loader drops its
token on completion or cancellation. A cancelled loader leaves no cache entry
and does not restore an older loader's permission to write.

The collector captures the secondary source generation before reading and
checks it inside the quiet activity, recency or native status transaction. Each
publication retains its provider instance and public session ID. Unsupported
reads and idle contradictions without a confirming probe defer enrichment.
Stale reconciliation remains specific to the default source. Keep
workspace-wide automation and schedule reads separate from per-session native
status.

#### Integration responsibilities

The prerequisites for
[issue #139](https://github.com/leynos/ishiban/issues/139) landed on
20 December 2026. [PR #148](https://github.com/leynos/ishiban/pull/148) closed
[#136](https://github.com/leynos/ishiban/issues/136) with durable ownership.
[PR #152](https://github.com/leynos/ishiban/pull/152) closed
[#138](https://github.com/leynos/ishiban/issues/138) with catalogue and
observation ports. Owner selection, read limits, revision checks and batch
isolation are independently testable in
[PR #153](https://github.com/leynos/ishiban/pull/153). None depends on
subsequent source supervision, board changes, coexistence rehearsals or
architecture checks.

Keep GitHub evidence behind `PullRequestLookup` in
`ishiban/pull_request_details.py` and `CollectorOptions.github_transport` in
`ishiban/collector_wiring.py`. The injected transport test in
`tests/test_collector_github_transport.py` verifies enrichment without starting
`gh`. The `ishiban/github_app_*.py` modules own installation authentication, as
described in
[Application composition and GitHub transport](#application-composition-and-github-transport).
Session readers need no GitHub credentials.

Refusal backoff ([issue #133](https://github.com/leynos/ishiban/issues/133))
belongs to [PR #156](https://github.com/leynos/ishiban/pull/156). As of
20 December 2026 that change is implemented on its branch and awaits merge.
During refusal only catalogue refresh may continue for the affected source.
Resume targeted reads on readiness and let other sources continue observing. On
that branch, `tests/test_source_read_lifecycle.py` checks isolation and
`tests/test_source_supervision_limits.py` verifies cancellation, suspension and
a single restart on readiness.

The Model Context Protocol (MCP) adapter uses the same owner selection,
unavailable outcomes and stale result checks. Keep the browser event stream and
[MCP capability matrix](mcp-capabilities.md)
aligned at integration.

The command boundary records `operation=session_binding.reserve` and
`category=identity_conflict`. Compare `workspace_tag`, `provider_tag`,
`upstream_workspace_tag` and `external_tag` to correlate failures. Each tag
uses the first 16 hexadecimal digits of a SHA-256 digest. Treat these as
pseudonymous. Preserve state and inspect the configured owner before
restarting. The literal provider in migration 0004 records an immutable
historical namespace. It must survive future changes to runtime policy.

`SessionReads.lookup` selects the registered owner for each on-demand route.
The storage adapter translates a failed ownership query to
`StorageUnavailableError`. The reader returns an unavailable result for that
member without trying another adapter. Each failed query produces one
`operation=session_binding.owner` warning with the exception class and
pseudonymous workspace and session tags. Missing or retired owners remain
silent so operators can distinguish retirement from a registry outage.

The sweep summary includes `category=foreign_owner` and `foreign_owner_count`
only when the read gate or transactional guard refuses work. Each worker counts
its own refusals for one sweep. A refused online downgrade reports
`operation=migration.0004.downgrade` and the unrecoverable count in its
exception and diagnostic. Both failures omit raw session, workspace and
provider identifiers.

The roadmap dependency graph builds prerequisite indexes and longest-path
layers within the view module. Unknown anchors do not constrain a task; cyclic
members stay in the first column. Coordinates preserve source order within each
layer. These helpers serve only the graph layout. Roadmap browser unit tests
share `tests/gist-roadmap-fixtures.ts` to decode small task sets through the
production Effect schema; the fixture is intended for graph and branch-link
tests with a single phase and step.

## Session event log

[ADR 0020](adrs/adr-0020-session-event-log.md) records the decision. The log is
a disposable mirror of the journal. Its parts are these.

- `ishiban/event_log.py` is the domain. It holds the classification rules
  (`Observation`), the `LogEntry` and `LogPage` records, the `LogQuery`
  filters, and the `LogIndexer` and `EventLog` ports. It imports no SQL, HTTP
  or serialization library. It belongs to the `log_facts` group in
  `architecture.toml`.
- `ishiban/log_wording.py` turns each `Change` into the detail text of an entry.
  It also belongs to the `log_facts` group.
- `ishiban/collector_log.py` runs the indexer for `ishiban collect`.
  `LogPacing` sets the ten-second retry and one-second idle waits.
- `ishiban/storage/event_log.py` holds `LogWriter`, the `LogIndexer`. It
  translates journal event types and turn states into domain terms and commits
  1,024 rows at a time with the checkpoint. An entry without its own repository
  or configuration shows the session's. The writer rewrites that entry's search
  document when the session's label changes. `open_log` builds both sides for
  `Store.log`, and `Store.close` releases them.
- `ishiban/storage/event_log_reader.py` holds `LogReader`, the `EventLog`. Its
  engine comes from `create_read_only_engine`, so a query cannot create or
  change the sidecar. Keep all writes in the writer.
- `ishiban/storage/log_search.py` tokenizes documents and queries for FTS5, and
  defines the table that holds them. Raise `_VERSION` in `event_log.py` when
  any index table changes. The collector then rebuilds an older index.
- `ishiban/event_log_api.py` serves `GET /api/v1/event-log`. It accepts
  `before`, `repository`, `config` and `q`, with text bounded at 256
  characters. A page holds at most 80 entries. It returns HTTP 503 with
  `Retry-After` while the index is missing or corrupt. The JSON field names
  exist only here. `ishiban/collector_log.py` and `ishiban/event_log_api.py`
  belong to the `studio` group.
- `src/ui/event-log.tsx` renders `/log`. `validate` rejects foreign, unordered
  or inconsistent frames.

The `ishiban.collector_log` logger, governed at INFO, reports
`operation=event_log.index`. When the schema version changes, an INFO record
reports `outcome=rebuilding`, `old_version` and `new_version` before the tables
are replaced. A new database starts at version zero. An `outcome=unavailable`
warning gives the error class, the last indexed journal ID (`after`), the
unreadable journal row (`journal_id`, when one row is to blame), the
consecutive attempt and the total failures. A row that cannot be decoded is
retried and never skipped. `outcome=recovered` and `outcome=caught_up` report
`indexed_through`, batches and failures. The records never carry exception text
or session identities. The API has no metrics exporter, so these counts are the
measure of retries. The `indexedThrough` field of a page shows index progress,
and `isIndexing` is true while more than one batch of journal rows is waiting.

The feature adds two dependencies. `sqlitefts` is a Python runtime dependency,
locked in `uv.lock`, and only `storage/log_search.py` uses it.
`@tanstack/react-virtual` is a browser dependency, locked in `bun.lock`, and
only `src/ui/event-log.tsx` uses it.

`tests/test_event_log.py` covers the journal-to-API path.
`tests/test_event_log_sidecar.py` covers the read-only boundary and the
worker's records. `tests/test_event_log_properties.py` generates search text,
pages and histories. `tests/event-log.test.tsx` covers the React page and frame
checks, and `tests/event-log.browser.test.ts` runs it in Chromium when
`ISHIBAN_BROWSER_TESTS=1`.

Skylos cannot follow two indirect calls here. `pyproject.toml` lists the
`LogWriter` batch methods, `_Projection` and `_Batch`, which `log_worker`
reaches through the `LogIndexer` protocol. It also lists the `_frame` and
`_entry` serializers, which Falcon reaches through `on_get`, and the `_body` and
`_relabel` helpers of the writer.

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
forwards its primary PR identity and runtime provenance. The board query applies
`public_session` once so the 100-turn preview carries its full-set count,
truncation flag and revision. These helpers serve the read-only `GET /.json`
export and do not initiate enrichment. The resource reads the Store's injected
wall clock and converts it to UTC. The pure builder requires `generated_at` and
has no clock or storage dependency. Export activity calls the shared
`runtime_evidence.effective_activity_state` rule and maps only the resulting
value into its fixed summary vocabulary. Task statuses come from `domain.py`.
Family selection and Lody URL resolution remain a presentation adapter over
public projection dictionaries. Its Python policy mirrors the browser's
`src/session-families.ts`; keep their timestamp, pending-history and tie-break
regressions paired because the two runtimes cannot share executable code. No
second typed wire record is introduced for this proof of concept under
[ADR 0010](adrs/adr-0010-domain-serialization-boundary.md). The dump's private
`_family_annotation` helper mirrors the board's root-first annotation lookup,
then checks sorted family members for a former root's saved record. Use it only
for export assembly; annotation persistence and edit targets remain with their
existing owners.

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

Both commands accept `directories: CommandDirectories | None = None`, whose
fields supply the state, configuration and cache directories. A `None`
`state_directory` is an omission marker, not a path: `select_state_directory`
is a pure query that resolves the XDG default only for `None`, while every
explicit override is returned unchanged, including a relative path. Cyclopts
renders the stated default in help text instead of `None`, and the commands
keep the recorded default in their parameter help. Do not replace the marker
with a `Path(".ishiban")` default or compare an explicit override with that
legacy path. `ishiban/xdg_paths.py` binds this same pure policy to state,
config, and cache specifications through one local selector factory; callers
should use the three named selectors rather than constructing new bindings.

The CLI queries `Path.cwd()` only when the default is selected. If that lookup
raises `OSError`, the command warns on standard error and continues without a
legacy probe. In `ishiban/workspace_state.py`,
`probe_legacy_state(cwd, resolved)` returns a typed `LegacyState`. An
unreadable marker yields `is_readable=False` and no migration advice.

In `ishiban/workspace_console.py`, `legacy_state_notice` formats the advisory
text and `announce_legacy_state` writes at most one notice to the supplied
stream. The probe inspects metadata only and never changes the selected
directory. Migration is a documented, user-invoked move in the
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

### Application composition and GitHub transport

`create_app` accepts an `ishiban.api_routes.AppConfig` or a plain asset path.
`AppConfig` carries these optional settings:

- `assets`: the browser build directory to mount at `/`.
- `workspace_slug`: the selector that replaces the store's workspace ID in
  views.
- `cookie_secret`: the signing key for interface-state cookies.
- `github_transport`: a factory for the GitHub App client that inspector title
  lookups and Studio use. Without it, those reads report `auth`.
- `cache_directory`: the root of Studio's disposable cache. Without it, Studio
  uses the XDG cache directory.
- `studio_service`: a ready `StudioService`, which tests supply with scripted
  readers. Otherwise `create_app` builds one from the other settings.

The `cookie_secret` argument of `create_app` applies only when `AppConfig`
omits one. `default_cookie_secret(cfg)` returns the configured secret, or
generates 32 random bytes when it is absent or empty; generated keys do not
survive a restart. `Lifecycle(store, readers)` runs
`store.initialize(migrate=False)` at ASGI startup. At shutdown it closes the
readers in the order given and then the store, even when one fails to close.
The readers include `AppPullRequestLookup` and `StudioService`, which release
their GitHub connections.

`CommandDirectories` in `ishiban/cli_directories.py` flattens the
`--state-directory`, `--config-directory` and `--cache-directory` options, which
`collect` and `serve` share. `working_directory` in the same module returns
`None` when the process directory no longer exists.

Modules in the `composition` architecture group, including
`ishiban.cli_directories`, may import the `github` group, as they may import
`lody`, `storage` and `studio`, because they build the client. Other HTTP
modules still receive it through the title reader.

The `github` group may also import `tasks`, which depends only on diagnostics.
Pull-request batches run through its `run_bounded_workers`, as the collector's
sweeps do.

Several groups cover the Studio. `studio` holds its service and the reads
behind its routes, `studio_http` holds the routes, `studio_providers` holds the
GitHub and Lody syncs, and `studio_workers` holds the collector's event log and
roadmap workers. The typed catalogue rows live in
`ishiban/studio_lody_rows.py`, in the `catalogue_facts` group. `storage` may
import `catalogue_facts` to persist those rows. It may not import `studio`,
`studio_providers` or the Lody decoders in the `lody_decoding` group, so the
cache cannot reach a provider.

`tests/test_app_composition.py` checks these contracts and the values that
`ishiban serve` supplies.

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

`read_pull_requests` reads URL batches of at most 40. The first batch runs
alone, then at most `BATCH_CONCURRENCY` (four) run together. Measured through
GitHub's GraphQL API on 1 January 2027, 1,000 pull requests from 93
repositories took 29 seconds instead of 84. Both used 25 points, one for each
request, although batches that run together can ask for the same default
branch. Four leaves most of GitHub's limit of 100 concurrent requests to other
clients. After a rate limit, no further batch starts. After `LOOKUP_SECONDS`
(80), unfinished batches are cancelled and finished ones are kept, so the
collector's 120-second refresh can still publish them. Results are merged in
input order.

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
and writes. `ishiban/collector_catalogue.py` builds each persisted entry through
`resolve_session_entry` from a `SessionEvidence` bundle. The collector
supplies that bundle with cached PR facts, stack facts and the default-branch
cache, and the resolver applies retention and restoration policy against
`PersistedCatalogueFacts`, which `ishiban/storage/projections.py` decodes from
the camel-case projection. `ishiban/collector_enrichment.py` owns the PR and
stack fact caches, bounded to the current catalogue; its `enrich_pull_requests`
entry point delegates URL selection, lookup and default-branch updates for the
collector, which no longer selects URLs locally. A partial GitHub lookup
retains cached workflow and branch facts for PRs without a fresh record but
clears their unverified CodeRabbit review flag. Successful sibling records
replace their cache entries. `ishiban/collector_wiring.py` owns
`CollectorOptions`, including the injectable GitHub transport, the refresh
sleep and the separate poll pacer, and the state-directory lock. Construct
`Collector.primary(store, workspace, options=...)` to pass these collaborators.
`ishiban/storage/collector_boundary.py` translates database operational
failures through `storage_call` into the neutral `StorageUnavailableError`.
`ishiban/collector_retry.py` owns the collector's bounded retry and pacing for
storage writes (generation and lifecycle, ingestion, and catalogue and health
writes) and reports bounded retry warnings. It also owns periodic catalogue
refresh pacing and retry through `RefreshLoop`. Inject the refresh callback,
sleep function and failure callback so that pacing stays independent of health
publication. `ishiban/observer_backoff.py` owns the reconnect delay between
observer generations: `ObserverBackoff` takes an injected monotonic clock and
random source, and the collector owns the sleep. It is scoped to that one
decision; storage retries keep their own 30-second cap in `collector_retry.py`.
`ObserverBackoff.outcome_counts` returns saturating, fixed-label, process-local
counts of `refusal`, `plain_exit` and `healthy_reset`, matching the
`DefaultBranchCache.outcome_counts` pattern and the ADR 0011 contract: they are
diagnostic counters, not a metrics backend. `ishiban/observer_diagnostics.py`
owns recognition of Lody's unversioned `{"type":"error"}` observer records,
such as a Streams `429`:

- `observer_error_summary` is the pure parser. It accepts only a record with no
  `version` field, so `version`ed or malformed records still reach
  `decode_event` and end the generation. From Lody's parenthesized JSON context
  it keeps only an HTTP status from 100 to 599 and an allowlisted error code,
  for example `(HTTP 429, rate_limited)`. A valid field in `streamsContext`
  wins over the same field at the top level. Everything else in the context is
  dropped, and malformed context leaves the headline alone. The headline is
  shortened to keep the whole summary bounded. An explicit `"version": null`
  decodes through `msgspec.UNSET` as a present version and is rejected, so only
  a genuinely absent version is a diagnostic.
- `LodySource` recognizes diagnostics before lifecycle decoding and yields
  plain headlines. `Collector._follow` calls
  `ObserverErrorRecorder.record_summary` to log each headline. At most once per
  60 seconds it writes the headline as the latest source error. It never
  chooses the health state: the caller passes one that its own lifecycle phase
  implies, so a diagnostic cannot promote `catalogue_ready` to `following`
  before initial reconciliation.
- `ObserverHealth` is the narrow port for that write. `StoreHealth`, in
  `collector_health`, adapts the current generation's `SourceLifecycle` and
  translates retryable storage faults to `StorageUnavailableError`. A refresh
  stores `following` just before the collector adopts it. An error that arrives
  in between is refused with `HealthWrite.superseded_by`, and `StoreHealth`
  stores it once more against that later phase. A refused write does not start
  the 60-second interval. A failed write does. A failed diagnostic write is
  logged and does not end the stream.
- `UpstreamObserverError` is the exit error raised when Lody ends the observer
  after an error record, so `observer_backoff` can wait minutes instead of the
  30-second plain-exit cap.

`ishiban/collector_health.py` owns `SourceHealth`, catalogue warnings, the
stopped-health guard and publication through the lifecycle port. It uses
`HealthReport` from `ishiban/source_health.py`. Each write supplies its own
phase and summary. `ishiban/collector.py` supervises each worker. The catalogue
reconciler and the live background sweeper use the same storage fault
translation through `storage_call` in `ishiban/storage/collector_boundary.py`.

A small shared `repository_default_branches` table carries fresh defaults as
named `SharedDefaultBranchFact` values with their wall-clock observation and
last-use times across the collector and inspector: the collector writes its
discoveries back, while the inspector only seeds its process-local memo from
the table. An inspector-first discovery stays process-local until the
collector's next refresh publishes it; bidirectional propagation would require
an inspector write that
[ADR 009](adrs/adr-0009-enrichment-command-query-boundary.md) forbids. Seeding
preserves the remaining TTL and adopts a newer shared observation; an older
observation never replaces a newer local value. The upsert keeps the newest
observation, and capacity pruning orders by last use so frequent access
protects an older observation. Defaults discovered in one batch are reused by
later batches in the same call. The collector enriches every associated PR,
including a first-seen terminal PR and a cached terminal PR whose repository
default has expired, and persists `primaryPrBaseRef`, `primaryPrDefaultBranch`,
and `hasNonDefaultPrTarget` on the session projection without adding lazy
browser lookups. GitHub lookup failures emit bounded
`GitHub PR lookup unavailable category=deadline|protocol|cli|auth|not_installed|rate_limited|http`
warnings, a partial lookup emits one
`GitHub PR lookup incomplete category=partial` warning, and an unknown default
emits one `PR target default branch unavailable category=fallback` warning per
refresh. There is no metrics or tracing backend.
`DefaultBranchCache.outcome_counts()` returns only four process-local
saturating counts with `default_branch_cache.hit|miss|expired|evicted` keys.
Reconciliation logs one cumulative, identity-free summary at INFO. The
`collect` command applies the level policy, which puts the collector logger at
INFO, and attaches one bounded stderr handler at its own boundary, so the
summary appears by default and the handler is flushed and closed on every exit
path. See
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
(a `lody session status` read when the queue reaches a recent, non-terminal
idle session, to detect remote-machine out-of-turn native background work)—to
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
quiet projection, turn, event and cursor writes in one transaction and owns the
typed committed, duplicate and declined outcomes plus generation and
duplicate-stream lookups; only these collector-owned writers reuse it. Activity
polls and family-recency sweeps use the pure candidate builders in
`ishiban/enrichment_candidates.py`. They share the collector's four-slot
semaphore with native and stale-active reads. `make_lody_semaphore` in
`ishiban/activity_enrichment.py` constructs this shared budget.
`LazyActivityOptions` carries it into owned observers; native probes use the
same semaphore, and idle-status checks acquire it for each CLI read. Both
status readers use `session_status.py` for the bounded, option-safe CLI read and
`session_status_decode.py` for identity-bound facts. Native probes retain
typed outcomes and log fixed failure categories. The candidate module's
`recency_matches_activity_watermark` check is used by candidate selection
alongside the persisted `recencyCheckedMessageAt` timestamp; a collector
restart therefore cannot mark newer catalogue messages as already checked. Its
private session ID check admits string identities consistently across candidate
selection. The storage enrichment writer shares envelope validation for
persisted observations and a private projection guard for unknown-activity and
recency commits. The guard rejects removed rows and execution watermarks that
advanced while a read was in flight. Incomplete unavailable reads cannot stop
other sweep members, and a targeted read without a latest turn cannot erase a
stored failed outcome. A quiet execution change advances `lastActivityEventId`
and makes confirmed recency provisional when it resolves activity. A persisted
`unknown` snapshot that changes turn evidence keeps the ADR 004 public
watermark but advances the private `_enrichmentEvidenceEventId` fence and clears
`recencyChecked`. `projection_evidence` validates this fence and falls back to
the public watermark for older projections. Both collector candidate types
carry the captured fence into their guarded commits. A fresh targeted read uses
a new stream identity after the fence advances. `build_targeted_envelope` in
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

Injected `CollectorEnricher` readers use the same captured evidence as owned
readers. `read_activity` accepts the session ID, public activity watermark and
private enrichment fence. `read_show` accepts the session ID, public watermark
and a `ShowReadEvidence` value containing message time, private fence and
message revision. The adapter forwards these values unchanged so tests and
alternate readers cannot bypass the production cache boundary.

A newer catalogue revision revokes a targeted read's eligibility before commit.
The guarded write preserves the latest committed title, machine and archive
facts.

The reconciler keys its bounded `LazyActivity` cache by catalogue revision as
well as session and execution watermark; a rejected read cannot be reused when
a later catalogue restores eligibility. Ordinary API lazy reads keep their
existing cache keys and TTLs. `owned_reader` opens one reader for a generation.
`reconcile_session` binds its cache key to the catalogue revision that it
captured before the storage read. On disconnect, the collector reaps an
in-flight targeted child before beginning another generation.
`ishiban/storage/enrichment_writer.py` provides the store operation. It retains
the store's write lock and transaction around the projection check and journal
write, preserves the latest committed title, machine and archive facts, and
keeps the collector generation fence. A synced targeted read without
`latestTurn` is insufficient to replace a stored failed latest turn. The pure
`reconcile_targeted_evidence` rule in `ishiban/runtime_evidence.py` returns
`None` in that case and retains each non-`None` prior machine, title and
archive value. The transaction declines that write and leaves the journal
cursor and failed outcome intact. This guard applies only to stale-active
reconciliation. Ordinary persisted observer events keep their existing merge
policy. Active observations use tuples in plans. The adapter keeps raw legacy
values outside those typed decisions instead of decoding an entire saved
projection.

`LazyActivityOptions` groups the reader's subprocess time limit and
persisted-unknown policy. It is scoped to that reader's construction; the
stale-active factory selects the policy before cache or process work begins.

`CollectorPolls.run` clears the idle catalogue rows when its generation ends.
The next generation can repair a session only after its own first catalogue.

Use
`LazyActivity.with_unknown_persisted(workspace_id, selector, executable="lody")`
only for collector polls. It accepts a persisted `unknown` observation,
whereas ordinary `LazyActivity` reads reject it. Pass `catalogue_revision` to
`LazyActivity.read_outcome(session_id, revision, *, catalogue_revision=None)`
only for reconciliation: that opt-in uses a three-part cache key and returns
typed `ObservedRead`, `IneligibleRead`, or `UnavailableRead` evidence. The
public `read` adapter deliberately collapses `ineligible` and `unavailable` into
`None` for ordinary API callers; this retained compatibility boundary means
stale-active callers must use `read_outcome` when the rejection reason matters.
Ordinary API reads retain their two-part key. Use the public `finite_timestamp`
and `epoch_ms` helpers from `ishiban/background_policy.py` and
`ishiban/live_background_probe.py` respectively for safe catalogue recency and
event time.

The collector constructs `StaleActiveReconciler` with `StaleActiveOptions`
containing the sweeper's `publication_scope`. Catalogue publication updates the
native and stale-active revisions under that one private lock before either
worker can commit another result. The collector starts its polls after the
observer is ready, wrapping them in `observed_task` from
`ishiban/task_ownership.py`: that helper starts the task, and on an unexpected
failure logs one fixed message naming the task label and exception class while
skipping cancelled tasks, so `cancel_and_reap` cannot swallow the reason.
`TargetedReader` is the protocol for a generation-owned typed reader, and
`ReaderFactory` is its zero-argument factory alias. The protocol lives in
`ishiban/stale_active_read.py` beside the outcomes that a reader returns. The
reconciler depends on the protocol; tests inject a factory. A `SessionReader`
returns typed evidence; unavailable and ineligible results have separate
aggregate counts and neither commits a projection. The reconciler passes store
calls through `storage_call`, so the poller catches only the neutral
`StorageUnavailableError`. It confirms catalogue-idle contradictions through
`lody session status` before normalizing orphaned turns; an unavailable idle
confirmation skips the write so a later poll can retry. The store composes
`StoreEnrichment` with its existing engine, write lock, and journal writer, and
`Store.reconcile_stale_observation` returns typed `Committed` or `Rejected`
results from `ishiban/storage/enrichment_writer.py`. The collaborator owns the
targeted transaction while the store remains the public API and sole owner of
those resources.

`stale_active_candidate` turns one typed `CandidateProjection` into a
`StaleActiveCandidate`, which records the expected execution watermark and
private fence. The Lody adapter `idle_session_ids` in
`ishiban/live_background_probe.py` reduces wire catalogue rows to the IDs that
`StaleActiveReconciler.note_catalogue` needs, so the wire shape stops at the
adapter. `ProjectionEvidence` and `is_stale_active_projection` decide stale
runtime policy; the storage adapter `projection_evidence` validates saved JSON
keys, including the legacy watermark through `projection_activity_watermark`.
`ReconcileStamp` captures the generation, expected watermark and time in
`ishiban/enrichment_envelopes.py`; `build_reconcile_envelope` in
`ishiban/storage/stale_reconciliation.py` reuses that value and delegates to
`build_targeted_envelope` with the `reconcile` prefix so stale reconciliation
and quiet backfills share one deterministic stream-identity builder.
`stale_active_read.py` classifies each typed read into an eligible observation
or fixed rejection reason; `stale_active_diagnostics.py` counts rejections and
logs without session identities. The reconciler retains the commit and
publication fence. It compares the catalogue revision before the read and again
inside the publication scope, so no result from an older catalogue is committed.

The guarded store write returns a typed `ReconcileResult`: `Committed` carries
the new journal cursor, while `Rejected` names one of `missing`, `not_stale`, or
`refused_preserved_evidence`. Counting each write-rejection reason separately
keeps the cause visible instead of folding it into an opaque no-op.

Search `operation=stale_active_reconcile` for one diagnostic per repair,
including an ineligible or aborted one. The fixed `unavailable`, `ineligible`,
`not_synced`, `catalogue_changed`, `rejected`, `missing`, `not_stale`,
`refused_preserved_evidence`, `committed` and `aborted` counters distinguish
rejected reads from accepted commits. `rejected` totals every declined guarded
write and is broken down by its three fixed reasons. `aborted=True` marks a
repair that raised before it could finish. The poller re-raises the defect
without logging it; the owning task's `observed_task` callback in
`ishiban/task_ownership.py` records exactly one
`operation=collector_aux_task outcome=aborted task=quiet_polls
error_class=<ClassName>`
ERROR before the reaper collects the task. These bounded counts and elapsed
milliseconds contain no session, workspace, generation, transcript, or
exception identity. Storage outages retain one fixed warning and retry at the
next slot.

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
next successful read. The sweeper owns a private lock and its
`publish_catalogue` method serializes catalogue and native publication. Load
peer rows and retained catalogue facts under that lock so the schedule includes
native commits made before publication. For complete pages,
`BackgroundTaskTracker.sources_for` previews the proposed lookup while
resolving rows. Only after all writes succeed does the tracker accept the new
membership, availability and scan progress. Partial pages exclude touched
sessions from native and stale-active polls before loading facts and retain the
last complete background lookup. A status read from an older catalogue revision
is discarded before publication. If a complete page fails to load peers or
facts, or a write fails after some rows have committed, `publish_catalogue`
invalidates the cached entries and advances the native revision. Its
`after_failure` callback advances the stale-active revision before the lock is
released and the error propagates. Both readers discard in-flight decisions
until a complete refresh supplies new candidates. On success,
`after_publish(schedule)` runs under the same lock after the sweeper records
the snapshot. The storage writer applies a native provenance change against the
current nonremoved projection inside its write transaction, preserving newer
observer title, machine and archive facts. Only confirmed persisted-idle status
can establish native background work. `background_policy.py` classifies the
decoded facts. `native_status_reader.py` owns the single bounded typed status
read, `read_native_status_outcome`, and never logs per-session failure detail;
`native_probe.py` runs one probe and logs its fixed failure category.
`live_background_probe.py` retains the current catalogue and applies guarded
membership changes. `CollectorOptions.poll_pacer` is independent of `sleep`,
which owns refresh and storage retry pacing, so polls cannot consume a retry
clock or wait queue. Tests can inject a tracker, background reader, sweeper
factory and poll pacer independently.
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
`src/board-transitions.ts` mirrors `effective_activity_state` for presentation
only. The server projection remains authoritative and the browser does not
persist that mirror.

Background probe warnings use fixed `deadline`, `protocol`, `cli` and
`unavailable` categories without exception text or identities. Schedule resets
use `catalogue_changed` or `scan_changed`; standalone bounds use `capacity`.
Tracker availability transitions warn once per unavailable interval. Each
failed native probe warns once with its category. Cancellation propagates
without a warning. The local diagnostic scope is registered in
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

Use `Store.journal("local", upstream_workspace="remote")` to bind an
`ObservationJournal` to one provider and upstream workspace. Begin a generation
before ingestion. Starting another generation supersedes only that source. The
first source generation pins the upstream workspace for the lifetime of the
instance. Original Lody calls through `Store.ingest` and
`Store.begin_generation` retain the existing workspace generation. An
additional source advances the shared journal cursor while preserving the
default generation, health state and last receipt time in snapshots and event
replay. Legacy activity and family recency workers must confirm ownership
before consulting Lody, even when it recognizes a secondary session's public
ID. Keep sidecar activity under the public session ID so identical upstream IDs
remain independent.

`checkpoint(stream_id)` returns the highest committed source sequence including
skipped snapshots, or `None` for an unseen stream. A first attachment may query
progress before registration. That read returns `None` without reserving a
workspace, because there is no position to resume. It rejects a different
upstream workspace for a bound provider with `ValueError` and never updates the
binding. `JournalWriter.ingest` fences every source, including disabled
workers, before the read-only `replay_cursor` lookup. Only a fresh event reaches
`reserve_and_translate_observation` in `storage.observation_preparation`,
which calls `storage.session_registry` to reserve public identities before
translating the upstream envelope in the projection transaction. Callers must
validate source ordering before ingestion. Resume only if the source guarantees
replay from that position. A polling source without stable positions must
reconcile catalogue facts and report gaps. Never invent a sequence or use the
workspace cursor as an upstream checkpoint.

Use the domain rule `owns_collector` in journal and presentation adapters. Every
`ValidatedEnvelope` and `JournalEvent` requires an explicit
`provider_instance`, including primary enrichment writes. Validated wire bytes
stay opaque to the policy. The storage adapter retains them even when
projecting translated session IDs.

`storage.source_fence` validates ownership inside the write transaction. Use its
`require_generation` check for token comparisons that must reject a superseded
write in either journal adapter or the shared writer. `ishiban.source_policy`
selects the shared heartbeat for primary observations and the source row for
peer observations. Pass its `receipt_target` result to `record_receipt`. The
journal calls `conflict_report` on the locked attachment before supplying any
disablement report to the writer. Only `storage.session_events` chooses the
persisted observation label. Callers inspect `reason`, `supplied` and `active`
on `SourceIdentityError` or `SupersededGenerationError` from
`ishiban.observation_journal`. An unknown generation is `None`. The adapter
constructs a separate `SourceRejection` after the command unwinds, adding its
operation and opaque provider and workspace tags. A disabled observer
attempting ingestion reports `disabled_source`, even when it supplies the
disabled generation. Handle construction, generation queries and checkpoint
reads raise typed errors without logging or counting them. Only source commands
report rejections, after leaving the transaction. These include generation
changes, ingestion, family reservations and catalogue, native status or health
publication. The default `SourceRejections` sink logs through the collector.
Pass `rejections=SourceRejections(reports.append)` to `Store.journal` to
capture counted reports for a test without replacing a global logger. Handles
share the store's counters unless given a separate sink. Rejection totals
saturate at 2,147,483,647 per store, reason and provider bucket. The first
hexadecimal digit of the source tag selects one of sixteen buckets, so totals
may include several sources. Independent source health updates emit a debug
record. Use `storage_support.downgrade_database` with an explicit target
revision for tests that exercise real Alembic migration boundaries.

The independent local journal ID is the public SSE cursor. The
workspace-filtered `read_cursor` query is shared by snapshot reads and
`Store.current_cursor`; use the latter when a caller only needs the replay
boundary, such as SSE reset validation. Metadata and durable evidence
generations remain separate during reconciliation.

`stamp_provider` records the owner of each secondary session projection in the
journal transaction. `public_provider_name` renders its private instance key as
a stable `source:` digest for snapshots, inspector detail and replay. Keep
credentials out of keys because a predictable name can be guessed.

Older sessions without either ownership field use the primary generation.
During an upgrade a named primary session can arrive before the collector names
itself. In that interval, and for numeric generation callers, require
`isPrimarySource: true` for a named primary. Once the collector provides an
identity, match it and reject conflicting flags. Reserve names containing a
colon for peer and unbound aliases. They never inherit the primary generation,
even when the two sources have the same generation number.

`ishiban/storage/session_events.unchanged_snapshot_cursor` is the exception
that keeps the journal recording changes rather than polls: a reconnect
snapshot whose only difference from the stored projection is
`lastMetadataGeneration` appends no row and returns the session's existing
cursor. A changed field, a `session.changed` event, or fresh evidence, which
always advances `lastEvidenceGeneration`, is still journalled.

The skip records a receipt in `skipped_stream_events` so the identity is not
lost. `ishiban/storage/replay.py` `replay_cursor` resolves a
`(workspace_id, provider_instance, stream_id, sequence)` key to a committed
journal row or that receipt, and both return the same cursor. This matters
because `ingest_with_retry` re-submits the same decoded event after an
uncertain acknowledgement; by then a refresh may have changed the projection,
so re-evaluating the snapshot would find a difference and restore the older
fields. A retry therefore returns the original cursor without appending a row
or re-applying stale state. The receipt carries no payload or projection and
never advances the public cursor, which `read_cursor` still derives from
`max(source_events.id)` alone.

`ishiban/source_health.py` owns the typed `HealthState`, `HealthReport` and
`HealthWrite` contracts. Its pure rules decide startup ordering,
disabled-source access and identity conflicts. `is_stale_phase` rejects a
captured `connecting`, `catalogue_ready` or `following` phase that predates the
stored phase in the same generation. A late peer `ready` envelope after
`following` still advances the receipt timestamp and source event ID when
committed. It cannot replace the phase or its diagnostic. Duplicate replay
advances neither receipt field. A stale direct health write is discarded in
full.

`SourceFence.bound_generation` reads the bound generation and
`current_generation` returns the usable generation. These queries leave
rejection reporting to the command path. `require_current_source` rejects
disabled ingestion under the transaction fence. Checkpoint lookup survives
disablement, but enrichment commits and cached activity overlays do not.
`ishiban/storage/source_health.py` applies the health decisions to storage. Its
`update_source` returns a `HealthTransition` that distinguishes stale, repeated
and changed phases. `JournalWriter.ingest` returns an internal `IngestResult`
carrying the cursor and any changed peer phase. The transaction helpers
`_start_peer` and `_write_peer_health` also return their decisions to the
journal. The lifecycle port still returns a generation, cursor or `HealthWrite`
to the observer.

`Store.journal` injects `diagnostics.report_source_transition` by default. Pass
`report_transition=` with a synchronous callable accepting a provider instance
and validated `HealthState` to record committed decisions in tests. Only the
reporter formats the collector INFO message and hashes the instance. Keep
reporters non-blocking and free of exceptions. The write has already committed
when the callback runs. A conflicting attachment reports its first `disabled`
transition before `SourceIdentityError` reaches the worker.

The journal calls `start_source_generation` under the workspace lock. On a
binding mismatch, `require_attachment` supplies facts for the conflict
decision. Only an actionable report reaches `disable_conflict`. A
`SourceGeneration` distinguishes write access from admission for live reads.
`SourceOperation` names the command for rejection diagnostics. Use
`bind_family` to reserve the child and parent together and `stream_checkpoint`
to recover the last accepted sequence for one stream.

For a collector event, assemble the projection with `with_sources` on the
writing connection after updating health. Pass that view to `finish_event`,
which only stores the supplied projection. Session projections bypass the
source query. Replay therefore preserves the health at the original cursor.

`JournalWriter.health` and `Store.health` return a
`HealthWrite(cursor, is_written)` rather than a bare cursor. `is_written` is
`False` when a stale captured phase was discarded, which left no journal row
and no cursor advance; `cursor` is then the newer phase's cursor. A caller that
needs only the cursor reads `.cursor`, and one that must know whether the state
landed reads `is_written`. `Store.health_write` is not a separate path:
`Store.health` itself carries the outcome, so no caller can silently lose it.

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

On desktop, `board-inspector.css` sizes the board route's root grid to the
dynamic viewport. The shared header takes its intrinsic height. The board fills
the remaining row and gives its main pane and docked inspector one shared
flexible row, so the table scrolls within the available height.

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

`src/ui/task-annotation-model.ts` owns pure status options, labels, parsers,
family lookups, the sibling-field merge rule, and demo copy normalization
(trimming and empty-record clearing). `src/ui/task-annotation-api.ts` owns
`persistTaskAnnotation` and timestamped demo record construction, accepting an
injected fetch implementation and clock with no React state.
`src/ui/use-task-annotations.ts` composes those units and owns the demo overlay
state. `persistTaskAnnotation` sends a typed field-specific write to the local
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
matching the live API field update contract, and stamp `updatedAt` from the
injected transport clock. These helpers are scoped to family annotation
display, not journal reconciliation or annotation migration. `TaskContextMenu`
handles Shift+F10 and the Menu key on the focused task trigger by opening the
same Radix menu used for right-click.

`ishiban/task_annotation_policy.py` owns pure annotation statuses, note bounds,
validation, stored-field edit plans (upsert, delete or reject) and the
`TaskAnnotationCapacityError` contract without SQLAlchemy, msgspec, Falcon or
SQLite imports. `ishiban/task_annotations_app.py` owns the commit use case and
`TaskAnnotationCoordinator`, whose application-owned lock serializes annotation
commits with SSE baseline registration. The commit use case checks task
existence as a precondition against the journal before writing the annotation
sidecar; because those are separate SQLite databases this is not an atomic
cross-database guarantee. The commit use case depends on narrow
`TaskAnnotationRepositoryPort` and `TaskAnnotationPublisherPort` protocols
rather than the concrete `Store`. The HTTP update validator delegates
partial-edit and empty-edit rules to `plan_task_annotation`, preserving early
HTTP 400 validation without advancing the annotation revision.
`TaskAnnotationsStore` only reads stored fields, applies the returned plan,
enforces the row cap, advances the durable revision, writes SQLite and raises
the policy capacity error. The HTTP resource translates `TaskAnnotationUpdate`
into a domain-neutral `TaskAnnotationEdit`, maps application outcomes to Falcon
responses and constructs the public HTTP annotation envelope;
`AnnotationBroadcaster.publish_committed` constructs the corresponding SSE
envelope. `SidecarDatabase` in `ishiban/storage/database.py` owns the shared
sidecar engine lifecycle, initialization guard and bounded retry for both
`ActivityCache` and `TaskAnnotationsStore`; `sidecar_database_url` derives
sibling paths and `ensure_sidecar_table` applies idempotent table creation.
Each sidecar database owns a `SidecarRetryDiagnostics` recorder (injectable
where the constructor accepts it), and `ishiban/annotation_sse.py` owns
`AnnotationBroadcaster`, bounded queues and `TaskAnnotationDiagnostics`;
`TaskAnnotationsResource` uses that broadcaster-owned recorder for capacity
diagnostics. `AnnotationStream` groups that broadcaster with its shared
`TaskAnnotationCoordinator` for one API worker.

The API worker serializes annotation commits and SSE baseline registration
under the shared `TaskAnnotationCoordinator` lock. It reads the baseline before
registering its subscriber, so a failed sidecar read cannot leave a queue
behind. The sidecar reads annotation rows and the durable revision within one
SQLite transaction for both GET routes and the SSE baseline. Every save or
clear advances that revision without advancing the observation journal cursor.
`Store` passes its injected `wall_clock` to `TaskAnnotationsStore`, so
annotation `updatedAt` uses the same controllable UTC time source as other
store writes. The sidecar logs a revision-column migration at warning level so
the default level policy reports it during both `collect` and `serve` startup.
Sidecar initialization retries and exhaustion log bounded warnings with
operation, sidecar suffix, attempt and SQLite error code, never the journal
path. The annotation API logs a capacity rejection at warning level with
workspace and limit, and one warning per overflowing broadcast with subscriber
and overflow counts and the fixed queue bound. Neither signal contains a task
ID or note. Process-local saturating counters
`sidecar_retry.<operation>.<outcome>`, `task_annotation_api.capacity_rejected`
and `task_annotation_api.broadcast_overflow_reset` use only fixed labels and
are held by owned, injectable recorder instances rather than module-level state.
`AnnotationRevisions` is specific to the browser annotation transport: it
tracks ordered SSE progress and only local responses still awaiting that
stream. Authoritative stream or baseline progress prunes those pending entries,
including clears, so tombstones do not accumulate across a long-running tab.
Live save responses require a revision even when the annotation is cleared.
`tests/task-annotation-fields.ts` is test-only: its unit and Chromium fixtures
reuse the model's partial-field merge rule.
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
  tests/roadmap-unlocks.browser.test.ts \
  tests/board-tooltip.browser.test.ts \
  tests/board-layout.browser.test.ts \
  tests/board-interface-state.browser.test.ts \
  tests/board-middle-click.browser.test.ts \
  tests/board-reveal.browser.test.ts \
  tests/issue-studio.browser.test.ts \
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
shared Nose duplication gate, Hecate and workflow/action validation. The
application requires Python 3.14 or later. Pylint's base sweep runs on managed
CPython 3.14, the selected project baseline. The DF12 Python Lints v0.4.0,
Ambrleaks, Skylos, Vulture, and duplication tools run as isolated tools on
Python 3.14.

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

`make yamllint`, part of `make lint`, checks every tracked YAML file with
`yamllint --strict` (1.38.0). `make lint-actions` validates workflow syntax
with actionlint, composite actions with action-validator, and shell scripts
with shellcheck. `make markdownlint` runs markdownlint-cli2 and the spelling
gate. Spelling uses `typos-config-builder` with scope `all`.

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
`favicon.ico`, `favicon.png`, `coderabbit-rabbit.svg` and
`coderabbit-rabbit-OFL.txt`; the sdist additionally uses an explicit source
allowlist so tests, documentation, CI configuration and private state cannot
travel. Alembic migrations remain force-included at `ishiban/migrations`.

The API test decodes both served favicons with `tests/icon_images.py`. It
checks the 180×180 PNG and every 16×16, 32×32 and 48×48 ICO entry, including
chunk checksums and the pixel count, so a valid file signature alone cannot
hide a truncated or malformed image. The helpers use only the standard library
and accept only the format of these files: 8-bit RGBA PNG images without
interlacing. Use them for other icons in that format, not as a general image
decoder.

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

Pass the store's `StoreEnrichment` scope to enrichment writers so they share
the journal transaction and write lock.

[ADR 0009](adrs/adr-0009-enrichment-command-query-boundary.md) records the
accepted POC split. Classify every new route by effect, not by HTTP method:

- A retained-data query reads committed journal rows, events, health, the
  durable cursor or browser-supplied interface state. It may overlay the
  activity sidecar but must not start an upstream child or write durable state.
- A singular bounded enrichment read may start at most one fixed, read-only
  `lody` or `gh` child and may write only the activity sidecar. A batch may
  start one child per pending member within its concurrency bound. Keep each
  route's process, output, time, cache and concurrency bounds explicit.
- Issue Studio routes under `GET /api/v1/studio/*` may read GitHub or Lody
  and update only `remote-cache.sqlite3`. The
  [Studio amendment to ADR 009](adrs/adr-0009-enrichment-command-query-boundary.md#2026-12-27-studio-read-through-cache)
  excludes writes to the journal, the activity sidecar and upstream state.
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
  events-route replay. `failing_github_client` stands in for the GitHub App
  client factory. A new boundary test should call these helpers rather than
  re-implement the spies and state capture.
- For retained-data queries, register `cmd-mox` spies for `lody` and `gh` with
  no expectations, and pass `failing_github_client()` as
  `AppConfig.github_transport`. GitHub lookups use HTTPS, so a `gh` spy cannot
  detect them. Seed a session that has a pull request, call the route, then
  assert no invocations, no client build, and unchanged journal events, cursor
  and every sidecar column.
- For GitHub pull-request lookups, pass `make_mock_app_reader` or
  `make_scripted_reader` from `tests/test_github_pr_support.py` as `transport`.
  Do not patch `build_github_app_transport`. These lookups use HTTPS, so a `gh`
  spy cannot supply their responses.
- Use `ActivityResolutionOptions` for injected clocks and pass `clock` and
  `lookup` to `PullRequestTitles` for title-cache timing and reads.
- `LazyActivity` exposes neither an adapter nor a clock, so patch it, and the
  collector, at module level as `tests/test_lazy_activity.py` does for
  `_monotonic_time` and its cache bounds.
- Keep dedicated child executables for chunking, delayed EOF, transport
  teardown, deadlines and cancellation, where command-response doubles cannot
  exercise the contract.

## Verify Issue Studio

Apply the [route rules](#enrichment-command-and-query-boundaries) when testing
a cache miss. Keep provider calls separate from cache reads and response
assembly.

- `mount_studio` in `ishiban/studio_api.py` registers the Studio GET routes
  against one service. The caller closes the service at shutdown.
- `read_cached_issue_detail` in `ishiban/storage/remote_cache_issue_reads.py`
  reads the issue, comments and extracted prompt without contacting GitHub.
- `cached_outcome` checks the watermark and supplied time. A result of
  `None` means the caller should refresh.
- `backoff_seconds` computes the retry delay from failures and the provider's
  retry advice without sleeping.
- `pick_freshness` combines sync outcomes into a freshness label and optional
  error code for the response.
- `StudioResponse` pairs the JSON payload with the read outcome so the HTTP
  adapter can distinguish absence from unavailability.

Run `tests/test_studio_http.py` to exercise all four Issue Studio routes
through Uvicorn. The opt-in `tests/issue-studio.browser.test.ts` covers the
operator workflow in Chromium.

`src/ui/page-heading.tsx` is the one capability heading for Studio pages: an
eyebrow, a level-one title, a one-sentence description, right-hand edition
notes and optional actions. Use it for every Studio page so headings stay
consistent with the shared brand bar and tabs in `src/ui/application.tsx`. Its
classes are prefixed `page-heading__` because page-scoped rules such as
`.gist .eyebrow` would otherwise override it. The Issue and Roadmap pages take
their copy from `ISSUE_HEADING` and `ROADMAP_HEADING` in
`src/ui/issue-studio/studio-headings.ts`. The board keeps its own
`.board-heading`, which follows the same layout but also carries workspace
identity and source health. Keep heading copy truthful to each page's read-only
or copy-only boundary.

Use `tests/studio_support.py` for ordinary Studio API, GitHub sync and
behavioural fixtures. It shares the GitHub App transport mock and scripts Lody
catalogues through `cmd-mox`. Keep chunking and framing tests on a real child.
Browser tests call `expectReadOnly` after their interactions, because a
component can catch a rejected request without failing the test.

Roadmap tests share `tests/studio_roadmap_support.py` for GitHub frames and a
scripted exporter, and `tests/roadmap_prompt_support.py` to serve the prompt
bank. `tests/test_roadmap_bank.py` is a state machine over saves, stale tabs
and outside edits. `tests/gist-graph.property.test.tsx` generates cyclic and
unknown requirements for the graph layout.

Studio reads share the bounded Lody process adapter with the board. They also
share `AppConfig.github_transport`, the GitHub App client factory. The Studio
calls it for its first GitHub read, and closes that client at shutdown. Without
a factory its GitHub reads report `auth`; it never looks for settings itself.
The Studio service owns its clients and cache for one API worker. See the
[cache design](studio-remote-cache-design.md).

### Service and cache

- `StudioServiceConfig`, in `ishiban/studio_config.py`, names the workspace,
  cache directory, client factory, Lody reader, clock and roadmap exporter.
  Tests replace the last four. `build_transport()` calls the client factory, or
  `unconfigured_transport` when there is none. The caller closes the client.
- `CacheClock` stamps every cache row. Use `read()`, `now_iso()` and
  `after_iso(seconds)` instead of the system time, so tests can fix the time.
- `RemoteCacheStore` owns the database file. `ensure_github_app_id` binds it to
  one App on one host, and drops all GitHub rows when either changes.
- `RemoteCacheStore.write()` opens each write transaction. It reserves SQLite's
  writer first, so a request waits for another writer. Do not use
  `engine.begin()` here: a transaction that reads and then writes fails at once
  if another request or process commits in between.
- `put_watermark` writes a watermark in the caller's transaction. Use it with
  the rows that the watermark describes. `renew_watermark` answers a 304, and
  returns False when the ETag has gone and the caller must read in full.
  `put_failed_watermark` records a failure, and drops an ETag that has gone.
- `SyncFlights` shares one running sync between requests. A request that waits
  when the cache closes receives an `InterruptedError`. Its `on_end` callback
  runs once when the sync finishes, even if every request has left.
  `StudioService` passes `log_failed_sync` there, with its own logger.
- `SyncFlights.release_when(key, parked)` lets requests leave a sync that waits
  for a permitted Lody start. They receive a `deferred` outcome while the sync
  continues. `CatalogueRefresh` owns that event. Reuse the class for a read
  that needs several Lody commands before it can publish.
- `DeferredError.retry_after` gives the seconds until a start could be admitted,
  or None when only the operator can help.
- Call `SyncFlights.reuse(key, force=...)` before starting a sync. It reads
  the watermark and returns the cached or stale outcome, or None when a read is
  due. `force=True` skips the freshness check but still respects a provider's
  backoff.
- `ReadableRepositories.listable` in `studio_responses.py` selects the cached
  rows that a workspace may list. Judge availability by those rows, not by
  everything in the cache. `LinkedRepositories` in `repository_access.py` is a
  different type: `StudioService.discover_repositories` refreshes the cached
  links and access, then returns it to classify each name by the evidence.
- `ReadableRepositories.from_statuses` builds that selection from each
  repository's access status and the two refresh outcomes. It leaves out a
  repository with a known refusal; one that has not been checked yet stays
  readable. `is_known` says whether Lody answered. A roadmap read for a missing
  name reports `unlinked` only then. Otherwise it reports `unavailable`, which
  the API returns as HTTP 503, because a failed listing proves nothing. A
  storage failure while reading access is also `unavailable`.
  `tests/test_studio_linked.py` and `tests/test_studio_roadmap_access.py` cover
  these rules.
- Apply `recovers_cache` to each public read. When SQLite reports a damaged
  file, it rebuilds the cache once and reads again. It also repeats a read
  whose cache another request replaced. A lock never discards the cache.

### Trace a Studio read

When `AppConfig.studio_service` is unset, `build_default_studio_service` in
`ishiban/api_routes.py` selects the cache directory and builds the service with
the workspace and transport factory. Construction does not refresh data.

- `read_cached_lody_catalogues` loads the workspace's dispatch choices.
  `read_cached_repositories` lists its linked repositories with access status
  and open counts. `repository_statuses` projects those rows to a map keyed by
  repository. None of these readers updates the cache.
- `IssueQueryFilters` holds optional label and text filters.
  `matches_issue_filters` applies them in memory. For example, a search for
  `#104` compares the query with the cached number, title, body and labels.
- `studio_response` combines fields with freshness, failures and sync times.
  `missing_issue_response` distinguishes a confirmed absence from an
  unavailable detail read. Neither response builder accesses storage.

The decoders prepare values without writing them. `decode_agent_configs`,
`decode_projects` and `decode_mcp_servers` turn Lody replies into
configuration, project and server rows. `issue_from_graphql_node` converts a
GitHub issue into `IssueFacts`. `decode_graphql_comments` produces
`CommentFacts`, the extracted prompt and its source comment ID.

In `ishiban/storage/remote_cache_queries.py`, `upsert_installation` records the
App installation and `upsert_repository` updates repository access and
visibility. `forget_issue` deletes one issue and its comments after GitHub
confirms absence. `touch_issue_access` advances the issue's last access time
for eviction without refreshing its contents.

### GitHub access and issues

In `ishiban/studio_github.py`, `parse_repo_slug` validates an `owner/name` pair
and returns its two lower-case parts. `StudioGitHubSync` uses the shared GitHub
App transport to refresh three kinds of cached evidence.

- `sync_installations` reconciles access to the workspace's linked repositories.
- `sync_repository_issues` revalidates the open issue list with a conditional
  REST request and fetches changed data through GraphQL.
- `sync_issue_detail` fetches one issue and its comments together. A missing
  issue clears the cached detail. A repository access error proves no such
  absence. A confirmed missing issue sets `SyncOutcome.is_confirmed_absent`. If
  a successful detail write disappears before readback, the route returns 503.
  `missing_issue_outcome` in `ishiban/studio_github_responses.py` makes this
  distinction only for issue detail after a cache miss.

In `ishiban/studio_github_selection.py`, `fetch_selected_repositories` pages
through each active installation with selected access. Its `SelectionInventory`
keeps successful repository sets separate from incomplete installation IDs and
carries the longest requested retry delay.

In `ishiban/studio_github_selection.py`, `SelectionInventory.access` combines
installation and selection evidence. An incomplete listing yields no decision
for that installation, so reconciliation keeps its last known rows.
`record_graphql_quota` in `ishiban/storage/remote_cache_repositories.py` saves
the reported balance and reset time for repositories on the installation.

### Lody reader

- `decode_machines` in `ishiban/studio_lody_decoders.py` checks the envelope
  and workspace before building typed machine rows.
- `StudioLodyReader._read_catalogue` lists and decodes every workspace-scoped
  catalogue. `list_machines` stays public for the transport framing tests.
- `StudioLodyReader.sync_dispatch_catalogues` reads the five catalogues in turn
  through `CatalogueRefresh`, because the shared Lody limit admits one command
  at a time. It stores only a complete `LodyCatalogueBatch`.
- `decode_github_repositories` validates its own envelope, because the
  repository list has a different shape from the catalogues.
- `decode_agent_roles` normalizes negative counts and revisions after it has
  checked the workspace.

### Cache replacement

- `list_cached_issues` in `ishiban/storage/remote_cache_issue_reads.py` reads
  open issues on the default GitHub host, most recently updated first. The
  optional `repository` argument limits the result to one repository.
- `ishiban/storage/remote_cache_issue_queries.py` owns issue writes and
  eviction. `write_proven_issue` checks access in the write transaction and
  refuses missing repositories and private data without proof.
  `forget_repository` removes cached issue text and sync state after access
  ends. `prune_lru_issues` evicts the least recently accessed issues above the
  cap and clears the affected list watermarks.
- `replace_lody_catalogues` and `replace_workspace_repositories` each replace a
  whole workspace slice in one transaction.
- `_insert_bounded_rows` applies `MAX_LODY_CATALOGUE_ROWS` to all five
  catalogues. An oversized snapshot raises `ProtocolError` and rolls back, so
  the last complete snapshot stays. Never store a truncated one.
- `_machine_values` and `_config_values` in
  `ishiban/storage/remote_cache_lody.py` map validated machines and agent
  configurations to SQL parameters. Each uses its own row identifier.

### Sync outcomes

- `record_sync_failure` in `ishiban/studio_lody_sync.py` updates the failure
  count and next retry time for one resource and scope. Partial access has its
  own status and stores no provider error category.
- `LodySyncTarget` binds a catalogue's watermark kind to its lifetime.
  `refreshed_lody_outcome` and `stale_lody_outcome` write the watermark. The
  failure category comes from `read_failure_category`.
- `upsert_issues` and `save_issue_detail` return `False` when they keep a
  private repository's issues out because access is unproven. Each checks
  access in the transaction that writes. `upsert_issues` checks every
  repository in the batch, and one refusal keeps the whole batch out. The sync
  then records a `not_installed` failure without an ETag.
- An installation check that cannot read every selection is `partial`. Its
  watermark holds the longest delay that any owner asked for, so later reads
  wait. A repository of unknown access forces a check before its first read.
  Proven access clears its `not_installed` failures, but not a rate limit.
- `github_app_limits.py` recognizes a `RATE_LIMITED` error in an HTTP 200
  GraphQL response. A complete response that spends the last point is still
  valid.
- The conditional list request uses `state=all`. With open issues only, a
  closure could leave the page unchanged and return `304`.
- Run `FORGET_ISSUE_SYNC` in the transaction that purges a repository's issues.
  An ETag that outlives its rows turns the next `304` into an empty list.

### Import boundary

`remote_cache_lody.py` takes its row types from `studio_lody_rows`. Storage
never imports `studio_lody_decoders`, so the Lody wire format cannot reach SQL.

### Prompt helpers

`ishiban/issue_prompt.py` holds pure text functions for untrusted Markdown.

`ishiban/issue_codex_composer.py` renders the script-default Issue-to-Codex
instructions for MCP without I/O. The browser's
`src/ui/issue-studio/prompt-composer.ts` implements the same pure contract;
`tests/fixtures/issue-codex-*` are shared golden outputs. Keep the verb,
ExecPlan, continuation, base PR, skills and bundle semantics aligned when
changing either renderer. `ishiban/studio_open_prs.py` is the sole Studio
reader for open PR heads. It reads at most three GitHub App REST pages of 100
PRs and caches them for five minutes in the API worker. A full third page marks
the list truncated. Only open same-repository heads enter the selector; forks
cannot be used as local branch refs. A failure retains a stale list and honours
rate-limit Retry-After with at least five minutes of backoff. The UI rejects
selected bases from stale or replaced lists. This small catalogue is an
ephemeral read projection, not observation evidence or journal data.
`mcp_composer_roadmap.py` owns the separate pure roadmap preview entry point;
`mcp_composer_prompts.py` owns issue prompts. `mcp_studio_inputs.py` validates
shared MCP request fields, while `studio_flights.run_logged_sync` owns
single-flight completion and redacted failure handling for Studio syncs. The
`studio_pr_catalogue` architecture group limits its reader to the GitHub
transport, cache clock, protocol errors and Studio response boundary. The
separate `studio_responses` group prevents a reverse import from the catalogue
into the service that calls it. The validated `Issue` and `CodexSettings`
records, `issue_source_body` and `skill_sentence` are shared by the default and
legacy MCP issue recipes. `mcp_composer_support.shell_quote` serves both copied
command operands and the session rename instruction.
`issue_prompt._details_spans` is local to Markdown cleanup and extraction; it
never fetches or renders a remote document. `StudioCheckbox` and
`PromptOptions` in `src/ui/issue-studio/common-controls.tsx` share labelled
choices and semantic fieldsets across Studio controls. `catalogueNotice` in
`src/ui/use-studio-read.ts` shares refusal and freshness wording across the
Studio catalogues after caller scope checks.

- `extract_combined_agent_prompt` returns CodeRabbit's combined prompt from one
  comment, or `None` when the comment has none.
- `clean_issue_markdown` prepares an issue body for a prompt.
- `extract_roadmap_anchors` returns the GIST roadmap numbers in a text.

### Browser boundary

- Read Studio data through `readStudio` in `src/studio-contracts.ts`. It never
  uses the browser's HTTP cache, rejects a response that is not OK, and decodes
  the body with the caller's Effect schema.
- `useRead` in `src/ui/use-studio-read.ts` wraps `readStudio` for a component.
  It aborts on a change of URL and never returns an older URL's frame. Use it
  for any read that belongs to the current selection.
- `src/ui/issue-studio/issue-studio.tsx` reads the workspace projections and
  chooses the repository. `Ledger` in `issue-ledger.tsx` reads that
  repository's issues and owns their filters and selection.
- In the same directory, `DispatchBuilder` in `dispatch-builder.tsx` combines
  the prompt and catalogue choices into a command to preview and copy. It never
  starts a session. `WorkContextSettings` in `work-context.tsx` disables the
  project, worktree and branch controls while a parent supplies the work
  context. Removing the parent restores the previous choices.
- `commandParents` in `src/ui/issue-studio/command-parents.ts` offers only
  sessions whose upstream identity the board proves for the original Lody
  provider and this workspace. A command copies the upstream ID. The public ID
  identifies the option in the page, and must never reach a command.
- `buildLodyCreateCommand` in `src/ui/issue-studio/cli-builder.ts` quotes every
  value for the shell. With a parent, it omits the work-context flags that Lody
  rejects.
- Each composer owns its parent choice through `useParent` in
  `src/ui/issue-studio/composer-memory.ts`, because the prompt and the command
  must agree. Pass `branch: null` to `buildStudioPrompt` and
  `promptBranchMismatch` when a parent supplies the branch.
- `useComposerMemory` in `src/ui/issue-studio/composer-memory.ts` holds drafts
  and branches by `bundleKey`: the workspace, the repository and the issues in
  selection order. They survive navigation, selection changes and the switch
  between Live and Demo, which keep separate state. A page reload loses them.

## Duplication review

The `TYPE_CHECKING` guards and annotation imports shared by collector, Studio,
API, storage and test modules have an allowance in `pyproject.toml`. Check the
exact member list there when imports change. The repeated declarations keep
runtime dependencies local to each component.

`ishiban/collector_roadmaps.py` and `ishiban/studio_execplan.py` import the
same diagnostics and error types. Keep the imports with their callers so the
background worker and the on-demand lookup can change independently.

`tests/gist-structural-references.test.tsx` and
`tests/gist-entry-tables.test.tsx` repeat the Bun and Testing Library imports
and the `cleanup` call. Keep them visible in each suite. The footer spans in
`src/ui/gist/workspace.tsx` resemble spans in the static mock-up in
`reference/`. Keep them separate, because the mock-up is not application code.

One early return in `ishiban/github_app_batch.py` resembles one in
`src/ui/gist/views.tsx`. The first classifies a GitHub batch failure and the
second picks an ink for graph text. They are in different languages, so no code
can be shared.

The React suites in `tests/session-inspector.test.tsx`,
`tests/pull-request-titles.test.tsx`, `tests/interface-state.test.tsx` and
`tests/application-feed.test.tsx` share imports and explicit cleanup. Keep
their fixtures separate so inspector unmounts, cookie writes and feed switches
can each exercise their own lifetime.

The virtual-time suites in `tests/client-recovery.test.ts` and
`tests/client-source-events.test.ts` share the controlled event source fixture.
Both import Bun, Effect, `TestClock`, `liveConnection` and the application
store directly so each test controls its own stream events and clock advances.

The catalogue and lifecycle records in `ishiban/observation.py` deliberately
mirror some fields in `protocol.py` and `domain.py`. Keep the plain application
records independent of camel-case encoding, wire versions and `msgspec`. Their
matching field names support explicit attribute conversion at the Lody and
storage edges. Recheck those allowances when either shape changes.

Migration `0004_session_bindings.py` freezes the original table definition.
Keep it independent of the matching live declaration in `storage/models.py` so
future schema changes cannot alter the result of a historical upgrade.

The spike consolidates decoded string access, UTC timestamps, session lookup,
turn-field encoding, and board selection contracts. The immutable migration
declarations are the Alembic revision header (`branch_labels`, `depends_on`) in
`0001_initial_journal.py`, `0002_repository_default_branches.py`,
`0003_skipped_stream_events.py`, `0004_session_bindings.py`,
`0005_source_replay.py`, `0006_source_health.py` and
`0007_settled_sessions.py`. Each migration must declare them, so a shared
helper would obscure each revision's identity and down-revision chain. The
remaining reviewed Nose families are explicit module imports, independent test
boundary reads, typed contract casts, Falcon injection constructors, and short
presentation or transport-state branches. The snapshot and journal record
dataclasses (`Envelope`, `JournalEvent`, `RecencyUpdate`) retain independent
validation boundaries despite their matching field shapes. The generation-owned
cache regressions share a local collector fixture for reader setup and
teardown. Their timestamp changes use the existing family test helper.

Keep the `TYPE_CHECKING` allowances limited to guards and type imports. The
store, enrichment writer and sweep form one family. Collector modules, storage
adapters and tests share other guard fragments. See `pyproject.toml` for each
exact membership list. Moving these imports into shared runtime code would
couple the sweep to the concrete writer. Recheck the whole family whenever a
member changes. Remove an allowance if its match disappears. It cannot cover
executable logic.

The Studio adds allowances for matching declarations only. They cover the
dataclass fields and type imports of `ishiban/api_routes.py`, the constructors
of `collector_health.py` and `studio_github.py`, and the imports that
`tests/studio_support.py` shares with its suites. `tests/studio_support.py`
owns the shared Studio service, client and reader, so extend it rather than an
allowance.

The roadmap adds allowances for matching imports only. `studio_roadmap.py`
shares import blocks with `pull_request_details.py` and with a family of
collector and storage modules, where the logger line matches too.
`tests/test_roadmap_cache_privacy.py` shares fixture imports and two literal
constants with `tests/test_studio_selection.py`. The modules own separate
contracts and share no executable logic, so a common import module would only
couple them. `studio_config.py` and `tests/studio_roadmap_support.py` join
existing `TYPE_CHECKING` families. The history slot tests import the owner
identity for the generation callback under the same guard. `pyproject.toml`
holds the exact members.

The separate [PR #91](https://github.com/leynos/ishiban/pull/91) allowance
pairs the two storage modules with
`tests/test_collector_enrichment_cache_fences.py` for type imports only.
Recheck that family independently when its imports change. Consult
`pyproject.toml` for the exact members of each reviewed import group.

Snapshot and cursor-only store accessors retain their own initialization and
transaction wrappers and share the cursor SQL. Transport tests share only
fetch-spy and virtual-clock ownership, keeping each failure scenario's
assertions independent. The standard test module preamble shared by
`tests/test_collector_stale_active_ready.py`,
`tests/test_github_transport_diagnostics.py` and
`tests/test_session_status_reader.py` has its own allowance; a shared import
facade would obscure which independent boundary failed. The tracker now lives in
`ishiban/background_state.py`, so its independent None guard is reviewed
against the workspace-state notice there. Expected read-failure categories are
shared by `ishiban/read_failure.py`; GitHub and Lody keep separate warning
messages and may extend categories at their own boundaries. The targeted
storage operation and reconnect lifecycle test have one exact two-file
allowance for type-checking imports only; their runtime behaviour and
dependency ownership remain independent. The enrichment commit dispatcher and
fence regression test keep their explicit writer imports under a two-file
allowance, while the sweep input/test fixture dataclasses have a named
allowance because their shared shape carries no executable logic. The owned
activity and show evidence ports share one generic adapter that binds the owned
reader's keyword-only evidence parameter, so their earlier duplication is
removed rather than excepted.

The task-annotation persistence and history test modules share only the
conventional third-party import header and the shared `journal_url` helper
import; a two-file allowance keeps their independent contracts clear. The
sidecar retry and exhaustion scenarios use one parametrized test so warning and
counter assertions stay identical across both outcomes.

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
`tests/task-tooltip-handoff.test.tsx` covers the touch, menu and unmount guards
on rendered marks, then compares them with a model over generated events.
`tests/task-tooltip-handoff.property.test.tsx` checks the controller alone.
`tests/task-tooltip-harness.tsx` renders the marks and reads the open tooltip.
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

The collector builds the journal envelope once and binds the generation and
original bytes to the write. `collector_retry.ingest_with_retry` retries only
that bound operation. It cannot consume another stream item or change the
payload. Journal deduplication handles an uncertain acknowledgement. Its
backoff is cancellable and capped at 30 seconds. The final stopped-health
diagnostic cannot replace incoming cancellation. Keep this helper at the
observer commit boundary rather than turning it into a general retry framework.
Native-child ingestion tests exercise failures before and after commit and
cancellation while the first record remains uncommitted.

A confirmed worker makes one final `stopped` write. Both `Store.health` and
`SourceJournal.health` use `storage.database.health_transaction` to acquire the
SQLite writer slot with `BEGIN IMMEDIATE` before reading the generation fence.
A deferred read can fail immediately when upgraded to a write, even under
short-lived contention. Reserving first lets SQLite apply its existing
five-second busy timeout. The generation check still rejects a replaced worker.
If contention persists, shutdown logs a fixed warning and leaves the last
committed phase intact. Keep this reservation scoped to the final health
transition and the existing activity sidecar generation barrier.

When cancellation interrupts a query after a write, the exception traceback can
keep a SQLite cursor alive throughout shutdown. SQLite can then defer the
connection close and retain the writer slot. The engine's SQLAlchemy
`invalidate` listener rolls back a cancelled transaction before the pool
discards the connection. This lets the final health write proceed while the
collector still holds the original cancellation.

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

Lody leaves the inner `sessionId`, `machineId` and `title` out of some session
changes. `decode_event` then takes the identity from the record around it, and
the projection keeps the title and machine that it already has. An inner ID
that contradicts the record is still rejected.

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

In `src/main.tsx`, the browser wires `liveFeed` from `src/client.ts` as the live
`BoardFeed` adapter and `memoryFeed` as the demo feed. The live adapter runs
the cancellable `liveConnection` Effect. Scheduled retries continue until the
owner cancels the connection; transient failures update visible transport
health. Browser-managed EventSource reconnection retains its stream, while a
permanently closed source fails the scoped connection and causes a fresh
snapshot and stream after the retry delay. Tests supply Effect's virtual clock
to verify retry and cancellation behaviour without changing production delays.
The controllable EventSource fixture is confined to this transport test and
preserves the browser's connecting/open/closed states.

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
the inspector is open. `@radix-ui/react-context-menu` and
`@radix-ui/react-dialog` are board dependencies: `TaskContextMenu` owns the
right-click menu and `TaskNoteDialog` owns the shared note dialog primitive.

The default-branch cache keeps explicit expiry pruning at each mutating boundary
(`remember`, `record_use` and `seed`) so lookups stay side-effect free. The
repeated one-line call is deliberate, and that allowance covers only this unit;
recheck it when those boundaries change.

`ishiban/github_query.py` and `src/session-cues.ts` share only a one-line null
guard. Default-branch query selection and latest-turn comparison are unrelated
surfaces across languages, so recheck that pair when either function changes
rather than adding a cross-language abstraction.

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

The session viewer has three allowances:

- `history.tsx::small` and `viewer.tsx::small` match only on a one-line `small`
  element around a middle dot. One counts loaded messages; the other names a
  repository and its activity. Recheck the pair when either line changes.
- `tests/session-directory.test.tsx::openDirectory` and
  `tests/session-history.test.tsx` match only on the `SessionViewer` render
  call. The first varies archived rows; the second builds an annotated family.
  Remove the allowance if either stops rendering the whole viewer.
- `tests/test_session_history_owners.py` and `tests/test_provider_activity.py`
  match only on their imports of the read ports. One tests history and the
  other activity for a second provider. Recheck the pair when either changes
  its imports.

`LogEntry` in `ishiban/event_log.py`, `CachedAgentConfigRow` in
`ishiban/studio_lody_rows.py`, `LazyActivityResponseOptions` in
`tests/lody_reader_fixtures.py` and `_ActivityCase` in
`tests/test_dashboard_dump_decisions.py` are similar only as lists of typed
fields. They describe unrelated records. Recheck them when fields change.

`AppBundle` in `ishiban/api_routes.py` and `SweepInputs` in
`ishiban/enrichment_sweep.py` share only the shape of typed field declarations.
Keep the two composition boundaries independent.

`tests/board-interface-state.browser.test.ts` and
`tests/event-log.browser.test.ts` repeat the Chromium harness steps. Each suite
owns its loopback server, browser session and teardown around different
fixtures. Recheck that pair when the harness changes.

## Formatted task tooltips

`@radix-ui/react-tooltip` 1.4.1 owns passive mark facts alongside the Radix
context menu for local task annotations. `src/ui/task-tooltip.tsx` owns both
the single `TaskTooltipProvider` rendered inside `BoardDisplay` and the
`TaskTooltip` wrapper applied to real marks. The provider sets `delayDuration`
and `skipDelayDuration` from the exported `TASK_TOOLTIP_DELAY_MS` (150 ms) and
`TASK_TOOLTIP_SKIP_DELAY_MS` (300 ms). Keyboard focus opens instantly. Only
pointer hover waits. Add no per-root `delayDuration` override, so every mark
shares one delay policy. `TaskTooltip` composes `Root`, `Trigger asChild`,
`Portal` and `Content` over the existing native button. There is no wrapper
element, so the mark keeps its accessible name, `data-*` identity, selection
and inspector ARIA attributes, click handler, and `rootId` ref registration.
Each `TaskContextMenu` tracks its own open state and provides it only to its
mark's tooltip. While the menu owns keyboard focus, the tooltip root closes and
its portal is absent. This prevents the tooltip's dismissible layer from
consuming the first Escape meant for the menu. A normal later focus or hover
may open the tooltip again. The private `useTooltipOpenState` and
`useTooltipPointerHandlers` hooks are scoped to this wrapper. They keep menu
suppression and pointer handoff together with the trigger handlers while the
component renders the Radix structure.

`TaskTooltipProvider` also renders `TooltipHandoffScope`, which holds one
handoff controller for the board. Radix keeps an open tooltip hoverable by
ignoring other marks while the pointer crosses the space towards its content,
so a sideways sweep would otherwise leave the old tooltip showing. The exported
`createTooltipHandoff(activeRef)` builds the controller. It is exported for its
property test; application code should reach it only through the provider. Its
contract is:

- `activeRef` holds the one open tooltip, or `null`.
- `noteOpenChange` records a mark that opens and closes any other open tooltip.
  A mark that closes is forgotten only if it is the recorded one.
- `handoffIfActive` closes a different open tooltip and opens the new mark at
  once. With nothing open it does nothing, so Radix's normal delay applies.
- `clear` forgets a mark when it unmounts, so a mark that has gone cannot
  trigger a handoff.

`TaskTooltip` decides when to call the controller. It ignores touch pointers
and always calls the pointer handlers it was given. While the mark's task menu
is open, it closes the tooltip through the same controller. It also prevents
the pointer move's default, which stops Radix from starting a delay that could
open the tooltip after the menu closes.

Use `GenerationScope = number | Collector` from `src/source-health.ts` for the
`currentGeneration` argument of `taskTooltipFacts`, `evidenceLabel` and
`markFacts`. Pass the full `snapshot.collector` on a mixed board.
`sourceFor(collector, session)` selects the owning source, including an offline
peer. Legacy sessions without a provider use the primary. An unknown peer or
conflicting ownership yields `undefined`.

`generationFor(scope, session)` returns the owning generation when known. For
example, if the primary is at generation 8 and a peer is at generation 2, the
peer's evidence uses 2. Pass a number only in an isolated primary view. A
numeric scope gives no generation for a peer. The `SourceHealth` component
takes the snapshot and browser connection separately so a connected browser can
display a disconnected peer.

`TaskTooltipFacts.title` is the trimmed title of the primary PR, which
`primaryPullRequest` selects, or the session title when that PR has none.
`isPullRequestTitle` records which one was used. `branch` and `pullRequest` are
always display text: the exported `BRANCH_UNAVAILABLE` and `NO_PULL_REQUEST`
constants name an absent value, and a task with several PRs shows the primary
number and how many more there are.

Tooltip facts are pure.
`taskTooltipFacts(family, repositoryName, currentGeneration, stack)` in
`src/ui/task-tooltip-facts.ts` reads the family's root context for the title
and workflow stage and its selected tab for activity, condition and evidence.
Workflow stage, activity, condition and evidence provenance stay independent
fields; nothing is inferred from another. `conditionOf` and
`provisionalSelectionNotice` live in `src/ui/board-model.ts`, and the inspector
reuses the notice formatter so its wording and the tooltip's agree. Opening a
tooltip makes no Lody, GitHub, recency or activity request, so it cannot move
the durable cursor, create a pulse or take over bounded enrichment. Synthetic
demo families stay outside every live read.

`BoardFilters` contains the query, activity and archive controls and an
optional provider label. `filterSessions` checks that label against the owner
of the family root (`family.context`) before applying the other filters.
Switching tabs does not change which provider owns the family.
`ProvisionalRecency` selects the two existing family recency flags for the
shared tooltip and inspector notice. Both types serve the board presentation
only and add no persisted state.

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
assertions. `tests/board-tooltip.browser.test.ts` holds the tooltip cases,
including the horizontal sweep and its computed entry animations, and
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

Use `SessionDestination` for both mark gestures and inspector links. Keep route
construction in `src/ui/session-destination.ts`. Match the family owner,
workspace and route kind before encoding either external ID. Only legacy
projections without provider metadata may infer a fallback destination.

`InspectorQueries` in `src/ui/inspector-queries.ts` owns HTTP reads and Effect
decoding for agent metadata and pull request details. Use its `AgentMetadata`
type for the decoded result. Mount `SelectedAgent` from
`src/ui/agent-details.tsx` to check support before making the request.
`InspectorCommands.refreshTitles` reports success, partial refresh,
cancellation or failure separately. The hook can still query the memo after a
refresh timeout. Closing the inspector cancels both operations. The hooks own
selection, deadlines and cancellation. Bind each result to the current
workspace, public session ID and revision. Every agent response must include a
`lastEventId` that matches the selected revision. Reject missing or stale
revisions even when the board projection predates provider metadata.

`serve` passes the marker's configured workspace selector to the snapshot API
as optional `workspaceSlug` navigation metadata. The inspector accepts a
slug-shaped selector distinct from the opaque workspace ID for HTTPS links.
Encode web IDs by role. Reject `.` and `..` as root path segments and preserve
them in a child tab query. Otherwise use Lody's workspace-qualified native
session URI. The public projection and dashboard export share
`lody_links.native_lody_url`. The browser mirrors Lody's
`packages/shared/src/session-link.ts` parser in
`src/ui/session-destination.ts`. Both native IDs must match `[A-Za-z0-9_-]+`
without percent encoding, and the entire native URI must fit 8,192 characters.
Keep the origin fixed and omit links for demo sessions. Restart the API after
updating this routing metadata.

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

Each `Application` owns one live queue. In `src/interface-state-http.ts`,
`createLiveWrites()` supplies the HTTP save adapter and the best-effort
`reportPreference` sink from `src/preference-diagnostics.ts`. The adapter
translates the response into a save status. A failed console write must never
change the result or stop the next save.

`InterfaceStateWrites(save, report)` in `src/interface-state-writes.ts` owns
ordering, pending edits and save status. Inject recording functions to test
this queue without HTTP or the console, as in
`tests/interface-state-writes.test.ts`. The React hook
`useInterfaceState(initial, writer)` accepts an `InterfaceStateWriter`.
`Application` supplies the live queue or the inert `demoWrites` writer. A
standalone `Board` also defaults to `demoWrites`. Supply `preferenceWrites`
explicitly to enable saves for a live snapshot. A synthetic snapshot always
uses the inert writer. The hook attaches a save-status listener while mounted.
Detaching lets the current request finish and pauses later requests until a
live board attaches again. Feeds call the optional
`BoardReceiver.beginSnapshot` before each baseline read, including retries.
Live mode uses this signal to discard the local override if its write has
already succeeded. That lets a fresh snapshot reflect edits from another tab. A
pending write still takes precedence even if it finishes before the response
arrives. A demo uses local controls and never attaches to the live queue.
Loading saved preferences does not enqueue a write.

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
`/api/v1/session-pull-requests?sessionId=<encoded-id>`. Append
`&workspaceId=<encoded-id>&lastEventId=<revision>` to both GETs and the
pull-request POST. Each request checks its own current session projection
before agent lookup, cache access or refresh. The revision uses
`detail_pagination.parse_event_id` to identify the selected session revision.
This check cannot freeze a session during a lookup. Keep response validation
and cancellation in the browser. Paged details expose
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
route. `src/ui/session-destination.ts` is the single canonical destination
owner for both the inspector and middle-click navigation. `SessionLink`
presents the result of `resolveSessionDestination` in the inspector.
`resolveSessionDestination` validates a session, its displayed activity tab and
workspace routing metadata; `familyDestination` supplies a family's root
context and selected member; and `openSessionDestination` is the only place
that calls `window.open`, using a blank target with `noopener,noreferrer`. Keep
these helpers scoped to Lody thread navigation, not general URL rewriting, and
reuse them instead of duplicating path or query construction. **Copy session
ID** copies the public Ishiban session ID. For the original Lody provider it
also identifies the session in the CLI. Other providers can use a different
external ID.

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
[ADR 014](adrs/adr-0014-femtologging-diagnostics-boundary.md). It owns the
first two of these, and builds the handler for the third:

- **Logger acquisition.** Call sites keep their module logger names, such as
  `"ishiban.collector"` or `"ishiban.cached_lody_reads"`, because those names
  are part of the ADR 0011 contract, but they acquire the logger through
  `diagnostics.get_logger(name)` so only the boundary imports Femtologging.
- **Level policy.** Femtologging loggers keep their own level and never inherit
  a parent's, so `configure_levels()` names every Ishiban logger: the
  collector, its enrichment, reconciliation, roadmap and event log workers, and
  the event log route at INFO, and every other logger at WARNING. The list is
  `known_logger_names()`, and both commands apply all of it. Add a new logger
  there. `tests/test_diagnostics_ownership.py` fails when a module imports
  `logging`, imports Femtologging outside the boundary, or acquires an unlisted
  name. It can read only a direct `diagnostics.get_logger(...)` call, so it
  also rejects an imported or renamed `get_logger`.
- **Handler lifecycle.** `ishiban/command_diagnostics.py` owns this part.
  `collect` and `serve` each run inside its `owned_stderr_handler()`, which
  attaches one bounded stderr handler to the Femtologging root, never on
  import. On every exit path, including a failed startup, it repeats
  Femtologging's two-second flush and then closes the handler. It starts no
  flush after five seconds, so the flushes and the close take at most about
  eight. `shut_down()` returns whether every record was confirmed, and takes a
  clock and a sleep that a test can control. After a `False` result, the owner
  writes one `Diagnostic records abandoned at shutdown` line directly to
  standard error, and waits at most half a second for room. Uvicorn sends
  SIGTERM again after a graceful stop, which would end the process before a
  `finally` block. The owner therefore closes the handler on SIGTERM and then
  lets the default action end the process, so the exit status does not change.
  A SIGTERM during the last drain waits for it. A second one ends the process
  at once. It leaves an ignored signal, or another handler, in place.

  The same module owns Ctrl+C. `ishiban/__main__.py` gives SIGINT its default
  action before the slow imports, because Python would print a stack trace
  there. `run_command()` then restores Python's own action and turns the
  interrupt into status 130. While `collect` runs, the first interrupt stops it
  and the second takes the default action. Uvicorn handles both while `serve`
  runs, so a second one shortens its shutdown and may leave status 0. Start
  commands through `python -m ishiban` or the `ishiban` script, not through
  `ishiban.cli`.

  `ishiban/board_server.py` runs Uvicorn. Its `StreamEnder` finishes every open
  `text/event-stream` response when the shutdown starts, so a new live stream
  needs no code of its own. An ordinary read still has three seconds. If it
  takes longer, the client receives status 503.
  `tests/test_serve_diagnostics.py`, `tests/test_diagnostics_process.py` and
  `tests/test_command_exit.py` check this with real processes.

  Those tests share `tests/serve_process_support.py`. `serve_command` and
  `start_collect` start a real command, and `finish` collects its output within
  a time limit. After a failure, it drains and reaps the child and keeps the
  original error. Use it for any test that stops a real command.

Design constraints that must hold:

- Third-party loggers (Uvicorn, Alembic, SQLAlchemy) stay on the standard
  library. The boundary never touches the stdlib root logger or `logging`
  itself.
- Messages are final strings. Femtologging has no `%`-style lazy formatting, so
  call sites build the text with an f-string. Guard expensive context behind
  `isEnabledFor` where it matters.
- The stream handler drops incoming records when its queue of 1,024 records
  fills. Its Python interface exposes no count of those losses or of records
  left at shutdown. The warning's `root_dispatch_dropped` field comes from the
  root logger's `get_dropped()`, which counts refusals before dispatch. A zero
  value therefore gives no guarantee that the stream delivered every record.
- `tests/conftest.py` bridges Femtologging records into pytest's `caplog`
  through `StdlibHandlerAdapter`. It wraps `caplog.at_level` and
  `caplog.set_level` so a narrowed level also governs the Femtologging loggers.
  Every read of `caplog.records`, `messages`, `record_tuples`, `text` or
  `get_records` first drains the queue, so tests need no flush or delay.
  `tests/diagnostic_drain.py` repeats a timed-out flush and fails the test
  after ten seconds, because an incomplete capture could satisfy an assertion
  that expects no record. A test that attaches its own handler must pass
  `flush_handlers` to `drain` itself. The fixture owns `capture_diagnostics`.
  Only the isolation test opens it directly to exercise two consecutive capture
  lifetimes on one worker.

### Lookup and recency diagnostic contract

[ADR 0011](adrs/adr-0011-bounded-observability-for-lookups-and-recency.md)
reconciles the PR #9 Observability warning with the accepted local-diagnostic
boundary. Table 1 is the complete warning allowlist: a warning that is not
listed here is not part of the contract. One rejected load emits at most one
warning from each module that owns a boundary. A partial GitHub App batch can
therefore emit one transport timing warning and one PR lookup warning. A failed
native probe and its unavailable retained source can also emit one tracker
transition warning.

| Owning logger                           | Condition                                                                         | Exact message                                                                                                                                                                                         |
| --------------------------------------- | --------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ishiban.cached_lody_reads`             | Admission rejects a new key; first capacity warning in the interval               | `Lody metadata unavailable category=capacity`                                                                                                                                                         |
| `ishiban.cached_lody_reads`             | A later capacity warning reports the rejections suppressed since the previous     | `Lody metadata unavailable category=capacity suppressed=<n>`                                                                                                                                          |
| `ishiban.cached_lody_reads`             | A load raises `TimeoutError`                                                      | `Lody metadata unavailable category=deadline`                                                                                                                                                         |
| `ishiban.cached_lody_reads`             | A load raises `lody.ProtocolError` or `msgspec.DecodeError`                       | `Lody metadata unavailable category=protocol`                                                                                                                                                         |
| `ishiban.cached_lody_reads`             | A load raises `OSError`                                                           | `Lody metadata unavailable category=cli`                                                                                                                                                              |
| `ishiban.session_show`                  | `session show` returns an `ok` value other than true                              | `Lody metadata unavailable category=negative`                                                                                                                                                         |
| `ishiban.board_api`                     | A board owner batch cannot be read                                                | `operation=session_binding.owners category=storage_unavailable surface=<surface> batch_size=<n> workspace_tag=<tag>`                                                                                  |
| `ishiban.session_reads`                 | An agent GET fails to read its initial projection                                 | `operation=agent.projection category=storage error=<class> workspace_tag=<tag> session_tag=<tag>`                                                                                                     |
| `ishiban.session_reads`                 | A single-session activity GET fails in storage                                    | `operation=session_activity category=storage error=<class> workspace_tag=<tag> session_tag=<tag>`                                                                                                     |
| `ishiban.session_reads`                 | A batch member's preparation or resolution fails in storage                       | `operation=batch_activity.projection category=storage error=<class> workspace_tag=<tag> session_tag=<tag>`                                                                                            |
| `ishiban.session_reads`                 | The session registry cannot resolve ownership due to a storage failure            | `operation=session_binding.owner category=storage error=<class> workspace_tag=<tag> session_tag=<tag>`                                                                                                |
| `ishiban.session_reads`                 | A history selection or confirmation fails in storage                              | `operation=session_history category=storage error=<class> workspace_tag=<tag> session_tag=<tag>`                                                                                                      |
| `ishiban.session_reads`                 | A history read misses its deadline, including the wait for a slot                 | `operation=session_history category=deadline workspace_tag=<tag> session_tag=<tag>`                                                                                                                   |
| `ishiban.session_reads`                 | Retained turns for visible history cannot be read                                 | `operation=turn_evidence category=storage error=<class> workspace_tag=<tag> session_tag=<tag>`                                                                                                        |
| `ishiban.session_reads`                 | A generation or projection check fails                                            | `operation=session_read category=storage error=<class> provider_tag=<tag> workspace_tag=<tag> session_tag=<tag>`                                                                                      |
| `ishiban.session_reads`                 | The owner read exceeds its deadline                                               | `operation=session_read category=deadline timeout=<seconds> provider_tag=<tag> workspace_tag=<tag> session_tag=<tag>`                                                                                 |
| `ishiban.session_reads`                 | An owner reader raises an operating system error                                  | `operation=session_read category=cli provider_tag=<tag> workspace_tag=<tag> session_tag=<tag>`                                                                                                        |
| `ishiban.session_reads`                 | An owner reader reports a protocol or decoding failure                            | `operation=session_read category=protocol provider_tag=<tag> workspace_tag=<tag> session_tag=<tag>`                                                                                                   |
| `ishiban.session_recency_api`           | A projection read raises `StorageUnavailableError`                                | `Session recency unavailable category=storage`                                                                                                                                                        |
| `ishiban.pull_request_details`          | A GitHub lookup raises `TimeoutError`                                             | `PR titles unavailable category=deadline`                                                                                                                                                             |
| `ishiban.pull_request_details`          | A GitHub lookup raises `msgspec.DecodeError` or `ProtocolError`                   | `PR titles unavailable category=protocol`                                                                                                                                                             |
| `ishiban.pull_request_details`          | A GitHub lookup raises `OSError`                                                  | `PR titles unavailable category=cli`                                                                                                                                                                  |
| `ishiban.pull_request_details`          | GitHub App configuration, PEM mode, or token authentication fails                 | `PR titles unavailable category=auth`                                                                                                                                                                 |
| `ishiban.pull_request_details`          | No active GitHub App installation covers the requested owner                      | `PR titles unavailable category=not_installed`                                                                                                                                                        |
| `ishiban.pull_request_details`          | GitHub installation rate limit is exceeded                                        | `PR titles unavailable category=rate_limited`                                                                                                                                                         |
| `ishiban.pull_request_details`          | GitHub HTTPS endpoint returns an HTTP or transport failure                        | `PR titles unavailable category=http`                                                                                                                                                                 |
| `ishiban.pull_request_details`          | The adapter reports a partial result                                              | `PR titles incomplete category=partial`                                                                                                                                                               |
| `ishiban.github_pr`                     | A GitHub PR batch raises `TimeoutError`                                           | `GitHub PR lookup unavailable category=deadline`                                                                                                                                                      |
| `ishiban.github_pr`                     | A GitHub PR batch raises `ProtocolError` or `msgspec.DecodeError`                 | `GitHub PR lookup unavailable category=protocol`                                                                                                                                                      |
| `ishiban.github_pr`                     | A GitHub PR batch raises `OSError`                                                | `GitHub PR lookup unavailable category=cli`                                                                                                                                                           |
| `ishiban.github_pr`                     | GitHub App configuration, PEM mode, or token authentication fails                 | `GitHub PR lookup unavailable category=auth`                                                                                                                                                          |
| `ishiban.github_pr`                     | No active GitHub App installation covers the requested owner                      | `GitHub PR lookup unavailable category=not_installed`                                                                                                                                                 |
| `ishiban.github_pr`                     | GitHub installation rate limit is exceeded                                        | `GitHub PR lookup unavailable category=rate_limited`                                                                                                                                                  |
| `ishiban.github_pr`                     | GitHub HTTPS endpoint returns an HTTP or transport failure                        | `GitHub PR lookup unavailable category=http`                                                                                                                                                          |
| `ishiban.github_pr`                     | The lookup reports a partial result                                               | `GitHub PR lookup incomplete category=partial`                                                                                                                                                        |
| `ishiban.github_app_transport`          | A GitHub App GraphQL batch completes, is cancelled, is partial, or fails          | `operation=github_transport command_class=graphql deadline_class=45s outcome=<ok\|partial\|cancelled\|deadline\|protocol\|auth\|not_installed\|rate_limited\|http\|cli\|error> elapsed_ms=<0..60000>` |
| `ishiban.github_app_transport`          | GitHub refuses a request because of a rate limit                                  | `operation=github_transport event=rate_limited retry_after_seconds=<unknown\|0..999999> remaining=<unknown\|0..999999>`                                                                               |
| `ishiban.github_app_transport`          | The one attempt after a rejected token ends (`ok` at DEBUG, `cancelled` at INFO)  | `operation=github_transport event=token_retry attempt=2 outcome=<ok\|cancelled\|deadline\|protocol\|auth\|not_installed\|rate_limited\|http\|error>`                                                  |
| `ishiban.collector`                     | A primary base ref is classified without a repository default branch              | `PR target default branch unavailable category=fallback`                                                                                                                                              |
| `ishiban.collector`                     | A shared default-branch read raises `OperationalError`                            | `Shared default branches unavailable category=storage`                                                                                                                                                |
| `ishiban.collector`                     | A shared default-branch write raises `OperationalError`                           | `Shared default branches not saved category=storage`                                                                                                                                                  |
| `ishiban.inspector_api`                 | A shared default-branch read raises `OperationalError`                            | `PR target defaults unavailable category=storage`                                                                                                                                                     |
| `ishiban.background_tasks`              | An automation read fails or its daemon is unavailable                             | `Background probe unavailable source=automation category=<deadline\|protocol\|cli\|unavailable>`                                                                                                      |
| `ishiban.background_schedule`           | A schedule read fails                                                             | `Background probe unavailable source=schedule category=<deadline\|protocol\|cli>`                                                                                                                     |
| `ishiban.background_schedule`           | A checkpoint or verification is invalidated                                       | `Background schedule checkpoint discarded category=catalogue_changed`, `Background schedule scan reset category=scan_changed`                                                                         |
| `ishiban.background_schedule`           | A standalone scan exceeds retained match bounds                                   | `Background schedule scan discarded category=capacity`                                                                                                                                                |
| `ishiban.background_state`              | A previously available source becomes unavailable                                 | `Background source unavailable category=<automation\|schedule>`                                                                                                                                       |
| `ishiban.live_background_probe`         | A native status read failed or was unusable                                       | `Native background probe unavailable category=<deadline\|protocol\|cli\|unavailable>`                                                                                                                 |
| `ishiban.observer_diagnostics`          | A Lody diagnostic record was absorbed                                             | `Lody observer error: <bounded headline>; still following the observer.`                                                                                                                              |
| `ishiban.observer_diagnostics`          | A diagnostic health write raises `OperationalError`                               | `Observer diagnostic health unavailable; continuing.`                                                                                                                                                 |
| `ishiban.observer_backoff`              | Lody refused the observer and a reconnect delay was chosen                        | `Lody refused the observer; reconnecting in <1..900> s.`                                                                                                                                              |
| `ishiban.quiet_polls`                   | A quiet-session poll could not reach storage                                      | `Quiet session poll storage unavailable; retrying.`                                                                                                                                                   |
| `ishiban.quiet_polls`                   | Lody reported a rate limit, so the queue paused                                   | `operation=quiet_poll_pause category=rate_limited pause_seconds=<n>`                                                                                                                                  |
| `ishiban.quiet_polls`                   | A quiet-session poll completed (INFO, one per poll)                               | `operation=quiet_poll kind=<activity\|background\|repair> outcome=<changed\|unchanged\|settled\|failed\|skipped\|declined> sessions=<n> elapsed_ms=<n> wait_seconds=<n>`                              |
| `ishiban.stale_active_reconciler`       | A stale-active repair completed (INFO, one per repair)                            | `operation=stale_active_reconcile candidates=<n> committed=<n> ... aborted=<bool> elapsed_ms=<n>`                                                                                                     |
| `ishiban.activity_enrichment`           | An activity poll or non-empty recency sweep completed (INFO)                      | `operation=collector_enrichment unknown_candidates=<n> recency_candidates=<n> activity_committed=<n> recency_committed=<n> elapsed_ms=<n>`                                                            |
| `ishiban.session_status`                | A confirmed-idle status probe failed or returned unusable facts                   | `Confirmed idle status unavailable category=<deadline\|protocol\|cli\|unavailable>`                                                                                                                   |
| `ishiban.collector`                     | An auxiliary collector task ended with an unexpected exception                    | `operation=collector_aux_task outcome=aborted task=<name> error_class=<ClassName>`                                                                                                                    |
| `ishiban.storage.remote_cache`          | Corrupt or schema-mismatched disposable cache file is rebuilt cleanly             | `Remote cache reset category=storage`                                                                                                                                                                 |
| `ishiban.storage.remote_cache`          | The GitHub App or its host changed, so the cache forgot its GitHub rows           | `Remote cache purged reason=identity rows=<n>`                                                                                                                                                        |
| `ishiban.storage.remote_cache`          | The cache evicted its least recently used issues                                  | `Remote cache purged reason=eviction rows=<n>`                                                                                                                                                        |
| `ishiban.studio_github`                 | The App lost a private repository, so its cached text was deleted                 | `Remote cache purged reason=access_revoked rows=<n>`                                                                                                                                                  |
| `ishiban.studio_service`                | Studio GitHub App sync fails, or reads only part of the installation inventory    | `Studio GitHub sync unavailable category=deadline\|protocol\|auth\|not_installed\|rate_limited\|http\|partial\|storage\|unexpected`                                                                   |
| `ishiban.studio_service`                | Studio Lody catalogue sync fails with a deadline, protocol, CLI, or storage error | `Studio Lody catalogue unavailable category=deadline\|protocol\|cli\|storage\|unexpected`                                                                                                             |
| `ishiban.studio_roadmap`                | A roadmap read fails before a document is available                               | `Studio roadmap read unavailable category=<deadline\|protocol\|auth\|not_installed\|rate_limited\|http\|storage\|os>[ revision=<head\|main\|release>]`                                                |
| `ishiban.studio_roadmap`                | The files beside a roadmap could not be listed; the roadmap is still served       | `Studio document listing unavailable category=<deadline\|protocol\|auth\|not_installed\|rate_limited\|http\|storage\|os>`                                                                             |
| `ishiban.studio_execplan`               | A plan lookup for one roadmap task fails                                          | `Studio plan lookup unavailable category=<deadline\|protocol\|auth\|not_installed\|rate_limited\|http\|storage>`                                                                                      |
| `ishiban.inferred_pull_requests`        | A branch lookup failed or was refused                                             | `Inferred PR lookup <unavailable\|paused> category=<deadline\|protocol\|auth\|not_installed\|rate_limited\|http\|cli>`                                                                                |
| `ishiban.collector_roadmaps`            | A pass cannot confirm every linked repository                                     | `Roadmap repository discovery <degraded\|unavailable>.`                                                                                                                                               |
| `ishiban.collector_roadmaps`            | Discovery or one repository check fails; the next pass retries                    | `Roadmap <check\|discovery> unavailable category=<deadline\|protocol\|auth\|not_installed\|rate_limited\|http\|storage\|os>; retrying next pass.`                                                     |
| `ishiban.collector_roadmaps`            | A retry could improve the export, or a later check stored its result              | `Roadmap export unavailable; retrying next pass.`                                                                                                                                                     |
| `ishiban.roadmap_exporter`              | `mapsplice` ran without a usable structured export                                | `Roadmap export rejected category=deadline\|os\|oversized\|stream\|signal\|exit\|format\|table_width outcome=final\|transient exit_code=<code\|None>`                                                 |
| `ishiban.roadmap_exporter`              | The `mapsplice` binary could not be read                                          | `Roadmap exporter unavailable category=unreadable`                                                                                                                                                    |
| `ishiban.studio_payloads`               | A stored roadmap export does not decode, so the picker has no totals for it       | `Roadmap summary unavailable category=malformed_export`                                                                                                                                               |
| `ishiban.storage.remote_cache_roadmaps` | The App cannot read the repository when its roadmap is saved, so no copy is kept  | `Roadmap export not saved reason=access`                                                                                                                                                              |
| `ishiban.roadmap_prompt_api`            | A save was stale or the configuration directory failed                            | `Roadmap prompt request rejected category=conflict\|storage`                                                                                                                                          |
| `ishiban.collector_log`                 | An event log batch fails; the same batch is retried                               | `operation=event_log.index outcome=unavailable error_class=<ClassName> after=<id\|None> journal_id=<id\|None> attempt=<n> failures=<n> retry_seconds=<s>`                                             |
| `ishiban.event_log_api`                 | The event log index becomes unreadable; repeats are not logged                    | `operation=event_log.read outcome=unavailable error_class=<ClassName>`                                                                                                                                |

_Table 1: Complete warning allowlist for lookup and recency reads._

Only the suppressed count, `pause_seconds`, the `mapsplice` exit code and the
capped GitHub GraphQL `elapsed_ms` vary. GitHub App batch timing is DEBUG for
`ok`, INFO for `cancelled`, and WARNING for incomplete or failed batches, as
checked by `tests/diagnostic_assertions.py`. It is emitted once at the shared
`GitHubAppTransport.read_pr_batch` boundary, which both `collect` and `serve`
use. One absolute 45-second deadline covers installation discovery, token
exchange, group reads, retries, and semaphore waits. A later group that
exhausts the deadline leaves earlier valid group data available. The transport
reads that deadline and the elapsed time from `TransportClocks.monotonic`.
`TransportClocks.wall` supplies epoch time for JSON Web Token claims and token
expiry; never use it for deadlines, because time synchronization can move it.
Callers with less time left pass `budget_seconds`, a duration, so that no
absolute reading crosses between clocks. `read_by_installation` in
`github_app_batch.py` owns the batch policy: it groups pull requests by
installation, applies the deadline through `BatchDeadline` and merges available
installation siblings. `GitHubAppTransport` supplies its HTTP requests, retry
and concurrency limits; `github_app_diagnostics.py` classifies their result and
records identity-free timing. A missing requested alias or pull request counts
as partial even when GraphQL returns no errors. These helpers are internal to
the App transport and are not general HTTP or telemetry APIs. A message is
built as a final f-string, for example
`LOGGER.warning(f"... suppressed={count}")`, because Femtologging has no
`%`-style lazy formatting. It carries no argument tuple or string concatenation
at the call site. The suppressed value is a positive integer: the warning that
starts a new interval either omits it or reports the count from the previous
interval. No other variable data enters a message.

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

`tests/diagnostic_assertions.py` encodes Table 1 and the redaction rules. Its
`tests/diagnostic_patterns.py` holds the messages with variable fields. A new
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
the same module implements that choice for both views. `BoardLayout` runs
`usePullRequestTitles` for the open inspector and shares its validated
projection through `InspectorDetails`. Only the heading and the matching root
mark use `useDisplayedSession` to read it. Closing the inspector cancels the
lookup and returns marks to catalogue evidence. Opening a tooltip starts no
request. Selection precedes title lookup, preventing a late prerequisite title
from replacing the chosen PR. The exact title becomes the linked heading,
followed on its line by the grey PR number, with the session title below it.
`pullRequestNumber` parses PR numbers from URLs for the heading, the PR list
and the tooltip. `src/ui/inspector-pull-requests.tsx` renders the inspector
heading and PR list. The selector's local `hasLocalStackFacts` predicate
narrows both PRs' facts to an explicit non-fork observation before either
branch identity is used. It belongs only to stack selection; unknown or missing
fork evidence cannot prove a dependency.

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
in the journal's `.activity.sqlite3` sidecar. `ishiban/storage/database.py`
defines `SidecarDatabase`, `sidecar_database_url` and `ensure_sidecar_table`:
the base class owns the shared SQLAlchemy engine lifecycle, initialization
guard and bounded retry behaviour for both `ActivityCache` and
`TaskAnnotationsStore`; the URL helper derives sibling sidecar paths, and the
table helper creates tables with SQL `IF NOT EXISTS` and bounded asynchronous
retries for SQLite busy/locked errors during initial WAL setup, allowing the
API and collector to start concurrently. Other startup failures propagate
immediately. `ActivityCache` owns only its table reads, writes, pruning and
merges, not engine lifecycle or transaction ownership. `Store.snapshot`,
`Store.detail` and `Store.events` remain raw readers. `Store.activity_snapshot`
and `Store.restore_activity` prepare API views; `Store.remember_activity`
checks an execution watermark before rebasing and caching and returns a freshly
checked view. API replay decorates its own copies, preserving the stored event
and its cursor. The sidecar uses SQLAlchemy and bounded upserts without a
journal migration. Generated cache-ordering tests vary execution watermarks and
Unicode metadata to check invalidation, metadata preservation and projection
immutability.

The sidecar base class and the journal retain separate initialization guards
because they own different engines, while sidecar subclasses share one guard
through the base class. Their short guards, explicit envelope fixtures and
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
`tests/board-feed.type-test.ts` checks that a feed receives only the methods of
`BoardReceiver`, that receivers implement the required callbacks and that
journal fields match the change kind. It also checks that board filters are
read-only. Run `bun run check:types` to compile these cases. Each
`@ts-expect-error` must correspond to a rejected operation.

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
server validates the payload at runtime.

`bun run check:types` compiles `tests/unlock-sources.type-test.ts` without
executing it. It checks that `Snapshot` defaults to `Item` and that `Judged`
preserves the member type of a detailed snapshot or a graph, with `undefined`
for an unverifiable range. It checks the read-only `Portfolio` map and all three
`Outlook` values, `Immediate`, `Ambitious` and `Ikarean`. Expected errors
reject members without a state or number, using untitled graph tasks to
describe a blocker and passing `Reckless` to either ranking entry point.

PR-title identity tests wait for JSON consumption and a task tick before
asserting that foreign workspace or session results are ignored; a matching
identity remains the positive control. The turn-transition property checks 100
generated histories of at most 30 events across four identities, comparing
every prefix against an independent last-operation model. These checks also
retain session/PR context and input immutability. The family-graph property
uses an independent transitive-reachability model for roots and exact
membership, including absent parents, cycles and paths into cycles. Its
generated graphs have one to nine nodes; explicit controls cover the edge
shapes. The collector family property in `tests/test_enrichment_candidates.py`
independently checks that reversing catalogue order preserves family grouping,
and that selected families have at least two members. The CLI lock contention
test holds real ownership, proves rejection before source reads or journal
creation, and then proves acquisition after release. Ordinary Lody responses
use the installed command fixture. The batch API tests cover malformed and
oversized request bodies, the exact UTF-8 frame boundary, and independent
member failures. The browser family tests use the collector-published
`recencyState` from snapshots; `tests/recency-facts.test.ts` and
`tests/board-families.test.tsx` verify quiet recency selection, provisional
inspector state, and that raw activity watermark fields cannot override the
published state. `tests/family-board-server.ts` serves the grouped-family
browser fixture without a legacy recency transport.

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
recency, inspector-request, observed-timestamp and roadmap-revision
cross-runtime contracts. The last one serves the real Studio route on a
loopback port, and the Bun test drives the revision picker against it. The
capture helper limits merged child output and a private POSIX FIFO to one MiB
each while the child runs, preserves the 20-second timeout, and kills and reaps
incomplete children. `tests/capture-writer.ts` writes these private contract
payloads with an explicit byte-offset loop: Bun 1.4.3's `Bun.write` duplicated
bytes under FIFO backpressure. Real-child tests exercise both size limits,
cleanup and patterned multibyte payloads through a small pipe. Callers retain
their own input fixtures and semantic assertions; these helpers serve
cross-runtime test capture, not application subprocesses. See the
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
`recencyFactsFromSnapshot` in `src/recency-facts.ts` maps the explicit
`recencyState` published by Python into `RecencyFact` values; the browser does
not compare raw `recencyActivityEventId` and `lastActivityEventId` fields. The
pure `src/recency-facts.ts` helpers keep current confirmation separate from
retained last-known history; they do not issue requests or own a cache. A child
whose root disappears remains available as a family rooted at the surviving
present-record chain.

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
on-demand activity facts continue to belong to the separate activity sidecar,
while collector enrichment writes journalled projections. The CLI argument
vector places options before `--` and preserves the exact session ID after it.
A successful show envelope must explicitly supply `latestHistoryAt`; null
confirms empty history, while an omitted field makes the read unavailable.

Collector callers package stored message time, private execution fence and
message-evidence revision in `ShowReadEvidence`. Inspector callers omit it.

`ishiban.activity_enrichment.CollectorEnricher` wires enrichment into the
collector lifecycle. `enrich_session` answers one activity poll. The CLI
collector binds `shared_budget`, so `Collector._source_tasks` skips the
`run_forever` family-recency loop. The collector cannot tell which families are
visible and starts no autonomous family-history reads. See
[ADR 0023](adrs/adr-0023-lody-admission.md).

For collectors without that binding, the retained scheduler calls `enrich_once`
to run one page of family recency. `recency_page` in
`ishiban.enrichment_selection` selects typed candidates from stored
projections. It takes an explicit start offset and returns the next one;
`CollectorEnricher` owns rotation and advances the offset after a sweep.
`catalogue_facts` in that module translates Lody wire catalogue rows into domain
`CatalogueFacts` so selection never reads protocol structs. A page is capped
at 64 candidates. `PollRoutes` limits activity polls to the providers that the
collector can read. `CollectorOptions.sweep_readers` excludes instances whose
independent observers own their reads. See
`tests/test_source_enrichment_admission.py` for mixed owners, disabled sources
and the injected collector. Family recency uses the worker's catalogue
independently of its activity capabilities. The registry still checks exact
ownership at dispatch. `ishiban.enrichment_readers` makes reader ownership
explicit with `InjectedReaderPorts`, `OwnedReaderPorts` and
`ExecutorOwnedReaderPorts`. Its `SweepReaders` value names the resolved
activity, show and idle-status ports. `create_owned_readers` builds one
`LazyActivity`/`SessionShowReader` pair on the shared Lody semaphore, while
`opened_reader_ports` resolves an `ExecutorOwnedReaderPorts` request, creates
that pair for the scope and closes only the pair it created; injected and
caller-owned ports keep their caller's lifecycle. `resolve_sweep_readers` maps
an injected or caller-owned source to `SweepReaders` without I/O.
`closing_readers` and `close_readers` close both owners through
`contextlib.AsyncExitStack` and continue past a failing close so the second
reader is still closed. `EnrichmentSweepExecutor.run_recency` executes one page
of family recency, and `enrich_activity` one activity read.

`EnrichmentSweepExecutor` in `ishiban.enrichment_sweep` orchestrates the
bounded recency workers and the single activity read. Its private
`_CountedWorker` binds one candidate processor and counts its quiet commits in
this sweep only. `run_bounded_workers` limits recency to two tasks. Recency and
the polls share the four-slot Lody semaphore, while the long-lived observer and
catalogue reads run outside it.

When a sweep is cancelled, `asyncio.gather` signals its children and may return
while some readers are still closing database connections. `cancel_and_reap`
waits for every owned task and only signals those without a cancellation
request. Reader cleanup must propagate cancellation once it finishes.

`IdleContradictionPolicy` in `ishiban.enrichment_idle` owns the
idle-contradiction policy over the domain `IdleStatusOutcome` and calls
`reconcile_idle_contradiction`, which marks contradictory activity as idle only
when a confirmed idle outcome permits it; an unavailable status returns `None`
so the candidate remains eligible for a later poll.
`EnrichmentCommitDispatcher` in `ishiban.enrichment_commits` builds targeted
envelopes and dispatches guarded activity and recency writes through
`write_unknown_activity_enrichment` and `write_session_recency` in
`ishiban.storage.enrichment_writer`; projection updates use
`apply_quiet_activity` and `apply_recency` in `ishiban.storage.projections`.
`resolve_multi_session_families` in `ishiban.enrichment_families` resolves
family groups, while store reads and guarded writes in this path cross
`ishiban.storage.collector_boundary.storage_call`, so retryable database
failures surface as `StorageUnavailableError` to `EnrichmentScheduler` or
`QuietPoller`. The writers return typed `EnrichmentCommitted`,
`EnrichmentDuplicate` or `EnrichmentDeclined` outcomes, and only
`EnrichmentCommitted` advances a sweep count. `SweepSummary` in
`ishiban.enrichment_sweep_logging` emits one identity-free aggregate record.

Status decoding returns `StatusFacts` only for a successful response matching
the requested session. `decode_status_facts_strict` in
`ishiban.session_status_decode` raises `msgspec.DecodeError` for malformed
JSON; both `ishiban.native_status_reader` and `ishiban.session_status` use it,
so malformed status JSON maps to the `protocol` failure category rather than an
unavailable read. `ishiban.session_status.read_confirmed_idle_status` returns an
`IdleStatusOutcome` whose confirmed-idle value is separate from a fixed
failure category for transport, deadline, protocol or unavailable reads. The
CLI adapter keeps the opaque session ID after `--`, so leading-dash IDs are
values rather than options, and uses the bounded JSON reader's byte and
deadline limits.

`typed_enrichment_projections` is the adapter from untrusted stored projection
mappings into selector inputs. It validates the recency watermark and checked
message-time fields so `EnrichmentProjection` carries typed values and
malformed legacy values are treated as unchecked. Keep `enrichment_candidates`
pure: it owns eligibility, ordering and contradiction policy over domain
`CatalogueFacts` and `ConfirmedIdleFacts`; `enrichment_families` resolves
present catalogue parent links deterministically and handles cycles. The
selectors do not access storage, subprocesses, or clocks. Storage writers own
transactional fences and quiet journal commits. The Hypothesis family-order
property checks order independence and excludes singleton families.
`tests/test_enrichment_candidates.py` also checks that the rotating recency
selector eventually visits every eligible candidate and that the worker pool
never exceeds its concurrency cap. The Hypothesis state machine in
`tests/test_collector_enrichment_fences.py` changes message evidence, unknown
turns, executions and generations around captured activity and show reads; an
obsolete write must leave the projection and journal cursor unchanged.

Collector enrichment passes the private execution fence into its owned
`LazyActivity` cache key. It also keys owned `SessionShowReader` reads by that
fence and the stored message-evidence revision. The revision changes on each
stored `lastMessageAt` transition, including null-to-time-to-null, and the
recency writer checks it within the guarded transaction. These private keys
prevent a long-lived cache from replaying a result rejected in an earlier
sweep. They do not change the public activity watermark or the bounded cache
policy. Injected readers take the same three arguments as owned readers:
`read_activity` receives the session ID, basis and private enrichment fence,
while `read_show` receives the session ID, basis and a `ShowReadEvidence` value
carrying message time, fence and revision. The expected fence and
message-evidence revision values carried on candidate records are opaque
storage-issued tokens: collector code forwards them unchanged to readers and
writers, and only the guarded storage writers validate them against the
persisted projection inside the write transaction. See
[ADR 0015](adrs/adr-0015-collector-enrichment-and-sse.md) for the decision.

`ishiban.bounded_batch` shares only the activity and recency endpoints' bounded
request-body decoding, frame preflight, and independent waiter start and reap.
Each endpoint still owns its response frame, member error semantics, and final
size check. Session-show subprocess ownership remains with `SessionShowReader`.

The browser no longer owns unknown-activity or family-recency request queues.
The collector journals activity enrichment and any recency results from the
retained scheduler. The CLI leaves that scheduler off, so a family's recency
can remain provisional. The legacy activity and recency HTTP routes remain
bounded on-demand interfaces. See
[ADR 0015](adrs/adr-0015-collector-enrichment-and-sse.md) and
[ADR 0023](adrs/adr-0023-lody-admission.md).

The temporary Skylos entry for `StoredSessionRegistry.owner` has been removed.
The owner lookup is now reachable through the session query adapter. Keep that
path covered by the ordinary dead-code gate.

The dead-code configuration records the batch handler's exact bounded decoders
and msgspec request type as runtime entry points; Falcon dispatch is not
propagated by Skylos.

Skylos 4.33.2 also treats a public method as live when a document names it. It
skips each document over 300,000 bytes, which includes this guide, and stops
after 2,000,000 bytes in total. Do not rely on that rescue. If a method that
the code reaches is reported, add an exact entry point with its caller.

Falcon dispatches `SessionActivityResource.on_get` dynamically. Both routes call
`ishiban.activity_api._activity_session_id` to validate the session ID, so
Skylos needs that exact entry point.

Skylos cannot follow `PollGate._before_start` through its context variable to
`PollAttempt.admit` or the two capability checks through `QuietScope.routes` to
`PollRoutes.supports`. Only those two methods are registered for these paths.

Collector enrichment reaches `EnrichmentSweepExecutor.run_recency` through
`CollectorEnricher._executor`; the sweep gives its counted workers to
`run_bounded_workers`. `LazyActivity` gives its clock and loader to
`CachedLodyReads`. Skylos does not follow these factory, callback and async
context-manager edges, so the exact live symbols are registered as entry points
with their callers in `pyproject.toml`. The configuration does not accept other
symbols by name. `EnrichmentSweepExecutor` also reaches the split per-candidate
units `_enrich_recency_one`, `_read_activity_observation` and
`_read_recency_metadata`, `IdleContradictionPolicy.resolve`,
`EnrichmentCommitDispatcher.commit_activity` and `commit_recency`, and
`SweepSummary.log` through those workers and scopes; register them with the
same exact-symbol policy if Skylos reports them.

The roadmap feature registers five exact symbols. Falcon's `RoadmapPrompts`
handlers reach `_respond`, `_save`, `_submit` and `_preview`, and
`ResolutionPorts.refresh` reaches `SharedPublications.lookup` through a
protocol. Register another only when Skylos misses its caller, and name that
caller in the `reason`.

The batch decoder and preference endpoint share
`request_body.read_bounded_body`, which accumulates HTTP bodies only. Each
caller supplies its own byte limit and diagnostic and owns JSON decoding. This
helper is restricted to bounded JSON API requests; CLI transport ownership
remains separate. `request_body.is_json_content_type` accepts
`application/json` in any letter case, with or without parameters such as
`charset`, and refuses other JSON media types. Semantic cue comparison stays
separate from animation mutation, with a single unchanged-object fast path
before comparison. Queue-bound tests share their fake-service setup; browser
batch tests share controlled board setup. Batch API tests reuse session seeding
and cache setup from `tests/batch_activity_support.py` and retain independent
assertions.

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
`storage.database.SidecarDatabase` owns sidecar engine lifecycle and
initialization, while `storage.activity_cache.ActivityCache` owns only its
table reads, writes and merges. The pure helpers are confined to this
derived-runtime feature.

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

`PullRequestTitles` accepts optional `clock` and `lookup` dependencies. An
omitted `clock` resolves at construction to the monotonic clock, and an omitted
`lookup` reports `auth`. The reader owns no GitHub client. In
`ishiban/github_app_lookup.py`, `AppPullRequestLookup` builds one for its first
lookup, reuses it and releases it in `close()`. It gives all batches of a
lookup one 19-second budget. That ends before the reader's own 20-second limit,
so installations that have finished are returned rather than cancelled.

A rate limit ends both loops for that PR lookup. `read_by_installation` stops
requesting installation groups and `read_pull_requests` stops requesting URL
batches. Both retain usable aliases, including data in a partial GraphQL
response. A rate limit takes precedence over earlier failures so the outer loop
sees the stop signal. Other failures still allow later batches to run. The
lookup returns immediately without sleeping or retrying within the call. A
separate refresh has its own deadline. The internal `_batch_result` helper
assembles installation results only for this lookup. Both the Studio and PR
readers use `has_rate_limit_error` for explicit GraphQL refusals and secondary
rate limits in decoded error messages. `_read_forbidden_payload` reads only
HTTP 403 responses without a zero quota header or retry delay, under the 256
KiB authentication body limit. A malformed or oversized envelope leaves the
response classified as a denial. A broken 403 stream preserves the
authorization failure with the read error as its cause. Cancellation still
propagates. The synchronous `is_rate_limit_response` checks the status, headers
and optional envelope without accessing the stream. The PR decoder uses
`pr_quota_refused` to recognize errors accompanied by zero remaining points.
Only the transport logs a refusal and raises when no PR data survived.

In `github_app_auth.py` and `github_app_transport.py`, await
`raise_for_status`. It awaits `_raise_rejected_response`, which uses
`read_bounded_body` with `MAX_AUTH_RESPONSE_BYTES` when the headers leave a 403
unexplained. `_batch_result` replaces `raise_if_no_accessible_data`, and
`has_rate_limit_error` replaces `_is_refused`. For tests of URL batch ordering,
use `scripted_batches` from `tests/github_lookup_support.py` to place a failure
among successful batches.

`AppConfig.github_transport` supplies the client factory. `serve` binds it to
the `--config-directory` option and the process environment, `create_app`
creates the lookup, and the application lifecycle closes it. Neither reads
settings nor resolves a default configuration directory before the first lookup.
`read_pull_requests` likewise requires a `transport` and never builds one.
`unconfigured_transport` stands in when a collector or reader receives no
client, so a missing client cannot fall back to ambient settings. `refresh` is
the explicit command that performs the bounded lookup, writes the memos and
returns `TitleRefresh`; `read` and `stack_for` are read-only queries that never
perform I/O, prune or change recency. The default-branch memo is a separate
`InspectorDefaults` wrapper with seed, record-use, remember and get operations;
`PullRequestTitles` exposes only the purpose-shaped `default_branch` lookup.
The lookup deadline, positive and negative TTLs, partial-result diagnostics and
successful sibling results remain owned by this reader. These Python
dependencies are not new CLI or browser settings.

`ActivityResolver.resolve_and_remember_activity` takes frozen
`ActivityResolutionOptions` for known-result retrieval and an optional
`clock_ns` callback. The callback returns epoch nanoseconds, floored to integer
milliseconds only after a valid activity read. Omitting it retains the
call-time system wall clock, separate from the reader's monotonic TTL clock.
Both single and batch lookups share this internal options record. The HTTP
request format, journal ownership and cache expiry remain unchanged.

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
entry without touching least recently used (LRU) order or deleting an expired
entry; the explicit refresh command still uses `fresh_cache_entry` to touch and
prune.

`cache_entries.fresh_cache_entry` shares only monotonic expiry and LRU touch
behaviour between activity and PR-title lookups. Each adapter retains its own
keys, entry payloads, clocks, positive/negative TTLs, capacity and async work.
A cached unavailable payload remains distinct from a missing or expired entry;
this helper is not a shared service lifecycle or persistence abstraction.

Visible history follows the owner route of the other live reads.
`history_facts.SessionHistory` is the provider-neutral result and
`is_valid_history` its identity, count and text-size check.
`lody_history.LodyHistoryReader` holds the Lody arguments, output limits and
wire format, and verifies the upstream workspace. A second provider supplies
its own reader as `ReadCapabilities.history`; it receives the external session
ID and returns facts with that same ID. `SessionReads` checks the ID and fences
the connection before `session_history.SessionHistoryReader` substitutes the
public ID. A missing owner or capability never reaches another provider.
`session_conversations.SessionConversations` then joins the retained turn facts
and rechecks the board revision and connection generation. It returns a
`Conversation`, the confirmed history with its turn evidence, only after that
recheck, so an unconfirmed result has no path to a response. It imports no HTTP
or storage adapter; reuse it wherever a whole conversation is published.
`SessionHistoryResource` parses the request, checks the workspace, calls
`forget` for `refresh=1`, maps the status and renders. It publishes the board
workspace and these outcomes:

- HTTP 200 for messages, or for a verified empty history without entries;
- HTTP 404 for an absent session or one without a registered owner;
- HTTP 409 when the workspace, revision or source connection changed;
- HTTP 501 when the owner offers no history; and
- HTTP 503 for an outage, a missed deadline, an invalid response or a storage
  failure while joining retained turns.

`hasMore` tells the browser whether older messages were left out. `total` is
null when the provider cannot count the conversation, as Lody cannot for a
session on another machine. Never use a missing total to reject a reply. If an
earlier Lody release omits `hasMore`, the adapter compares `total` with
`returned`; a reply with neither is invalid.

`history_facts.py` holds `msgspec` structs rather than dataclasses because the
Lody adapter decodes wire messages straight into `HistoryMessage` and
`HistoryAuthor`, the reader replaces the session ID with
`msgspec.structs.replace`, and the route encodes entries with
`msgspec.to_builtins`. A second set of types would only copy these fields.
Every provider must fit the four-mebibyte history budget before caching. The
check counts the encoded envelope and each escaped entry, including identities
and author metadata. It also caps each message at 256 KiB of UTF-8. The adapter
applies the same four-mebibyte ceiling to the raw CLI reply.

`SessionHistoryReader` allows two concurrent reads, separate from the budget of
other live reads. One 30-second deadline covers both the wait for a slot and
the read. `read` looks for a cached reply before it waits, so two slow
providers cannot delay a cached conversation. A read that waited for a slot
checks the revision, the connection and the cache again before it asks the
provider. `SessionReads.isolated(slots=..., timeout=...)` derives that separate
budget while sharing ownership, fences and events; reuse it when an operation
must not take permits from the other reads. The reader owns a `HistoryCache`
from `history_cache.py`, which keeps eight replies for fifteen seconds each and
needs no other session service. The reader decides what may be cached and
reports each reply that a new one displaces. The key includes the owner and its
connection generation, so a rebound or reconnected session never reuses earlier
messages. Its timer callback retains only the selection key and expiry, never
message text. `read` is a cached query: it may fill this in-memory cache, but
it writes nothing to the journal or the activity sidecar. The route calls the
separate `forget` command for `refresh=1`, which drops the cached entry and its
timer and stops a load that is already running from filling the cache. LRU
eviction also cancels displaced timers. The constructor takes the cache clock, a
`TimerScheduler` for expiry and the deadline. The scheduler receives a delay
and a callback and returns an `ExpiryTimer` with `cancel`; it defaults to the
running event loop's `call_later`. A test that injects the clock must inject
the scheduler too, so that both follow the same time. `LodyHistoryReader`
accepts a replacement for its bounded CLI runner. The reader tracks only the
two concurrent load tokens allowed by its semaphore and lets the newest read
for a key populate the cache.

The worker queries retained turn rows for at most 250 explicit visible
`author.turnId` values, scoped to the selected workspace, session and board
revision. After the query it checks the revision again on either side of the
owner and generation lookups. A two-mebibyte UTF-8 budget bounds the combined
requested IDs. The lookup returns typed turn facts and sorted IDs that cannot
be resolved uniquely. An exceeded ID, byte or row limit suppresses all
requested IDs. The route publishes these IDs as `undecoratedTurnIds`, and the
browser rejects them before considering even current public turn facts, then
matches remaining rows by exact user or assistant turn ID. It never infers
outcomes from message text. This query serves only the selected session viewer
and does not mutate the journal. `turn_fields.encode_turn_fields` is the only
encoder of the public turn shape. It omits a duration that JavaScript cannot
represent. For existing projections, the browser omits unsafe integer durations
during decoding without changing the journal. The encoder also bounds failed
errors and, on request, preserves an empty stored error. The projection writer
stores its output, which snapshots, replay and session detail serve unchanged,
and the history route calls it to render retained turns. It performs no
database access; do not write a second turn encoder.
`storage.turn_evidence.StoreTurnEvidence` is the read-only handle for these
exact-ID lookups. `Store` attaches it as `store.turn_evidence`, as it does
`store.enrichment`, so the history reader has its own boundary without adding a
public method to `Store`. The module function `read_turn_evidence` takes an
open connection and decodes scoped rows. For these lookups, `history_facts.py`
owns the ID and byte limits in `check_turn_scope`, the query's row allowance in
`turn_row_budget` and the ambiguity and completeness rules in
`attribute_turns`. Pass the count with the lazy candidates so an incomplete
lookup can discard the rows before decoding them. In `ishiban/domain.py`,
`Turn` declares `frozen=True`. Build a new `Turn` when the facts change.

The handle's `read` method checks initialization, opens one read transaction
per lookup and raises `StorageUnavailableError` when the journal cannot be
read. Reuse it only for the session history reader. Its
`history_facts.TurnEvidence` result carries typed `domain.Turn` facts by turn
ID, the IDs to leave undecorated and the limit met, if any. It logs nothing
itself. `session_conversations.TurnEvidenceReader` is the port that the service
depends on, so a test can supply another source of retained turns. The
conversation uses the reader’s `deadline_seconds` as one budget for the whole
operation, including the evidence join and final confirmation. Timeout returns
an unavailable result without any conversation text.

The browser side lives in `src/ui/session-viewer/`. `application.tsx` mounts
`SessionViewer` from `viewer.tsx` at `/studio/sessions`. The page reads one
snapshot, searches it locally by repository, title, branch and session ID, and
reads no conversation until the operator selects a session. **Refresh
sessions** remounts the list and clears the selection. The modules divide the
work as follows:

- `history-frame.ts` holds the request and acceptance policy. `HistorySchema`
  decodes a reply. `acceptedFrame` then rejects a foreign workspace, session or
  revision, more entries than `total`, or more than 250 entries. `historyUrl`
  keeps the session ID in the query, because an ID can contain a slash.
- `history.tsx` renders `Conversation`. It sends no request for a session whose
  `supportedActions` lack `history`, and explains whether the owner is missing
  or offers no history. Message text and turn errors render literally, never as
  Markdown or HTML.
- `history-rules.ts` is pure. `matchingTurn` finds the turn that a message
  names, and `historyNotice` explains why a session offers no history.
  `tests/session-history-rules.test.ts` covers both.
- `demo-history.ts` builds the two illustrative messages for a Demo session.
  Demo sends no history request.

The page tabs, including **Sessions**, belong to the shared header in
`application.tsx`, whose styles are in `src/ui/app-header.css`. The inspector
hook and board tooltip tests share the refresh and details responses in
`tests/inspector-fetch-fixture.ts`. Keep other fetch protocols in their own
fixtures.

`tests/session_history_support.py` is the test seam for history reads. It binds
a scripted provider to the original or a peer owner and drives the cache's
clock and timers together with `FakeTime`. Use it instead of patching the
reader.

`SessionActionSchema` in `src/contracts.ts` lists `history` beside the other
owner actions. `TurnSchema` carries the optional `assistantTurnId` and
`durationMs`, so the viewer can match a message by either turn ID and show how
long the turn took.

Python Syrupy snapshots use `.ambr`; Bun snapshots use `.snap`. Pytest ignores
the Bun extension during unused-snapshot discovery, while both runners retain
their own snapshot assertions and unused Python snapshot checks.

Replay, inspector revision and turn-page reads share the bounded decimal parser
`detail_pagination.parse_event_id`. The module also owns continuation encoding
and identity validation for session-turn pages. Version 2 hashes a structured
workspace/session pair and carries an event ID plus rank within that event's
turn group, so token size ignores identifier length. `storage.reader` counts
that rank under the same SQLite transaction and collation used by the ordered
100-turn page. Continuing scans from the event ID and skips the rank, which can
shift under concurrent writes; version 1 tokens require a first-page restart.
`Store.detail` owns its read transaction, and the Falcon route maps malformed
cursors to HTTP 400. The cursor is a position in current materialized state,
not a replay cursor or frozen snapshot.

`public_projection.public_session` is the sole transport copy boundary for
active-turn previews and explicit recency state. It runs after activity sidecar
overlays in snapshot, detail, SSE, and single and batch activity responses. It
selects a stable 100-turn preview and derives exact count, truncation, and a
full-set digest from user turn identity, state, and error. It also publishes
`recencyState` through `recency_state` in `ishiban.enrichment_candidates`, so a
missing `recencyActivityEventId` or moved execution watermark publishes
`pending` rather than leaving the decision to the browser. Stored projections
and sidecar cache entries stay complete. This response bound does not limit
private JSON, SQL decode work, process memory, or individual field byte length.
See [ADR 006](adrs/adr-0006-public-turn-previews-and-cursors.md) for the
trade-off and reuse scope.

`tests/board-fixtures.unknownRuntime` supplies only the shared unknown activity
fields for board pulse and client retention tests. Each test keeps its own
collector metadata, revision transitions, and assertions. It is not a general
session or catalogue fixture.

## Board feed and replay

`src/board-feed.ts` defines the feed contract and owns the board store.
`src/memory-feed.ts` replays a finite sequence without a network connection.
`src/ui/application.tsx` selects the feed and manages subscriptions for each
mode. `src/session-cues.ts` derives quiet baselines and expiring cues from
committed facts and the supplied time.

Use `BoardFeed` to deliver a baseline and ordered changes to a `BoardReceiver`.
The function returns a disposer. The live adapter owns HTTP, Effect decoding,
server-sent event (SSE) identifiers, retries and cleanup. A result with
`ok: false` from `journal` means replay must stop until a new baseline arrives.
The live adapter closes the stream and requests a fresh snapshot. A duplicate
returns success without publishing a new view. Annotation baselines and writes
have their own revision sequence and never advance the observation cursor.

Use `memoryFeed(snapshot, changes)` for finite simulations and the
deterministic demo. An invalid change stops that sequence. Start another replay
with a fresh snapshot to test recovery. Keep browser imports out of
`board-transitions.ts` and inject time into `cuesForSnapshot`. Run
`bun --config=/dev/null test tests/board-transitions.test.ts` to exercise these
policies without the normal browser fixture.

The browser console is the diagnostic sink for replay and preference writes.
These failures can occur while the local API is unreachable. Reporting them
locally avoids a second failing request and keeps browser state off the server.
Femtologging handles Python diagnostics in the server and collector.

For each retry scheduled by Effect, inspect the one-based `attempt` in the
console. `board.reconnect` distinguishes `snapshot_unavailable`,
`snapshot_invalid` and `stream_closed`. Cancellation and the browser's own
EventSource retries do not count as application retries. A `board.replay`
warning pairs a fixed `ReplayFailure` category with the attempt and a cumulative
`count` for that category. Both counters saturate at 2,147,483,647 and start
afresh for each live connection.

The client reports malformed frames, explicit resets, mismatched stream
cursors, foreign workspaces, mismatched session IDs and mismatched event
revisions. It omits payloads, workspace identifiers and free-form errors. The
in-memory feed reports the rejection in its connection status and also checks
numeric cursors directly. Older and duplicate cursors are valid replay and
cause no warning.

Preference writes report `interface_state.save_failed` in the browser console
with `http_<status>` for an unsuccessful response or `network` for a rejected
request. Enable debug output to see `interface_state.queue` with `paused` or
`resumed` when a live board detaches or attaches with queued edits. These
diagnostics omit preference values, cookies, response bodies and error text.

The footer shows preference save progress and failure. A failed preference
request has no automatic retries. A subsequent edit submits the latest complete
preference pair.

## Parent identity in command previews

Both Studio composers pass the command builder a list of `CommandParent` values
from `src/ui/issue-studio/command-parents.ts`. Never pass it board sessions.
The generated command runs against the original Lody provider and the board's
workspace, so `commandParents` publishes an upstream ID only when the session's
owner and navigation route prove that scope. Projections that predate every
provider field keep their public ID. Permission to open a session does not
establish a parent.

`matchingSessions` returns every active session in the repository, comparing
names without case because GitHub does. It supplies roadmap activity.
`repositoryParents` narrows that list for commands. Reuse these for any new
composer. Shell quoting stays in `cli-builder.ts`.

## Roadmap backend

Hecate checks five groups in `architecture.toml`. Each group can import its own
members. The following list gives the permitted external edges.

- `roadmap_facts` covers `roadmap_collection`, `roadmap_context`,
  `roadmap_document_policy`, `roadmap_examples`, `roadmap_plans`,
  `roadmap_profile`, `roadmap_resolution` and `roadmap_summary`. Its only
  permitted external group is `codec`.
- `templates` contains Jinja2 and PyYAML and has no outgoing edges.
- `prompt_rendering` covers `roadmap_documents` and `roadmap_render`. Both can
  use `roadmap_facts`, `templates` and `codec`.
- `prompt_bank` lets `roadmap_bank` use `prompt_rendering`, `roadmap_facts`
  and `codec`. The editor works with portable documents, so the bank uses the
  document functions to preserve the profile body across edits.
- `prompt_files` lets `roadmap_files` use `roadmap_facts`. Only the file
  adapter needs to know where the documents live.

### Reading a roadmap

`StudioService.get_roadmap` checks workspace access, then reads through one
reader that `studio_config.compose_roadmaps` builds. The collector builds its
own the same way. A read takes a revision, a `RoadmapRevision` from
`roadmap_resolution.py`: `head` (the default branch, and the default argument),
`main` or `release` (the latest published release). `studio_api.py` parses the
`revision` query parameter with `parse_revision` and answers HTTP 400 for any
other value. The service parses it again, so an untyped caller cannot reach
GitHub with one.

The shared cache keys each copy by (repository, revision), so one revision
never answers for another. Composition binds the revision to
`GitHubRoadmaps.ref` to make the `ResolutionPorts.ref` port, which takes only
the repository and returns a `RoadmapRef` or None. `Resolution.ref` carries
that name and commit to the response as `refName` and `commitOid`.

The reader has these parts:

- `CachedRoadmaps.recent` reads shared publications without reaching GitHub.
  `compose_roadmaps` supplies the workspace, exporter identity, publications
  and a callback to register each read. A `RoadmapRefresher` exposes this query
  as `cached`. Refresh and collection register before waiting for the lock.
  Their writer checks the same registration before saving, so a purge or reset
  can revoke both a pending write and its reply.
- `RoadmapRefresher.refresh` and `collect` are the commands. They hold the
  reader's lock and call `ResolutionPorts.refresh`. The ports come from
  composition as a factory, because the transport, the revision and the start
  time of a check vary for each call. `studio_roadmap.py` imports neither the
  GitHub reads nor the stored exports, and `architecture.toml` enforces that.
  It names a GitHub transport only as a type, which
  `tests/test_policy_imports.py` enforces.
- `roadmap_resolution.py` decides whether the stored export for this commit and
  binary can be reused. Test new policy there with in-memory ports, as
  `tests/test_roadmap_resolution.py` does.
- `ResolutionPorts.discover` is an optional port that lists the files beside a
  roadmap. `compose_roadmaps` binds it to `list_documents` for
  `RoadmapRevision.HEAD` only, because drafts use the default branch.
  `list_documents` gives `GitHubRoadmaps.documents` five seconds. After a
  failure it logs a category and returns `ListingState.FAILED`, so the roadmap
  stays available.
- `RoadmapSource.documents` starts at `ListingState.NOT_LISTED`. A tuple, even
  an empty one, records a successful listing. Only tuples are persisted as
  JSON. Both other states map to SQL NULL and permit a later retry without
  exporting again.
- `default_documents` in `roadmap_document_policy.py` selects the paths to
  offer using `DOCUMENT_EXCLUSIONS` and `_DOCUMENT_SUFFIXES`. The reader
  applies this policy to stored names when extending `browser_document`, so a
  changed policy needs no new listing. The browser receives `documents` only
  for the default branch. A null value signals a failed listing and an empty
  array signals a successful listing without eligible paths. MAIN and RELEASE
  omit the key because they skip discovery.
- `SharedPublications` stores one export for each repository. Its `save` checks
  access in the same statement and returns `False`, without a write, when the
  App lost the repository during the read. For a private repository, the
  installation purge retires pending reads in the same worker. `RoadmapAccess`
  in `remote_cache_privacy.py` tracks these copies by weak reference. Register
  each refresh before waiting for the roadmap lock. Check the copy after
  obtaining the SQLite writer and before serving the result. A revoked read
  returns `unavailable`, even if access has since returned. A later check can
  also supersede a write. Only lost access logs a warning, because the
  collector and API can check the same repository concurrently.
- `MapspliceExporter` identifies the binary by SHA-256 and runs the export.
  Each run has 10 seconds by default and may write up to 4 MiB; exceeding
  either limit fails the export, and the page shows the Markdown outline. An
  output overrun (`OutputBoundError`) is final, but a broken output stream or a
  child ended by a signal is transient. `StudioServiceConfig.exporter` accepts
  any `RoadmapExporter` and names `MapspliceExporter` by default.
  `compose_roadmaps` takes the exporter from that configuration.

Return a `RoadmapRead` for each expected outcome. Only `studio_api.py` chooses
an HTTP status. Mark an outcome `is_final=False` when the same commit and
binary could succeed on a later attempt. Such an outcome is served but never
stored. `or_unavailable` turns a storage failure around the whole read into
`unavailable`; damage to the cache file still reaches `recovers_cache` first.

`studio_roadmap_results.py` describes an outcome without performing a read:
`RoadmapRead`, the `browser_document` wire format and the fixed
`failure_category` labels. `studio_roadmap.py` keeps only reuse, locking and
logging.

The roadmap and ExecPlan readers share the directory query and response schema
in `studio_github_directory.py`. `studio_roadmap_github.py` holds the GraphQL
documents and their decoders, and performs no I/O. `architecture.toml` forbids
the routes from importing it. `GitHubRoadmaps` in `studio_roadmap_reads.py`
sends them for one refresh and records the quota each used. `REVISION_QUERIES`
with `decode_revision` finds the commit behind the default branch, `main` or
the latest release without downloading text. `BLOB_QUERY` with `decode_roadmap`
then reads one path at that commit and refuses truncated text or more than
`MAX_BYTES` (1 MiB). `DIRECTORY_QUERY` with `decode_documents` lists the
regular files in `docs`. `studio_execplan.py` reuses that query and its
`Directory` type for its own directories. Every decoder rejects a partial
response or one for another repository.

### Removing repository text

`storage/remote_cache_privacy.py` removes cached text when the App loses its
proof of access. `purge_all_text` runs when the App or the GitHub host changes,
and `purge_repository_text` when one private repository is refused. Each runs
inside its caller's transaction. A new table that holds repository text must
appear in both of that module's statement lists.

### Saving templates and profiles

`RoadmapPrompts` takes one `BankStore` and runs each request in a worker thread.
`api.py` passes it the `BankFiles` for `AppConfig.config_directory`, which
`serve` sets to the configuration root that it resolved. When the field is None,
`resolve_config_path` supplies the XDG default. The bank is None only if that
also fails. Reading or saving the bank then fails with
`Cannot access roadmap settings.`, while a preview still renders because it
needs no files. `read_bank` never writes. `save_bank` compares the revision,
writes one document and returns the saved bank. Keep the comparison and the
write inside one `BankStore.exclusive` block. That lock covers this process
only, so an edit that another program makes during a save can be replaced.
`roadmap_profile.py` holds the rules and takes parsed values only,
`roadmap_documents.py` is the only YAML boundary and `roadmap_files.py` is the
only module that touches the configuration directory.

`document_choice` in `roadmap_profile.py` is the only rule for the documents
that a draft starts with. It returns a `DocumentSource`: the project's list,
the template's list or the discovered files. `has_files` says whether discovery
found any. Only the editor knows that for the roadmap on screen, so `read_bank`
sends both decisions as `documents.withFiles` and `documents.withoutFiles`. The
editor looks one up and adds no rule of its own. A saved list is
`ProfileSelection.references`. `ProfileSelection.is_inheriting` records the
saved choice `document_source: template`, a field that only the document
control may set. `readable_settings` returns None for a template header that
cannot be read, and `document_choice` then treats the template as listing
nothing, so the bank still opens for repair.

`roadmap_examples.py` ships the starting content. `BUILTINS` maps each starter
template's name to its source. To add one, add an entry there; the name is then
reserved, and every open editor must reload because the revision changes.
`PROFILES` maps a repository to the profile it has before its first save. It
holds the Statelet example only. Both stay plain data without code.

### Describing the selected task

`roadmap_context.py` turns a selected `Task` and its `Section` headings into
the variables that a template sees. The browser supplies the task from the
source that it was served, and the operator reviews the result, so the worker
does not read the roadmap again. `facts` requires a dotted anchor of at least
three numbers and at most 64 characters. It cuts the generated branch to 120
characters. Use `slugify` for any other name derived from a title.

`roadmap_render.py` refuses a filter that is not in `_FILTERS`, even in a
condition that does not run. Add a filter there and bound its output before
building it, as `_shell_quote` does. Jinja's `~` operator is rewritten to the
internal `_concat` filter for the same reason. A `~` join is compiled as nested
two-operand calls, so an oversized join stops before its later operands run.
The calls are balanced because Python compiles at most 200 nested calls.

### Requirements

`ishiban serve` depends on Jinja2 and PyYAML at run time. The structured view
needs `mapsplice` with `export --format json` and `format_version` 2, 3 or 4.
`commands.py` allowlists it. Tests stub it through `cmd-mox` or pass a scripted
exporter, so no gate needs an installed binary. The `roadmap_exports` table
requires remote-cache schema version 3, which adds the nullable
`documents_json` column.

### Roadmap browser modules

- `gist/sources.tsx` owns the repository picker. It shows the totals that the
  repository list carries and requests no roadmap for the other rows. The
  collector checks the linked repositories one at a time. The `Document` schema
  accepts an optional `documents` array of paths. An empty array means no files
  were found and `null` means discovery was unavailable.
- `gist/workspace.tsx` owns the selection, filters and view. After a jump it
  moves focus to the ledger only when the control that was used has gone.
- `gist/catalogue.tsx` and `gist/ledger.tsx` render that state. Totals always
  count the whole source, whatever the filters hide.
- `issue-studio/roadmap-page.tsx` loads one repository's roadmap. It shows the
  structured view, or the Markdown outline when there is no export, and keeps
  the drafts. `tests/roadmap-fallback.test.tsx` covers the fallback.
- The roadmap page and outline pass document suggestions through `Draft` in
  `issue-studio/roadmap-draft.tsx` to `PromptBank`. Its `suggestions` type is
  `readonly string[] | null | undefined`. A missing field leaves suggestions
  undefined and a failed lookup supplies `null`.
- `issue-studio/prompt-bank.tsx` edits the shared templates and one repository's
  settings through `/api/v1/roadmap-prompts`. It rejects a frame from another
  repository or workspace. A preview waits for a pause in typing, and a newer
  one cancels it. A save sends the revision that was loaded. The editor selects
  `documents.withFiles` for a non-empty list and `documents.withoutFiles`
  otherwise. The `project` choice uses repository references, `template`
  enables inheritance and `discovered` uses the listing. When suggestions are
  `null` and the choice with files is `discovered`, `ProjectControls` uses
  `isUndiscovered` to offer manual entry or a refresh.
  `tests/roadmap-bank.test.tsx` and `tests/roadmap-bank-rules.test.tsx` cover
  it.
- `issue-studio/roadmap.ts` builds the Markdown outline. `tests/roadmap.test.ts`
  and `tests/roadmap-markdown.test.ts` cover it.
- `issue-studio/roadmap-requirements.ts` exports `sourceLines`, which classifies
  each source line once, and `taskRequirements`, which reads one task's
  prerequisites. Use a row's `literal` and `place` to decide whether it can
  hold a task, a heading or a prerequisite.
- `issue-studio/roadmap-indentation.ts` exports `textColumn`, which measures
  indentation with tabs expanded. Use it for every indentation comparison in
  the outline and the prerequisite scan, and not a count of characters. Only
  `sourceLines` calls `trackIndentation`.
- `gist/revisions.tsx` reads external projects for Mapsplice version 4.
  `useRevisions(data, scope)` returns selection data and at most one validated
  snapshot per external project. A missing, ambiguous or mismatched source
  leaves that project without a snapshot. `Scope` names the workspace, the
  current repository, the linked repositories, and whether the page is a
  demonstration or must refresh. The hook cancels obsolete reads independently.
  `revisionState` derives evidence and provenance from matching frames.
  `RevisionPickers` displays that state without initiating reads.
- `gist/revision-rules.ts` is pure. It binds a project name to one unique linked
  repository and checks that a response matches the current selection.
- `gist/external.ts` resolves one requirement against one snapshot.
  `Snapshot<T extends Member = Item>` requires a `number` and a `state` on each
  member. An optional `owner` identifies a detail's task. `openRange` returns
  `undefined` when it cannot verify the endpoints. A snapshot's `items` hold
  the tasks and numbered details in source order. The
  [cache design](studio-remote-cache-design.md) gives the rule for which of
  them a range judges. For example, an external step `6.1` expands only within
  the chosen revision's commit. `indexRoadmap` takes the snapshots as its
  `external` argument, so the ledger, inspector and graph share that evidence.
  Exercise the views with `tests/gist-revisions.test.tsx`.
- `src/unlock-policy.ts` owns `rankUnlocks(tasks, outlook)` for plain
  `OpenTask` records. Keep it free of interface imports, and change a scoring
  rule only there.
- `gist/unlocks.ts` defines `Portfolio = ReadonlyMap<string, Graph>`.
  Its `unlocks(scope, index, outlook, releases)` turns the displayed export and
  the cached graphs into those records. Resolve bindings, releases and demo
  rules there. It shares `binding` and `openRange` with the ledger and the
  graph. The cached graphs list tasks without details, so a requirement that
  names a detail earns no credit there.
- `gist/use-heatmap.ts` combines the saved overlay choices from
  `gist/use-heatmap-preferences.ts` with the current roadmap evidence.
  `calculateHeatmap` in `gist/heatmap-computation.ts` scores the portfolio only
  when the overlay is enabled and a scope is available.
  `gist/heatmap-presentation.ts` owns `scale`, `points` and `mark`. The ledger
  and graph use the same score labels and colour bands. `gist/heatmap.tsx`
  renders the controls.
- `gist/navigation.ts` accepts the browser history from Issue Studio. Only the
  current state and the two history write methods are needed. A native link
  calls `Controls.leave`, which reaches `replaceAddressForLeave`. It replaces a
  foreign address with the visible task and leaves the next entry to the link.

## Roadmap template compatibility

The [prompt bank decision](adrs/adr-0019-roadmap-prompt-bank.md) covers local
storage. Use the same Markdown outline for source excerpts in the structured
ledger and fallback. The Mapsplice export supplies the selected anchor. The
outline retains numbered ancestor introductions and the selected block only.
The structured draft uses the export's own task prerequisites even when the
source excerpt contains a nested detail's requirements. The Markdown fallback
recognizes task-owned inline and hard-wrapped `Requires` clauses, including
phase anchors, while excluding nested details, code, link destinations, HTML
tags and section references. It keeps the original source lines in the prompt.
The fallback is a conservative outline; Mapsplice validates full roadmap syntax
when its export is available. `roadmap-indentation.ts` follows the open list
items, so an example in indented code is not offered as a task, while a task
nested under a bullet still is. `roadmap-requirements.ts` is scoped to this
outline and shares fence classification between task selection and its
single-pass prerequisite scan. The browser sends these as data to the local
worker. Fallback draft memory is keyed by workspace, presentation mode,
repository, roadmap path and source blob, and structured memory uses the same
fields under its own format name. Within a fallback blob, the task's source
position is the draft key, so duplicate numbered anchors do not share edits. An
outline with no numbered tasks has no draft. This memory is local to the
mounted Roadmap page and is separate from the structured ledger's anchor-keyed
drafts.

`roadmap-draft.tsx` owns the branch for both the preview and the command. An
empty `branch` in a preview request accepts the worker's generated name, and
any other value replaces it in the template facts and the response. The
`SavedDraft` memory records a typed branch separately from the suggestion, so a
late preview never overwrites it. It also records the branch an edited prompt
was written for, which drives the mismatch notice. Pass both `branch` and
`setBranch` to `DispatchBuilder` from any composer that names the branch in its
prompt.

`roadmap_profile.py` owns template selection, settings inheritance and document
precedence as plain functions. Test those rules in
`tests/test_roadmap_profile.py` without files. `roadmap_files.py` reads and
writes the bank's files, and reading never writes a profile.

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
the production Effect schema. Its `gistControls` helper builds the `Controls`
value over the page's own index. The graph, branch-link, entry-table and
structural-reference suites use the fixture.

`model.ts` also resolves a task or numbered detail to its owning source step
through the existing indexed owner and task records. Keep this lookup local to
the roadmap viewer. `step-disclosure.ts` owns only the ledger's open or closed
presentation choice. It uses the full `index.complete` result, so filtered task
rows never change the default. `workspace.tsx` stores explicit choices in the
document-keyed page memory and opens the owning step when navigation targets a
hidden task or detail. Other views consume the same task facts but do not share
disclosure state.

Accept a new Mapsplice export version in both places that check it.
`_supported_export` in `ishiban/roadmap_exporter.py` compares an integer
`format_version` with `FORMAT_VERSIONS`. `ExportSchema` in
`src/ui/gist/model.ts` uses its own `FORMAT_VERSIONS`. Both accept versions 2
to 4. Version 3 only adds `table` to each entry. Version 4 only adds
`external_requires` to each task, and `ExportSchema` requires it there. The
schema refuses a table row whose width differs from the header's. The exporter
rejects such a table first and logs `category=table_width`, because the browser
cannot report why it fell back to Markdown.

Render entry tables with `src/ui/gist/entry-table.tsx`. Use `PhrasingTable`
inside a ledger heading button and `SemanticTable` everywhere else. `Entries`
chooses between them: pass `isBlock` outside a button. The
[cache design](studio-remote-cache-design.md) gives the reason. Show the
`trailing` entries of a phase or step after its steps or tasks, and include
them in search and in the inspector. Search reads `src/ui/gist/search-text.ts`,
where `phaseText` and `stepText` include section numbers as well as headings.
`entryText` and `detailText` collect visible content recursively. `showsText`
matches this text without regard to case or the export's field names. Keep
ledger selection in this pure module. `matches` and `showsNotes` apply the
query and readiness filter to tasks and sections without tasks. `visibleSteps`
pairs each retained step with its matching tasks. Pass those pairs to
`isPhaseShown` before rendering the phase in `ledger.tsx`.

The same model indexes current Mapsplice task numbers for session
cross-linking. Structural anchors are excluded from branch and title matches.
Its branch-prefix matcher checks at most the 120-character generated branch and
chooses the longest exact indexed anchor. It does not search arbitrary branch
substrings. The existing dotted-token matcher still handles session and PR
titles. `IssueStudio` supplies repository-scoped sessions before `Roadmap` calls
`links`. Keep this helper local to the ledger. Prompt generation uses the
worker's own deterministic branch rule unless the operator types a name.

The worker merges YAML header fields and an optional `defaults` mapping, then
applies project settings. A missing document override inherits `references`. An
explicit empty list clears it. The renderer supplies `project`, `project_name`,
`task`, `branch`, `sections`, `phase`, `step`, `roadmap` and `roadmap_excerpt`.
The original vault filters are `code`, `prefix`, `suffix`, `sentence_join`,
`shq` and `slugify`. Jinja also supplies `default`. Keep templates free of
includes, calls and nested loops. Jinja's constant folding stays off, because
it makes a long filter chain take seconds to compile. A template too deep for
Jinja or Python is refused with a message, not a server error. Use
`tests/test_roadmap_prompts.py`, `tests/test_roadmap_prompt_limits.py` and
`tests/roadmap-bank.test.tsx` when changing the contract. The sandbox's loop
and test checks stay local to `roadmap_render.py`; the browser's wrapped-title
parser stays local to the Markdown fallback. Their helpers preserve these two
validation boundaries and are not shared parsers.

## Roadmap collection

[ADR 0017](adrs/adr-0017-collector-roadmaps.md) describes the shared cache. The
CLI owns one `roadmap_worker` context outside the Lody reconnect loop.
`CommandDirectories` in `cli_directories.py` gives both commands the same
directory flags and current-directory lookup. Studio discovery uses the same
configuration and workspace as the collector. The worker closes its own
discovery service before the CLI releases the borrowed GitHub transport.

`CollectorOptions.companions` lists the workers that live as long as one
workspace. `cli.collect_workspace` calls each with the open store and the
selector, enters the returned context once around the supervisor run, and exits
it before closing the store. The event log's `log_worker` has the same lifetime
but needs no option, because it runs even with `--no-github`. A `Collector`
built directly starts none of them. Add a worker here only if it must survive
source reconnects; work that belongs to one observer generation stays with that
generation. Start its task with `observed_task` so that an unexpected exit is
logged. `tests/test_collector_composition.py` covers this path through the CLI.
`tests/test_acceptance_rehearsal.py` runs both workers while new work moves to
a second provider, the hosted source fails and the collector restarts.

`StudioServiceConfig.borrowed_transport` lends an existing GitHub client.
`studio_github_binding.py` then neither builds nor closes one.

`StudioService.discover_repositories` returns `LinkedRepositories`. Use it, not
`get_repositories`, for background work: the latter formats a response for the
browser and cannot distinguish an outage from an empty workspace.
`repository_access.py` holds that decision as a pure policy. The GitHub reader
converts each stored value to `RepositoryStatus` before classification. The
same enum selects readable repositories. `inventory_evidence` in
`studio_responses.py` translates error categories and unverified owners for
that classification. The worker owns discovery and recovery together because a
cache rebuild invalidates its checkpoints and forces fresh discovery.
`RoadmapDiscovery` limits a collection pass to discovery and cache lifetime
operations. `RoadmapAccess.compose` binds discovery to a `RoadmapCollection`
before the task starts. Timing tests supply a scripted pair there. Only
`roadmap_events.py` decodes repository events for the collector. In the API,
`_PlanResource` serves the validated plan selector on the same roadmap URL.

`RoadmapRefresher.collect` publishes one repository for the worker. It
refreshes the default branch only and raises a failure, so the worker can log
its category. `RECHECK_SECONDS` in `roadmap_collection.py` is 900. It sets both
the collector's unconditional recheck and the age at which
`CachedRoadmaps.recent` stops answering from the cache.
`RoadmapRevision.is_answered_by_commit` decides which revisions that cache may
answer.

`RoadmapSchedule` supplies the worker's clock, sleep and pause, so a test can
replace them through `roadmap_worker`. A process clock dates its checkpoints,
because they do not outlive the process. The shared rows use the cache's own
clock instead, because other processes compare them. When a check finds a
damaged cache, the pass rebuilds the file, forgets every checkpoint, discovers
the repositories again and publishes each one. It makes that second attempt
once. The same happens when discovery itself rebuilds the file. If the second
attempt finds damage too, the pass forgets the checkpoints again, so the next
pass publishes every roadmap.

`ExecPlans` in `studio_execplan.py` finds the plan for one task. It asks GitHub
for matching branches, searches the plan directory of the first three by name
and then of `main`, and stops at the first match. The lookup has twelve
seconds. A failure returns `unavailable` and logs only its category. The caller
supplies the quota writer and the cache clock’s `read` method. The lookup needs
no storage import. After recording the quota, `raise_for_graphql_limit` checks
for a refusal even when GitHub returns HTTP
200. Only then does the lookup decode the repository. `roadmap_plans.py`
holds the rules for which branches and files identify a task.
`reports_failed_storage` wraps `StudioService.get_execplan` outside
`recovers_cache`, so a damaged file is rebuilt first and a lock becomes
`unavailable`.

Keep `roadmap_collection.py` and `roadmap_resolution.py` independent of
database, process, HTTP and clock implementations. The former owns the
`ChangeFeed` and publisher contracts. The latter binds head, text and rendering
callbacks and the `Publications` port. These contracts serve only linked
roadmaps. Test event acknowledgement and revision selection with in-memory
ports. Use `tests/test_collector_roadmaps.py` for adapter and lifecycle
coverage and `tests/features/roadmap_collection.feature` for delivery before
the first page read.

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
installation data. Its `simulated_studio_service` binds both the cache seed and
the ASGI worker to the same endpoint for the Issue Studio scenarios. The script
uses GraphQL to inspect repository aliases, records only installation IDs and
owner names, and can simulate a rate limit after a cache has warmed. Ordinary
transport unit tests keep their in-process fixtures.

The roadmap menu shares the ledger's session matching and Lody link resolver.
Use the Bun roadmap scenarios for fragment, filter, clipboard, and menu
behaviour. The scenarios and `tests/roadmap-unlocks.browser.test.ts` share the
two-project dependency chain in `tests/roadmap-http-fixture.ts`. Use that
fixture to compare the three outlooks and follow a portfolio leader without
contacting GitHub or Lody. The React test harness uses the explicit cleanup
entry point so a scenario can retain the mounted page between steps. The Python
ExecPlan scenario uses the local Simulacat GitHub App script to check branch
priority, fallback, and numeric boundaries.

`roadmap_summary.py` decides progress and readiness from plain values and
serves only the repository list. A candidate with external requirements is not
ready because its own roadmap cannot prove that another project has finished
the work. Each `ExternalSelector` names the project and selector endpoints. A
`RoadmapVertex` pairs those selectors with a task's number, state, and unmet
local requirements. `summarize_roadmap(publication)` computes completion once
and returns two separate values. `RoadmapStanding` records progress and
readiness. `RoadmapGraph` preserves task order and section membership for the
browser. `picker_fields` formats each value independently.

`roadmap_picker.py` decodes the stored export into those values and formats the
browser's fields. The storage reader decides what an undecodable export means.
Neither module requests another repository. The browser decodes every graph in
one response, so the values refuse any state but `open` or `done` and any
anchor that is not a dotted number. Such an export falls back to its label, and
the other projects stay visible. For an accessible project the picker also
publishes `roadmapGraph`, which `RoadmapGraph` in `src/studio-contracts.ts`
decodes. The graph carries task numbers, open or done states, unmet local
requirements, external selectors and section members. It carries no titles,
prose or session data.

Use Radix UI primitives for interactive widgets. The observatory and roadmap
share `TaskMenuTrigger` for Shift+F10, the Menu key and right-click. The
roadmap actions button uses the same trigger. The roadmap owns the
`@radix-ui/react-toast` provider so clipboard feedback survives menu dismissal
and clears when the document changes.

## Extend MCP and the browser together

Every operator capability must ship with its Model Context Protocol (MCP)
equivalent in the same pull request. See the
[capability matrix](mcp-capabilities.md) and
[ADR 0022](adrs/adr-0022-local-mcp.md). For an addition, change or removal,
update both adapters, the schema, the matrix, the users' guide and matching
behavioural tests. Record a reason for each presentation-only classification or
deliberate exception and seek maintainer review.

Start at the application operation. Bind its dependencies once in `create_app`.
Use `Tool` for named operations with closed JSON input schemas and asynchronous
handlers. Signal expected rejections with `ToolError` and a safe explanation.
Use `tests.mcp_board_support.board_clients` for parity tests that need a single
task and a fixed clock. Use `tests.mcp_support.client_at` when the test owns
its server or needs a notification callback.

Keep protocol objects inside `mcp_transport`. Test browser and MCP output
against the same fixture and exercise rejected requests, including races for
writes. Refer to the applicable test file in the matrix.

Both MCP ranking paths call `mcp_unlocks.rank_for_tool` to run the pure ranker
off the event loop and translate invalid graph sizes to a bounded client error.
Cached graphs count dependency lists before decoding rows. The domain ranker
checks the combined edge count before tracing descendants.

The ordinary pytest suite in continuous integration (CI) runs
`tests/test_mcp_contract.py`. It compares registered paths and discovered tools
with the matrix, calls every tool with invalid input and checks schema, write
classification and source snapshots. These cover browser actions, HTTP routes,
all Python modules under `ishiban/`, including shared services that construct
responses outside the HTTP and MCP adapters. This deliberately includes
internal changes so that a new service cannot escape the review by its name.
The network test also checks a populated HTTP and MCP response against the
[versioned field inventory](mcp-board-response-v1.json). Review changed fields,
including nullability, update the inventory and matrix, and exercise their
meaning in a parity test. A negative control injects a new field into both
interfaces and verifies that the inventory rejects it. Updating source
snapshots alone cannot approve that change. Run the test first without updating
snapshots. Inspect the changed sources and mappings, then run the following
after adding behaviour coverage.

```sh
uv run pytest tests/test_mcp_contract.py --snapshot-update
git diff -- tests/__snapshots__/test_mcp_contract.ambr
uv run pytest tests/test_mcp*.py
```

Review contract changes again after a rebase. A digest identifies an edit for
review. The behavioural tests establish its meaning.

Both Studio adapters validate roadmap selections through
`studio_roadmap_selection`. Use `RoadmapPromptService` for local bank reads,
previews and revision-checked saves. Its methods run off the event loop. Keep
the configuration directory in the composition root and pass the same file
store to both adapters. Use `session_inspection` and `session_batch` for shared
owner reads, PR title refreshes and bounded task lifetimes. Keep JSON framing
in adapters. Both interfaces report shared default-branch cache failures through
`ishiban.session_inspection`.

Use `roadmap_portfolio` to resolve numbered tasks and inclusive source ranges.
Use `roadmap_unlocks` for the pure scoring rules. The MCP adapter validates
revision choices and gathers evidence through Studio. Never infer completion
from an ambiguous repository name or a missing graph. The portfolio tests
generate cached evidence through the same picker as the browser and check both
the selected release and the default branch.

`mcp_portfolio_pages.PortfolioPages` belongs to one portfolio tool instance. It
stores only the four most recent multi-page rankings, with an absolute
five-minute monotonic lifetime and lazy expiry. Each holds up to eight MiB of
encoded metadata and slices plus bounded cursor and container overhead. Opaque
cursors bind the validated workspace, repository, revision, upstream choices,
outlook and page size. A continuation decodes fresh objects without consulting
Studio. It reflects access and evidence at ranking time. New requests fetch
current evidence. Keep this cache within the single-workspace API boundary. The
unpaged contract has no continuation fields.

## Studio dispatch choices on demand

`useCatalogues` starts no request until `ChoiceDemand.requests` is above zero.
A control that offers Lody machines, roles, configurations, projects or MCP
servers takes `RequestChoices` from context and calls it on focus. Add the same
call to any new control of this kind. Do not request choices when a page or a
draft opens, because each complete refresh starts five Lody commands. The
demand belongs to one visit to a Studio page. Demo mode never records it.
`tests/issue-studio-demand.test.tsx` counts the requests.

## Lody command admission

[ADR 0023](adrs/adr-0023-lody-admission.md) supersedes automatic family recency
in the CLI. Keep new online operations behind `read_json_value`. Only the
persistent observation pump owns its separate streaming reservation.
`lody_feedback` reduces wire data to safe facts, `lody_budget` owns transitions
and `lody_admission` supplies the process-shared file adapter and clock. Reuse
these only for Lody commands. Ordinary provider doubles do not bind production
state. Use an isolated `Admission` with an injected clock for contention tests.
Never exercise refusal recovery against live rooms.

Inspect `ishiban-lody-admission/<selector-digest>/budget.json` under
`XDG_STATE_HOME` (normally `~/.local/state`), separate from journal overrides.
`usage` holds the totals for each operation, `rooms` counts recognized room
warnings, `refused` counts workspace refusals and `fresh` holds expiry times in
Unix seconds. Investigate `disabled` before resuming. Correct the underlying
Lody authentication or authorization refusal, or resolve the cause of an
overflow of the negative-result table. A local file read error defers work
without setting this flag. Once the cause is resolved, stop all workers before
clearing only `disabled`. Preserve all deadlines. Never discard the file to
shorten a cooldown.

### The optional Lody allowance

`ishiban/lody_allowance.py` holds the policy, and `Budget` stores it with the
other shared deadlines. `Budget.reserve` checks every other hold first, so only
work that could otherwise start is charged or takes a turn. Add to `ESSENTIAL`
only what the board cannot work without.

A start is charged an estimate from `COSTS`. When the command ends,
`Allowance.correct` replaces it with what `ishiban/lody_traffic.py` measured.
The measurement works as follows:

1. `TcpCounters` subscribes to the kernel's announcements of closed sockets.
2. `commands.live_bytes` passes the child's process ID to `ON_CHILD`.
3. Ten looks a second learn which connections belong to the child's processes.
   An announcement does not say.
4. When a connection closes, the kernel announces its final byte count.

Nothing runs inside Lody. This is the interface that `ss` reads. It is used
directly because `ss` delays its output when it writes to a pipe. A missing
interface, a failed look or a missing announcement keeps the estimate. A
partial count can only raise it. `tcp_counters.py` knows nothing about Lody, so
reuse it for other owned children. Set `COSTS` to a typical repeat check, and
add an operation there when it becomes frequent.

`Turns` in `ishiban/lody_turns.py` lets the lists in `PRIORITY` take the next
slot. It renews a claim in the budget file through `Budget.claim`, and other
optional checks give way while the claim lasts. Add an operation to `PRIORITY`
only if it is small and its own interval bounds how often it starts.

`Admission.start` calls the `ON_SPENT` callback when only the allowance or a
claim refused a read. `QuietPoller` uses it to treat the poll as declined
instead of failed. Internal Lody traffic, such as catch-up and room retries
inside the observer, is outside every charge.

### Observer ownership

`collector_lock` protects one journal. `observer_ownership` protects one
workspace: it holds `ishiban-lody-admission/observers/<workspace-digest>.lock`
from before the store opens until collection ends, including every wait to
reconnect. The digest covers the canonical workspace ID, so selector aliases
and journal overrides share it.

- **During discovery** the identity is not yet verified. Competing collectors
  can each make one admitted catalogue read, but none can attach.
- **Without an identity** the collector stops. A saved marker for the same
  selector is enough when discovery is deferred.
- **On contention** the new collector stops with an error. It never waits for
  the incumbent or signals it.
- **After a crash** the operating system frees the lock. An observer child that
  outlives a killed collector normally ends when it next writes to its closed
  pipe, so two streams can overlap until then.

The budget file has a different lock, held only for each transaction, so
bounded reads continue. The two scopes also differ: the budget follows the
selector, so aliases of one workspace still have separate allowances. Code that
runs outside `shared_budget` is not restricted. A composition that adds its own
Lody observer for another workspace must hold `observer_ownership` for it.

### Inferred pull requests

`InferredPullRequests.fill` runs at the start of `Collector.reconcile`, before
GitHub enrichment. It gives a session without associations a
`PullRequestSummary` whose `inferred_from` names the upstream. Enrichment,
primary selection and stage rules need no special case. `resolve_session_entry`
restores a stored inference when there is no newer evidence, which covers a
restart and `--no-github`.

`Inference` separates "no upstream", "upstream without an answer" and
"answered". Keep that distinction in new adapters. A missing dictionary entry
means unknown, and None means a confirmed absence. Reading is bounded: 40
worktrees and two GitHub queries of 20 branches in each reconciliation, in
rotation. Worktrees stop being read after 30 seconds, so that a slow disk
leaves time for the rest of the two-minute refresh. Attached peer providers do
not infer, because their worktrees are on other machines. See
[ADR 002](adrs/adr-0002-workflow-evidence.md).

`GIT` is in the command catalogue for this read only. The two queries,
`for-each-ref` and `remote get-url`, run no hooks and change nothing.

### Local evidence before a Lody read

An online Lody command can synchronize a whole session document to answer a
small question. Use the evidence that already exists when it is sufficient:

| Fact                      | Sufficient evidence                                                  | Needs Lody                             |
| ------------------------- | -------------------------------------------------------------------- | -------------------------------------- |
| Assigned configuration    | The latest stored catalogue row of a session that is not removed     | When that row names no configuration   |
| Configuration name        | A Studio snapshot under one day old, or a name read in the last hour | When neither source has it             |
| Agent type                | The type of the same configuration, or a session read                | When both are missing                  |
| Running or waiting status | Observer events of the current generation                            | Always, to resolve unknown or idle     |
| Family recency            | A confirmed time that covers the current execution watermark         | When the watermark or message is newer |
| Conversation history      | The bounded history cache                                            | On explicit selection or refresh       |

_Table 2: Evidence that can answer without a Lody read._

`lody session show`, `status` and `history` accept `--offline`, but version
0.126.0 does not say when its cache last synchronized. An offline reply
therefore cannot confirm idle, prove that history is absent or replace newer
live evidence. Status, recency and history do not use it.

`LocalAgentEvidence` in `ishiban/agent_evidence.py` serves the first three rows
to HTTP and MCP. A missing local fact is never proof of absence. Reads happen
only on request, and no miss schedules a retry. Do not extend it to activity or
removal.

`lody_usage` is a leaf module that any layer may import. Call `note_reuse` with
a fixed operation name wherever a cache answers in place of a Lody command. It
only adds to a counter in memory. `Admission.apply` stores the pending counts
with its next change, and `Admission.inspect` reports them without a write.
Never pass an identifier as the name. To measure traffic, follow
[Lody egress](lody-egress.md) and repeat its workloads.
