# Ishiban: single-workspace Lody observation spike

**Status:** Accepted design; proof of concept implemented and validated
locally, including the follow-up interface refinements. Review reconciliation
is in progress; the acceptance record distinguishes validation evidence from
pending findings and incomplete external review coverage.

Logical session-family grouping has passed the repository gates and local
browser acceptance checks. Hosted Chromium evidence is not available; review
reconciliation remains pending. See
[ADR 007](adrs/adr-0007-session-tab-families.md).

[ADR 0018](adrs/adr-0018-observation-and-board-boundaries.md) defines how the
single-source design can accommodate concurrent providers while retaining
read-only observation and existing session ownership.
[Session execution and placement](session-execution-design.md) describes the
separate approval required before Ishiban could create or control workloads.

Migration `0004_session_bindings` records the original Lody owner for existing
sessions, journal identities and pending parents without rewriting projections,
turns or activity keys. The workspace registry maps each provider instance,
upstream workspace and exact external ID to one public ID. The original
instance keeps its existing IDs. Other namespaces receive opaque UUIDs. A child
reserves its parent's ID before the parent has a projection, so bindings
deliberately have no foreign key to the sessions table. Policy selects the
candidate ID. Storage checks ownership before reading the target projection,
including unchanged rediscoveries, and commits the binding and projection in
the same transaction. Reservation returns an explicit outcome. The command
boundary reports identity conflicts and the collector aggregates owner refusals
once per sweep. On-demand lookups share one reader selection rule. See
[durable session ownership](developers-guide.md#durable-session-ownership).

Live session reads use the immutable provider and upstream workspace pair. The
application translates the public identity to the external session ID at the
read boundary and checks the execution revision before exposing an answer. A
retired owner leaves its projection readable. Missing capabilities or an
offline owner cannot redirect a read to another instance. The collector routes
activity, recency and native status through configured owner capabilities. It
fences secondary writes and cache reuse by the captured source generation. The
query adapter reads the generation for the recorded provider and upstream
workspace without constructing a journal writer. Each activity response uses
the catalogue fields captured with its own revision. The domain decides which
fields survive a live observation. Adapters retain the associated display row
and translate typed read outcomes into operator diagnostics. See the
[command and query boundary][owner-unit] and
[domain translation rules][owner-domain].

[owner-unit]: adrs/adr-0009-enrichment-command-query-boundary.md
[owner-domain]: adrs/adr-0010-domain-serialization-boundary.md

Complete primary refreshes include registered peer catalogue entries in sweep
schedules without republishing them under the primary identity. Within the
catalogue transaction, peer metadata retains previously confirmed native work
until a status probe clears it. In the opposite direction a native probe
changes only its own source in the latest committed peer projection, so
concurrent schedule and automation updates survive. For both primary and peer
probes, the writer checks the original session identity and both execution
revisions inside the transaction. A new turn or removal followed by a return
invalidates a pending result in either direction. The transaction returns the
merged evidence even for a no-op. Primary metadata already includes the
tracker's contribution. Independently attached observers select their own
activity candidates before paging. Each generation drains its pending cache
loaders after stopping its sweeps. Cached work retains its permit through
cancellation. A collector and an API caller can own separate pending reads on
the same adapter. Only the latest loader to start for a key may update its
completed cache entry and expiry.

Private execution and message revisions invalidate superseded results without
changing the public watermark. The API captures the owner generation in
callback cache keys and verifies it again before accepting a result. A
malformed provider response leaves only its own batch member unavailable. Only
matching persisted activity with a known state and valid turns reaches the
sidecar. The activity sidecar records the captured generation in private
runtime JSON. A delayed save cannot displace a newer generation. Peer
reconnects invalidate older overlays. Legacy saves recheck the generation after
acquiring the sidecar write lock. A collector restart takes the same SQLite
writer slot before advancing its legacy generation and holds it through the
journal commit. This prevents a restart from passing a checked save before it
commits. Under ADR 004, an already accepted legacy observation survives
collector restarts. See the
[reader contracts](developers-guide.md#owner-scoped-session-reads).

Migration `0005_source_replay` gives each instance its own replay namespace for
committed events and skipped snapshots. It keeps existing rows under
`lody-default` and retains both the journal IDs and SQLite's allocation
high-water mark. A downgrade refuses to discard another source's state. The
storage adapter uses one transaction for owner reservation, append and
projection. It derives source progress from those rows and receipts, so a
failed projection cannot move the checkpoint. See the
[developer guide](developers-guide.md) for resume semantics. Migration
`0006_source_health` adds per-source phases and diagnostics. An additional
provider publishes them under `collector.sources` through the same snapshot and
immutable event boundary. The original health fields remain scoped to the
primary source. The
[supervision contract](developers-guide.md#source-supervision) describes the
bounded worker group, independent startup and workspace identity checks.
Migration `0007_settled_sessions` keeps the final `unknown` answers of the
quiet-session queue, and the finished turns that it has checked, outside the
journal.

The composition root binds provider options before a source starts. Each
observer generation owns its stream and auxiliary tasks. Retry policy controls
when to repeat a write. The collector health adapter chooses the warning and
publishes it through the `SourceLifecycle` port for primary and peer sources.

Source health policy decides whether a phase may advance. The storage adapter
commits the accepted phase and the receipt for each new envelope under the
generation fence. Late startup evidence can advance a receipt without
regressing the phase. Only the transaction owner announces committed changes.
Each observer passes its read group to the adapters and owns its refresh
deadline, so one worker can drain while its siblings progress. See
[ADR 0015](adrs/adr-0015-collector-enrichment-and-sse.md) for the supervision
and recovery decisions.

The [provider coexistence runbook](provider-coexistence.md) defines rollback as
resuming hosted discovery while retaining all previous bindings and history.
Its deterministic rehearsal exercises a controlled Lody adapter and a simulated
source through the journal, API and browser. A real second adapter and a live
dual-provider smoke run remain unverified.

The version-one board projection joins immutable session bindings in batches
after restoring local activity. The same query shapes snapshots, paged detail,
replay and the dashboard export. It replaces secondary instance keys with
stable aliases even when the keys resemble ordinary labels. Public IDs remain
the keys for sessions, parents, annotations and inspector reads. The dashboard
derives external links from the validated navigation descriptors of the root
and selected member. A provider can offer navigation independently of live
reads. Configure navigation by provider instance and upstream workspace. The
policy decides whether to offer `open` using a supplied native link check.
Export and browser policies require both root and tab to allow opening in the
same provider, route type and workspace. Only the serializer assigns the public
label `unbound:` when the registry finds no owner.

The API supplies the same board query to the snapshot and event adapters. If
the owner lookup fails, the affected HTTP read returns 503. An open stream ends
before delivering the affected batch. Count the failure once at the adapter,
using a fixed operation and surface so the number of counters stays independent
of the session population.

Health frames include the complete set of committed phases at that journal
position. Observation frames advance their own source receipt time. An
unchanged metadata snapshot advances the private replay checkpoint alone.
Keeping `lastReceivedAt` at the last journalled observation lets a browser
reconstruct that timestamp without a separate event or tile pulse. A
reconnecting browser therefore reconstructs the same health, sessions and
cursor without querying a live adapter. The session array retains its snapshot
order by public ID, including sessions first discovered during replay. The
journal still delivers events in commit order. The aggregate reports partial
service separately from each source's connectivity and evidence. An outage
cannot reclassify a task, invalidate another source's evidence or move
ownership. See the
[board projection contract](developers-guide.md#public-board-projections) for
compatibility and export rules.

**Date:** 9 November 2026  
**Scope:** Read-only observation of one Lody Cloud workspace  
**Reference interface:**
[Ishiban panorama mockup](../reference/ishiban-mockup.html)

The [dependency checks](developers-guide.md#policy-dependencies) enforce
[ADR 0018](adrs/adr-0018-observation-and-board-boundaries.md). Hecate
classifies Ishiban modules and checks external imports against the prefixes
configured in `architecture.toml`. Direct import allowlists in
`tests/test_policy_imports.py` also reject unlisted frameworks in protected
modules. Ishiban opts into Hecate's static checks for absolute literal targets
of unambiguously bound `importlib.import_module` calls. Computed imports escape
both Python checks. The TypeScript tests in `tests/policy-imports.test.ts`
guard board policy against browser and transport imports.

Separate behavioural tests verify that switching the default source preserves
existing session ownership.

## 1. Decision and hypothesis

Build a thin observational vertical slice: a supervised `lody session observe`
process feeds an append-only SQLite event journal and materialized session/turn
projections. A Falcon ASGI API exposes an atomic snapshot and a
cursor-resumable Server-Sent Events (SSE) feed. A React + TypeScript
application uses Effect v4 for typed decoding and connection lifecycle, with
Tailwind CSS v4 and daisyUI v5 for semantic presentation.

**Replay decision.** Keep one journal cursor per workspace so snapshot and SSE
clients can resume all sources in commit order. Deduplicate observations by
workspace, provider instance, stream and sequence. Two providers can reuse a
sequence in the same stream without suppressing each other's events. A skipped
snapshot advances only its source checkpoint. See
[proposed topology and ownership](#4-proposed-topology-and-ownership).

**Hypothesis:** Lody's existing versioned observation protocol can drive a
responsive, restart-tolerant, read-only fleet view across a single workspace
without subscribing to raw Loro documents or introducing a second orchestration
control plane.

**Boundary:** The observer feed alone cannot establish workflow stage or task
success. The accepted PR conventions now use explicit catalogue associations
and read-only GitHub title/status enrichment. CI conclusions, issue progress,
and task-success inference remain outside this spike. See
[ADR 002](adrs/adr-0002-workflow-evidence.md).

### Questions the spike must settle

1. Can we run one Lody observer continuously, even with hundreds of historical
   sessions, without excessive memory, synchronization or process churn?
2. Can we persist every accepted observer message and update the queryable
   projection in one transaction?
3. Can a browser disconnect, reconnect, reload or survive a collector restart
   without losing *recorded* Ishiban events or silently fabricating Lody
   outcomes?
4. Can the panorama remain useful and responsive with 120+ repository rows and
   uneven numbers of sessions?
5. What operational gaps remain in Lody's CLI contract, especially local-only
   operation, repository association and live progress?

## 2. Scope and explicit exclusions

### In scope

- Exactly one configured Lody Cloud workspace, identified by stable workspace
  ID where possible.
- Read-only execution of
  `lody session observe --workspace <selector> --all --jsonl --follow`.
- Durable local ingestion of the v1 JSONL envelope and independently recorded
  source-health transitions.
- Materialized session and turn projections, retaining evidence provenance and
  freshness.
- A local SQLite database via async SQLAlchemy and `aiosqlite`.
- Falcon ASGI snapshot, detail, health and resumable SSE endpoints.
- React/Effect v4 live fleet view, activity ledger and the supplied Ishiban
  visual language.
- **Optional, read-only catalogue enrichment:**
  `lody session list --workspace <selector> --all --json` on startup and at a
  configurable low frequency to obtain repo/project/branch, agent
  type/configuration and PR *metadata*. This is not a PR event feed.

### Out of scope

- Writing to Lody, acknowledging unread messages, cancelling agents, answering
  permissions or dispatching tasks.
- Direct Loro/Flock replication or modification of Lody's daemon or its
  internal schema.
- General GitHub/Ghillie and Linear ingestion; PR checks, review outcomes,
  issue progress, dependency resolution or task orchestration. Read-only
  associated PR title, status, base/head branch, and repository default-branch
  lookup is the sole GitHub exception.
- Inferring a work item's workflow stage from an agent's running/idle state.
- Multi-workspace aggregation, multi-user access, general-purpose event
  brokerage or horizontal API scaling.
- Full transcript or tool-output streaming. `session observe` is a state
  projection, not a token-level event log.

The SQLite database is **written by Ishiban**, but all interactions with Lody
remain read-only.

## 3. Grounded upstream contract

The Lody OSS implementation defines `SessionObserveEnvelope` with `version: 1`,
`streamId`, process-local `sequence`, `observedAt` (Unix milliseconds),
`workspaceId`, `type`, and event-specific fields.

| Lody event        | Consumer interpretation                                                                              |
| ----------------- | ---------------------------------------------------------------------------------------------------- |
| `snapshot`        | Baseline for a session, possibly metadata-only.                                                      |
| `ready`           | Initial workspace catalogue enumeration is complete; not all session histories are necessarily open. |
| `session.changed` | A meaningful *projected session field* changed.                                                      |
| `turn.started`    | A transition to running was observed.                                                                |
| `turn.finished`   | Durable outcome of `completed`, `failed` or `canceled`; not proof that code or tests succeeded.      |
| `session.removed` | Metadata confirms deletion, unlike archive.                                                          |

A session projection contains `sessionId`, optional `machineId` and `title`,
`archived`, `state`, `freshness`, `source`, optional `latestTurn`, and
`activeTurns`. Session state is `idle | pending | running | waiting | unknown`.
A turn's state can also be `completed | failed | canceled`.

**Non-negotiable semantics:**

- `source: metadata` means a cheap catalogue projection with unknown execution
  state. It has no completed-turn proof, even when `freshness: synced`.
- `source: persisted` means history/control scalars have been read.
  `freshness: synced` is data-read freshness, **not** proof of daemon or
  machine liveness.
- Existing turns establish a baseline; the observer does not replay old
  `turn.started` or `turn.finished` events. A completed turn may first appear in
  `latestTurn`.
- A turn can finish between reads without a corresponding observed start. An
  assistant turn may also reopen with the same IDs.
- `sequence` orders messages **within one observer process**. It is not a
  durable or globally comparable cursor; `streamId` changes across launches.
- Source errors may appear as an **unversioned** `{type:"error", error:"..."}`
  line. Nonzero exit, EOF and stderr are separate failure signals.
- Workspace follow watches one metadata catalogue and selectively opens
  candidate history rooms, with four concurrent opens. Historical idle rooms
  generally remain unopened. Body-only edits in unopened idle rooms are not
  guaranteed to appear.
- `session observe` currently follows the authenticated Cloud CLI path, **not**
  a local-only daemon attachment. Do not silently fall back to direct CRDT
  reads.
- The observer projection does **not** contain repo, branch, PR association, CI
  or workflow stage. PR-only metadata changes may produce no observation event.

References:

- [Lody observation specification](https://github.com/LodyAI/Lody/blob/main/specs/cli-session-observe.md)
- [Event types and projection](https://github.com/LodyAI/Lody/blob/main/apps/cli/src/commands/session-observe.ts)
- [Workspace observation](https://github.com/LodyAI/Lody/blob/main/apps/cli/src/commands/session-observe-workspace.ts)

## 4. Proposed topology and ownership

```text
Lody Cloud / Streams
        |
        | one authenticated CLI reader, JSONL stdout
        v
+-------------------------+         +---------------------------+
| Ishiban collector       |         | Falcon ASGI API            |
| asyncio subprocess      |         | snapshot / sessions / SSE  |
| validate / project      |         | async SQLAlchemy / Lody    |
| source-journal writer   |         | enrichment / sidecar owner |
+------------+------------+         +------------+--------------+
             |                                   |
             +---------- SQLite WAL -------------+
                                                 |
                                      HTTP snapshot + SSE
                                                 |
                                        React / Effect v4
                                        Ishiban panorama
```

*Figure 1. Collector ownership of the source journal and API ownership of
bounded enrichment and its activity sidecar.*

Use **two application processes** in the spike: `ishiban collect` and a
single-worker Uvicorn/Falcon ASGI service started by `ishiban serve`. The
collector owns its `lody session observe` child with bounded input, output, and
lifetime, and is the sole writer to the append-only source journal. The API
uses async SQLAlchemy and owns its bounded, read-only Lody enrichment children;
derived activity goes to its separate sidecar, never to journal events. Neither
process mutates upstream sessions. This isolates collector restarts from active
browser connections and avoids the complexity of Falcon lifespan task ownership
or an extra broker.

`Store.journal` returns a provider-bound `SourceJournal` adapter for the
`ObservationJournal` contract. These handles share the collector's write lock
and `JournalWriter`. Each handle owns its source generation and exposes a
read-only checkpoint for each stream. The transaction owner passes committed
peer phase changes to an injected reporter. The collector diagnostics adapter
formats the record and redacts the provider identity. Transactions that fail to
commit cannot announce a new phase.

`storage.source_fence` validates the provider's workspace binding and worker
generation before replay lookup. For fresh observations,
`storage.observation_preparation` reserves public identities through the
session registry and translates the envelope for projection. The writer commits
the reservations, original evidence and projection together. See the
[developer guide](developers-guide.md#observation-runtime) for checkpoint and
replay semantics.

### Enrichment command and query boundary

The API classifies its routes by effect. Retained-data queries read committed
projections, events, health, the durable cursor or browser-supplied interface
state and may overlay the activity sidecar. Bounded enrichment reads may start
a fixed read-only Lody or GitHub child and may write only the disposable
activity sidecar. Collector commands are not HTTP routes: only the collector
writes the journal, advances collector generations and owns evidence generation.
[ADR 0009](adrs/adr-0009-enrichment-command-query-boundary.md) records the
full contract, the accepted safe-method exception and the triggers for a future
explicit command/query split.

The state-directory lock makes the collector the sole journal writer. API
startup uses `Store.initialize(migrate=False)`, but shared SQLite file
permissions do not enforce that ownership; code paths and the recorded contract
do.

### Bounded observability for lookups and recency

Lookup and recency diagnostics stay local to each API or collector process.
[ADR 0011](adrs/adr-0011-bounded-observability-for-lookups-and-recency.md)
records the bounded counters for owner reads, peer probes, activity saves and
request failures. A stale sidecar save increments a fixed outcome even with
debug logging off. The
[developers' guide](developers-guide.md#read-diagnostics-and-limits) lists the
counter names and warning contract. The proof of concept has no metrics or
tracing backend. Latency, hit-rate and concurrency measurements, trace export
and an authentication-failure category remain rollout questions.

For a handful of browser clients, the API can tail SQLite every 250 ms in
bounded batches per open SSE connection. The database is the synchronization
boundary. Do not introduce Redis, Valkey, NATS, a broker or in-process
cross-worker pub/sub yet. Run **one** API worker for the spike and reject a
second collector using a local process lock. If eventual fan-out becomes
material, revisit it using measurements.

Implementation layout is recorded in [Repository layout](repository-layout.md).
Python tests stay in the top-level `tests/` tree; the Bun frontend uses `src/`.

## 5. Collector protocol and lifecycle

`Collector` coordinates supervision, ingestion, reconciliation and enrichment
for one source generation. These operations share a cancellation boundary. The
collector must commit readiness before starting auxiliary tasks, fence readers
before publishing catalogue changes and reap those tasks before a new
generation takes over. Keeping their order in one place prevents a detached
reader from acting on a superseded generation. The source adapter still owns
framing and transport cleanup. The journal owns atomic persistence, and the
enrichment workers own candidate selection. A successful partial page updates
only known activity evidence and cannot signal complete catalogue readiness.

1. Load exactly one workspace selector and SQLite URL from configuration. Reuse
   existing authenticated Lody CLI credentials; do not put authentication
   tokens in the SQLite file or browser.
2. Acquire the collector lock and create a new **local ingestion generation**;
   set collector health to `connecting` and distinguish all previous
   projections as *not yet revalidated in this generation*. Retry
   generation-start storage failures with cancellable exponential delays from
   one second up to 30 seconds. Start observation only after the generation is
   acknowledged. A lost commit acknowledgement can leave a committed connecting
   generation with no observer; retry allocates another local generation, and
   only the acknowledged result owns subsequent writes.
3. Spawn `lody` with `asyncio.create_subprocess_exec`, not a shell. Read stdout
   line by line with a maximum line size and bounded pending work. Drain stderr
   separately, with size limits and secret redaction.
4. Decode and validate v1 events; verify `workspaceId`, `streamId`, sequential
   `sequence` within a process and required payload fields. Do not reinterpret
   unknown schema versions as v1.
5. In one SQL transaction: insert the raw received event, apply the projection,
   and commit. Use
   `UNIQUE(workspace_id, provider_instance, stream_id, sequence)` for
   idempotency. Secondary projections retain the source that owns their
   generation. The board can compare generation numbers only within a single
   source. The API can see the event only after the projection commit. Persist
   the **post-event public projection** with the journal row so reconnect
   replay does not reconstruct old events from the database's newest state. On
   a retryable SQLAlchemy `OperationalError`, retain the decoded event and
   exact raw record without reading the next observer record. Retry with
   exponential delays from one second up to 30 seconds until commit or
   cancellation. An uncertain commit acknowledgement can safely repeat the
   write because stream/sequence deduplication prevents a second journal row or
   cursor advance. Report fixed diagnostics without payloads or exception text.
   Observer teardown still owns its refresher, and an unavailable final
   `stopped` health write must not mask incoming cancellation.
6. On `ready`, mark *catalogue enumeration* ready, not every session fully
   synchronized. Fetch the optional read-only catalogue snapshot for repository
   enrichment in a separately owned refresh task while stream ingestion
   continues. The CLI's workspace-identity preflight may provide the initial
   catalogue, but GitHub enrichment and reconciliation wait for observer
   readiness. Enrichment failure leaves the live observer attached and records
   stale-association health; observer teardown cancels and reaps its refresh
   task. Metadata reconciliation preserves newer execution evidence. Keep
   `catalogue_ready` until initial reconciliation succeeds or a handled source
   failure leaves a retained warning, then publish `following`. Retry SQLAlchemy
   `OperationalError` from catalogue or health writes with exponential delays
   from one second up to 30 seconds. Retain the initial catalogue and quiet
   phase throughout these storage retries; periodic retries retain `following`.
   Keep observation attached, publish a generic storage warning when writable
   and use a fixed log diagnostic if that warning cannot be persisted. Clear
   the warning and reset the five-minute cadence after successful
   reconciliation. Cancellation interrupts retry waits through the existing
   owned-task cleanup. The board includes this phase in its quiet startup
   baseline: live activity remains visible during initial enrichment, without
   pulses. Journal order places the `following` source record after all
   bootstrap catalogue records, so quiet admission does not depend on browser
   batching.
7. On EOF, nonzero exit, parse failure or unrecoverable protocol error, record
   source health and last known valid event. Mark the collector disconnected;
   **do not** convert running turns to failed or idle. Restart with bounded
   exponential backoff and jitter. If the disconnected-health write encounters
   a storage failure, retry its same confirmed generation and diagnostic before
   reconnecting. These retries use the same cancellable delays capped at 30
   seconds and fixed safe logging. Reconnection still cannot replay upstream
   events missed while disconnected.
8. On graceful shutdown, terminate the child, await cleanup, flush committed
   work and release the lock. Publish stopped health only for an acknowledged
   generation. If cancellation interrupts an unconfirmed generation start, log
   a fixed diagnostic and skip the stale-generation health write. The last
   durable health may remain unchanged until another collector starts; it is
   not proof of a live child.

After a reconnect, metadata-only snapshots preserve earlier execution evidence
and do not advance its evidence generation. A paced stale-active poll may read
a session again when the current Lody catalogue reports it idle while its saved
active state came from an earlier generation. The reader is owned by that
collector generation and returns an explicit observed, ineligible or
unavailable outcome. Only a synced persisted observation may enter the store's
guarded transaction. The targeted reader keys its cache by the private
execution revision and catalogue revision. The store checks the generation,
public watermark and private execution revision. A removal and metadata return
require a fresh read even if the public watermark stays unchanged. The store
retains newer metadata and declines a targeted result without `latestTurn` when
the saved latest turn failed. A declined write leaves the cursor and prior
outcome intact. The store composes this targeted operation with its existing
engine, write lock and journal writer, preserving one owner of the transaction
fence. The collector reports one identity-free record per repair.
[ADR 0015](adrs/adr-0015-collector-enrichment-and-sse.md#2026-12-26-paced-queue-for-quiet-sessions)
describes the queue that paces these reads.

Native CLI teardown owns stdout and stderr discard tasks after the caller stops
reading. Draining stdout permits a killed process to finish transport cleanup
when its pipe buffer is full. TERM and post-KILL waits each have a three-second
bound within a seven-second owned cleanup task. Caller cancellation waits for
that task before propagating, including repeated cancellation. Cancellation
received before teardown begins is forwarded from the context body with its
original payload. A cleanup failure remains chained as its cause. These helpers
remain specific to the read-only CLI adapter; generic task cancellation does
not own process signals or pipe consumption.

For malformed JSON, oversized lines, foreign workspace IDs, invalid ordering or
unexpected version changes, preserve a bounded redacted diagnostic, stop that
observer generation and restart or fail closed according to error category.
Never drop malformed lines and continue as if the stream were gap-free.

Lody's unversioned diagnostic records, such as
`{"type": "error", "error": "Streams sync failed: …"}`, are not stream records:
they carry no version, stream ID or sequence, and the observer keeps running
and retries the failing session room itself. The collector therefore logs each
one and keeps following. At most once a minute it records the headline, with
any HTTP status and allowlisted error code from Lody's parenthesized context,
as the latest source error. It keeps the current health state. Request and room
identifiers stay out of collector health. Ending the generation instead would
re-join every session room. With thousands of sessions, that burst provoked
Streams `429` rate limits and the next diagnostic, so the collector never
reached live following. A record with a version, or any other malformed record,
still ends the generation.

Lody releases from 0.118 to at least 0.124.0 can still end the observer itself
shortly after such a record, when the Streams service rate-limits room
bootstrap. [Lody PR #4911](https://github.com/LodyAI/Lody/pull/4911), merged
upstream on 22 December 2026, retries only the failing room, opens at most two
histories at once and skips archived sessions. No release contained it by 23
December. Keep the delay below while Ishiban supports a release without that
change. `ObserverErrorRecorder` keeps the last headline, and the exit becomes an
`UpstreamObserverError` whose message names it. `ishiban.observer_backoff`
then waits one minute, doubling to fifteen with up to ten per cent jitter,
rather than the 30-second cap used for a plain exit, because every reconnect
re-joins every session room and renews the limit. A generation that follows for
five minutes resets the delay. During the wait the collector polls the
catalogue at most once every five minutes across reconnects, even when a poll
was cancelled. A two-minute cooperative deadline bounds each admitted refresh,
subject to the Cuprum reap exception. All targeted reads for one provider use
its share of the four collector slots. A blocked native status page waits
within that share, and only its four active probes queue for a slot. Other
providers retain capacity to check activity and recency. The
[admission policy](adrs/adr-0015-collector-enrichment-and-sse.md) also covers
retained owners without an attached observer.

During refusal the collector retains the previous complete membership, suspends
per-session reads, and keeps the `disconnected` phase and refusal message. It
polls the catalogue only through the source's offline port, which for Lody
reads the local cache. It skips the poll for a source without that port. The
next `ready` generation resumes the ordinary bounded readers. Other providers
continue independently.

A configured workspace that conflicts with a secondary source's identity
disables that source before attachment. The transaction records `disabled`
health, fences older workers and publishes a source-specific error under the
same cursor. The saved workspace and checkpoints are unchanged. A repeated
conflict leaves the disabled record intact. Other observers can keep running.

**Reconnect reconciliation:** A restarted Lody observer emits fresh snapshots.
Merge them with the stored projections while retaining previously proven
outcomes. When a new snapshot is metadata-only, update title/archive/machine
identity but do not erase a previously persisted terminal turn or pretend that
it was freshly verified. Store `last_evidence_generation` (last confirmed
persisted-state observation), `last_metadata_generation` (last catalogue
observation), `last_observed_at`, `source`, and `freshness` independently. A
metadata-only update must not advance the persisted-evidence generation. No
synthetic `turn.finished` event should result from reconciliation; the snapshot
is evidence of the current materialized state.

A reconnect snapshot that would change nothing but `last_metadata_generation`
is treated like a duplicate: it appends no journal row and returns the
session's existing cursor. Each generation re-sends every session, so with
thousands of sessions and frequent reconnects the journal would otherwise grow
by polls rather than changes. `session.changed` events and persisted evidence,
which always advances `last_evidence_generation`, are journalled as before.

Skipping the row also skips its provider-scoped stream and sequence identity,
so the `skipped_stream_events` receipt table records the skip against its
cursor. The collector's `ingest_with_retry` can re-submit the same decoded
event after an uncertain acknowledgement. Without the receipt, that retry would
re-evaluate the snapshot against a projection a refresh had since updated, find
a difference, and restore the older fields. `replay_cursor` consults both the
committed journal row and the receipt, so a retry returns the original cursor
without appending a row or re-applying stale state. The receipt is not a
journal event: it carries no payload or projection and never advances the
public cursor.

**Read-only catalogue enrichment:** `session list --all --json` supplies
repository/project and branch context, and possibly associated PR summaries.
Reconcile those fields under a separate provenance marker (`lody.catalogue`)
and only emit local `catalogue.changed` events when the stored projection
actually changes. The catalogue is eventually consistent with observation;
joining by stable Lody session ID is mandatory. Native status changes use
`lody.status` / `background.changed` with a narrow source payload naming the
session and background provenance. The native writer patches those fields
against the latest nonremoved projection inside its SQLite transaction, so a
cached catalogue entry cannot replace newer observer metadata. The immutable
journal row carries the resulting public projection. Stored background-source
rows are translated at the storage adapter before the pure tracker retains
them. The typed schedule scan exposes availability and fixed failure reasons
while retaining validated progress through bounded refreshes. Pure poll
selection and order remain separate from the bounded Lody status child and
collector-owned storage retry. This boundary follows
[ADR 0010](adrs/adr-0010-domain-serialization-boundary.md), and fixed
identity-free failure diagnostics follow
[ADR 0011](adrs/adr-0011-bounded-observability-for-lookups-and-recency.md).
Lody session catalogue entries are not a complete repository inventory: a
repository with no Lody session is invisible to this spike unless separately
supplied as demonstration data. Never mistake a missing item in a partial/error
response for a deletion. A periodic interval around five minutes is a starting
configuration, not a claimed performance result.

## 6. SQLite persistence model

Use SQLAlchemy 2.x async sessions with `sqlite+aiosqlite:///...`, Alembic
migrations, SQLite WAL mode, `busy_timeout`, foreign keys enabled and an
explicitly tested transaction-isolation configuration. The single writer keeps
SQLite's write-serialization limit simple; short API read transactions avoid
WAL checkpoint starvation.

| Table                | Purpose and essential columns                                                                                                                                                                                                                                                                                                                                                                                                           |
| -------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `source_events`      | Append-only journal with `id INTEGER PRIMARY KEY AUTOINCREMENT`, `workspace_id`, `provider_instance`, `stream_id?`, `sequence?`, `source`, `event_type`, `session_id?`, `observed_at?`, `received_at`, `payload_json` and `projection_json?`. Unique `(workspace_id, provider_instance, stream_id, sequence)` when present. The generated `id` orders SSE delivery across providers.                                                    |
| `source_generations` | The `(workspace_id, provider_instance)` key pins `upstream_workspace` and tracks the active `generation` of a secondary source. The original collector keeps its generation in `collector_state`.                                                                                                                                                                                                                                       |
| `sessions`           | `(workspace_id, session_id)` key; `machine_id`, `title`, `agent_type?`, `cli_type?`, `agent_config_id?`, `archived`, `removed`, `state`, `source`, `freshness`, `latest_turn_json`, `active_turns_json`, `last_event_id`, `last_evidence_generation`, `last_metadata_generation`, `last_observed_at`, `last_materialized_at`; optional `repo_full_name`, `project_json`, `branch_name`, `pull_requests_json`, `catalogue_refreshed_at`. |
| `turns`              | `(workspace_id, session_id, user_turn_id)` key; `assistant_turn_id?`, `state`, `duration_ms?`, `last_event_id`. It is a **latest-known projection**; reopened turn transitions remain in `source_events`.                                                                                                                                                                                                                               |
| `collector_state`    | Singleton per workspace: `generation`, `state` (`connecting`, `catalogue_ready`, `following`, `disconnected`, `error`, `stopped`), `started_at`, `last_received_at`, `last_error_summary`, `last_event_id`.                                                                                                                                                                                                                             |

All timestamps are UTC or original Lody Unix milliseconds, with explicit
conversion. Validate observer epoch milliseconds in the inclusive range
`0..8_640_000_000_000_000` before consuming a stream position, so newly
accepted evidence remains representable by the browser date API. Previously
retained values are not rewritten; invalid date conversion renders an explicit
unavailable label while preserving the session. Never use `observedAt` as the
underlying turn execution time: it is the observer's timestamp.
`source_events.id` increases on each committed local update, including
catalogue enrichment and source-health events; it does not attempt to preserve
Lody process sequence across generations.

Store the original validated JSON payload for inspection and forward
compatibility, but expose only bounded, normalized fields via the public API.
This is an append-only spike with **no retention pruning**; document that
database growth needs a later policy.

[ADR 006](adrs/adr-0006-public-turn-previews-and-cursors.md) bounds the public
`activeTurns` array to a deterministic 100-turn preview after sidecar activity
restoration. An exact count, truncation flag, and full-set semantic revision
retain the visible meaning of hidden turns. The private projection and source
payload remain complete; this response boundary does not bound private JSON,
SQL decoding, process memory, or the byte length of individual fields.

### Session chronology

[ADR 0020](adrs/adr-0020-session-event-log.md) separates chronological queries
from board snapshots and replay. The domain classifies journal transitions in
`Observation.changes`. The `EventLog` port serves one workspace at a time. Its
SQLite adapter folds rows independently of the API, which reads only the index.
The observation stream and catalogue remain read-only.

### State directory and database location

Both CLI commands resolve one shared state directory rather than a
working-directory `.ishiban` path. The default is `$XDG_STATE_HOME/ishiban`
when the environment supplies a non-empty absolute XDG state root, and
`~/.local/state/ishiban` otherwise; unset, empty and relative XDG values are
invalid under the XDG Base Directory Specification. An explicit
`--state-directory` override, including a relative path, is authoritative and
unchanged. The directory holds the journal, activity sidecar, `workspace.json`,
collector lock and preference-signing key together with their existing modes
and ownership.

`collect` reads any saved workspace identity after the catalogue read and
before journal initialization. A marker that names another workspace or cannot
be decoded is refused without touching the marker or creating a journal; a
matching identity republishes the requested selector. The connection string is
carried as a SQLAlchemy `URL` object rather than a rendered string, so a state
path containing a URL-significant character such as `?` resolves to the
selected database.

See the [developers' guide](developers-guide.md) for the resolver, marker and
URL-boundary contracts, and the
[users' guide](users-guide.md#choose-the-state-directory) for the default,
override precedence and migration steps.

### Projection merge rules

[ADR 008](adrs/adr-0008-runtime-evidence-policy.md) separates pure runtime
transition plans from their public-projection encoding.
`ishiban/runtime_evidence.py` selects replacement, preservation and named-turn
transitions from typed source records. The shared storage adapter applies those
plans for journal ingestion and on-demand activity resolution, preserving
legacy projection handling and optional field encoding. Cached sidecar
restoration retains its separate validated overlay and watermark checks;
neither persistence boundary changes.

[ADR 0010][adr-010] records the domain and serialization boundary that contains
those rules. Under
[ADR 0018](adrs/adr-0018-observation-and-board-boundaries.md), `SessionCatalog`
and `SessionObservation` expose plain facts. The Lody adapter validates wire
records through `ishiban/protocol.py`. Each attachment owns its stream position
and bounded hand-off. The collector starts reconciliation only after committing
readiness. Incomplete discovery publishes known rows without replacing a
complete sweep baseline. If publication of a complete page fails partway
through, enrichment refreshes its known members from the committed prefix. The
storage adapter translates lifecycle facts into the existing typed journal
representation while retaining original evidence. See
[source port conventions](developers-guide.md#discovery-and-observation-ports).
The execution-watermark rule lives in `ishiban/runtime_evidence.py` as
`advances_execution_watermark`.

- `snapshot` / `session.changed` with `source: persisted`: update current
  session state and reconcile `latestTurn` and `activeTurns` into `turns`.
- Metadata-only projection: apply display metadata and retain last durable
  outcome, marking its evidence as not freshly revalidated when appropriate. A
  never-observed session remains `unknown`.
- `turn.started` / `turn.finished`: update the named turn (by user turn ID),
  recording the transition without requiring its counterpart. Subsequent
  `session.changed` is authoritative for the overall session state.
- `session.removed`: tombstone the session in the materialized view; retain its
  journal and turn history.
- `ready`: update collector catalogue-readiness, not per-session history
  completeness.
- Distinguish `waiting` on permission from **workflow blocked**. They are
  different concepts.

## 7. Falcon read API and SSE contract

All endpoints are versioned under `/api/v1`. For the local spike, bind to
loopback by default and serve the UI from the same origin. A deployment beyond
loopback needs authentication and transport security before it is shared.

| Endpoint                                      | Purpose                                                                                                                                        |
| --------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| `GET /api/v1/snapshot`                        | Consistent list of session projections, collector health and the highest committed `cursor`. Read all in one explicit SQLite read transaction. |
| `GET /api/v1/sessions/{session_id}`           | Latest materialized record, associated turns and bounded recent provenance.                                                                    |
| `GET /api/v1/sessions/{session_id}/activity`  | Resolve unknown activity; `includeKnown=true` also returns current known evidence without another Lody read.                                   |
| `GET /api/v1/session-activity?sessionId=<id>` | Query-based activity fallback for IDs whose path syntax may be normalized.                                                                     |
| `POST /api/v1/sessions/activity`              | Stream up to eight activity results as bounded NDJSON frames.                                                                                  |
| `POST /api/v1/sessions/recency`               | Return per-session latest-history facts for bounded visible-family enrichment.                                                                 |
| `GET /api/v1/events?after=<cursor>`           | SSE replay of committed `source_events` after a cursor, then continuous tail. Supports `Last-Event-ID` on automatic reconnect.                 |
| `GET /health`                                 | Process liveness.                                                                                                                              |
| `GET /ready`                                  | Database readable and migrations present. **Does not** claim the Lody source is connected.                                                     |

Both single-session activity GET routes distinguish an absent projection (HTTP
404) from unavailable local storage (HTTP 503). A failed projection lookup or
sidecar restore skips observation and persistence. A failed save also returns
HTTP 503. The fixed description is `Session activity storage is unavailable.`
The activity batch instead emits a null result for each affected member and
preserves successful siblings.

Each batch frame, including its newline, fits 1,048,576 UTF-8 bytes. A valid
larger member becomes a small `response_too_large` marker while sibling members
continue. The browser may recover that member through the bounded
single-session activity route. An identity too large even for a marker receives
HTTP 413 before the stream starts. This transport limit leaves the private
journal and cache complete; see
[ADR 005](adrs/adr-0005-batched-activity-and-update-cues.md) and
[ADR 006](adrs/adr-0006-public-turn-previews-and-cursors.md).

[ADR 0009](adrs/adr-0009-enrichment-command-query-boundary.md) classifies these
routes without changing them. `GET /api/v1/snapshot`, both session detail forms,
`GET /api/v1/events`, `/health` and `/ready` are retained-data queries that
start no upstream process and write no durable state. The singular and batch
activity routes, recency, agent metadata and pull-request title routes are
bounded enrichment reads: they may start fixed read-only children and may write
only the activity sidecar. The two batch `POST` routes use a body, not a
command contract. Collector commands have no HTTP route. Together with
[ADR 003][adr-003], [ADR 0004][adr-004], [ADR 005][adr-005], [ADR 007][adr-007]
and [ADR 008][adr-008], this boundary separates interface preferences, sidecar
persistence, batching, family projection and runtime evidence policy from the
journal. The route table above remains the public contract.

Session detail returns at most 100 retained turns in ascending
`(last_event_id, user_turn_id)` order. When more turns exist, `nextTurnCursor`
is a fixed-size URL-safe version 2 continuation with a structured scope digest,
event ID, and inclusive rank within that event's turn group. The rank is
counted in the same read transaction and collation as the page query. It is
`null` after the final page. Clients pass it as `turnCursor` on the next detail
request. Malformed, foreign, or version 1 continuations return HTTP 400;
clients restart at the first page after an upgrade. Every request reads the
current materialized projection in its own database transaction, so concurrent
turn updates can shift ranks and change later pages. This cursor does not
promise a frozen historical snapshot. The public session preview and 30 most
recent provenance events remain available on each page. See
[ADR 006](adrs/adr-0006-public-turn-previews-and-cursors.md).

Example `GET /api/v1/snapshot` shape (illustrative data):

```json
{
  "version": 1,
  "workspaceId": "w1",
  "cursor": 8124,
  "collector": {"state": "following", "generation": 3},
  "sessions": [{
    "sessionId": "s1", "machineId": "m1", "repoFullName": "leynos/diapason",
    "state": "waiting", "source": "persisted", "freshness": "synced",
    "lastEvidenceGeneration": 3, "latestTurn": {"userTurnId": "u1", "state": "running"}
  }]
}
```

Example SSE item (the **SSE** `id` is Ishiban's `source_events.id`, not Lody's
`sequence`):

```text
id: 8125
event: observation
data: {"cursor":8125,"source":"lody.observe","eventType":"turn.finished","workspaceId":"w1","sessionId":"s1","projection":{"sessionId":"s1","state":"idle","latestTurn":{"userTurnId":"u1","state":"completed"}},"evidence":{"userTurnId":"u1","outcome":"completed"}}

```

The example omits the other required projection fields for readability. Use
Falcon's `falcon.asgi.Response.sse` and `falcon.asgi.SSEvent`; do not hand-roll
HTTP chunk framing. Emit heartbeats as SSE comments approximately every 15-25
seconds, with `Cache-Control: no-store`, disabled proxy buffering and a
suitable reverse-proxy idle timeout. Close the generator cleanly on client
cancellation. A slow client receives **bounded batches** from SQLite; if it
falls too far behind, close the connection and let it resume, rather than
accumulating unbounded memory.

### No-gap bootstrap and reconnection

1. UI requests `/snapshot` and receives one transactionally consistent state
   and cursor `N`.
2. UI opens `EventSource('/api/v1/events?after=N')`.
3. API streams every persisted row with `id > N`, ordered by `id`, then tails
   new commits. It must re-query SQLite after setting up the tail, closing the
   race between last query and new writes.
4. On an automatic reconnect, `Last-Event-ID` overrides the original query's
   `after` parameter when valid. The browser applies events idempotently and in
   order, ignoring already-applied cursors.
5. On a complete page reload, take a fresh snapshot before creating a new
   `EventSource`.
6. On a future retention gap or invalid cursor, return an explicit
   `reset_required` signal or a documented HTTP error; the client closes the
   old stream and restarts from `/snapshot`. For this unpruned spike, a normal
   old cursor remains replayable.

Source health is a separate persisted event category, not an assumption
inferred from missing session transitions. Every SSE `observation` carries the
session projection as it stood **after that exact transaction**, while `source`
events carry the collector projection. The frontend only applies validated
projections in cursor order: it does not duplicate the Python
turn-classification logic.

## 8. React + Effect v4 presentation

The [TypeScript tooling decision](adrs/adr-0001-typescript-tooling.md) records
the imported quality gates and Bun runtime used for bundling and testing.

Use React + TypeScript (Bun 1.4.x for bundling and testing), Effect **v4 core**
for typed effects, lifecycle management, retry policy and runtime validation,
plus the browser's native `EventSource` for the transport. Wrap it in a scoped
Effect service: acquisition installs listeners; finalization closes the
connection and removes listeners. Validate snapshot and event envelopes at the
boundary with `Schema`; report malformed events as source errors rather than
silently discarding them. Avoid making Ishiban's API depend on the experimental
`effect/encoding/Sse` module unless there is a measured advantage over native
`EventSource`.

Keep an external normalized projection store keyed by
`(workspaceId, sessionId)` and turn identity. SSE updates replace the relevant
session projection directly; the source event is evidence for the inspector,
not an instruction to re-run the server's reducer in TypeScript. React
components subscribe through `useSyncExternalStore` or an equivalent stable
selector adapter. Apply SSE batches with a small coalescing window (for
example, one animation frame) to avoid re-rendering every cell on every update.
Effect owns connection and decoding lifetimes; React owns selection, search,
filters and presentation.

### Reference UI and density

Preserve the supplied mockup's understated, high-density styling: warm paper
background, pine/oxide accents, compact status glyphs, grouped repositories,
inspector, search, matrix/list/panorama modes and accessible larger-target
inspection. The mockup establishes **five workflow columns**: `Planning`,
`Ready`, `Building`, `Refine` and `Merged`, using the user conventions in ADR
002. Each column is five marks wide and wraps to as many rows as necessary. At
overview density, use a panorama of up to three alphabetical banks balanced by
rendered tile rows, targeting at most 35 tile rows per bank and growing a bank
only when three 35-row banks cannot hold all repositories; see
[the developers' guide](developers-guide.md) for the balancing algorithm.
Provide Overview, Compact, Balanced, Roomy, and Comfortable mark sizes. Keep
the repository column `12rem` wide at every density, allowing horizontal
scrolling when bank widths exceed the viewport. Preserve the 6/10/13-item
wrapping behaviour and avoid truncation.

Compact hides evidence glyphs while preserving activity glyphs and complete
accessible labels. Constrain the main area to its grid track so table overflow
belongs to the scroll pane rather than widening the document. Every pulse has a
positioned task owner; list buttons clip their pulse to prevent pane-sized
overlays. Reduced-motion preferences apply to both table and list pulses.

The inspector is an initially hidden, nonmodal right-hand dock. Selecting a
task opens it while the board remains interactive. Its reserved space must
leave a horizontal scroll viewport through which every table column can be
reached. Close and Escape return focus appropriately; opening the panel does
not trap keyboard focus or lock document scrolling. Selected marks reveal
against the pane's client edge, including any vertical scrollbar gutter. A
visible replacement selection cancels an earlier smooth reveal at the current
scroll position. This cancellation state belongs to each pane and expires with
it.

Use solid oxide with a tonal border for a failed latest turn, and the
reference's oxide/amber candy cane for waiting (blocked) activity. Preserve
non-colour labels and glyphs. A brief, reduced-motion-aware pulse marks newly
received session updates; empty placeholders have no pointer feedback.

Real task marks offer a formatted Radix tooltip on pointer hover and keyboard
focus. It headlines the task title and presents repository, workflow stage,
current-tab activity, condition, and evidence provenance as separate labelled
rows, keeping each fact distinct rather than inferring one from another. The
root family supplies task and workflow context; the selected tab supplies
runtime facts, and a provisional selected tab is named explicitly. Opening a
tooltip is passive: it uses the projection already held in the browser and
cannot move the durable cursor, create a pulse, or add a Lody, GitHub, recency,
or activity request. Empty cells remain inert with no tooltip or hover feedback.

A single provider inside the board display applies one shared hover delay and
skip window, while keyboard focus opens the tooltip immediately. While one
tooltip is open, moving a mouse or pen straight to another mark switches to
that mark's tooltip at once and without the entry animation. Touch does not
switch tooltips, and a mark's tooltip stays closed while its task menu is open.
Content is portalled to the document body and positioned with collision
avoidance, so it is never clipped by the scrolling table, the sticky repository
column, or the viewport edge. The tooltip carries a non-interactive pointer to
the inspector, where errors and interactive links remain. It holds no focusable
control. Its visual body is hidden from assistive technology and its concise
description is exposed through the trigger while open. Its stacking level sits
above the sticky board layers and the inspector but below the focused skip
link, and reduced-motion preferences suppress the entry animation. Escape
closes the tooltip before the inspector; moving the pointer into the tooltip
keeps it readable, and focus stays on the mark.

**Live workflow evidence:** A successful catalogue with no PR association is
Planning. A uniquely associated active PR with a `Plan:` title is Ready; a
non-plan draft is Building, and a non-plan ready-for-review PR is Refine.
Merged and closed-unmerged PRs are terminal groups. Multiple confirmed active
PRs classify as Refine when one is a non-plan PR open for review, even if a
separate association has an unknown lifecycle. One known active PR with an
unknown association and multiple active PRs without a confirmed non-plan open
PR remain Unclassified; a missing title on another association does not erase
confirmed Refine evidence. Historical terminal PRs do not override one active
association. The installed Lody CLI omits PR titles, so a bounded read-only
GitHub lookup supplies them. Source outages and cached metadata remain visible.
The original mockup's synthetic workload is explicitly labelled **Demo data**
in an isolated mode.

The application owns a `BoardFeed` contract for supplying an initial snapshot,
ordered projections, annotation revisions and connection status. Each mode has
a separate store, even when its workspace name matches another mode. The
browser adapter checks transport identifiers and decodes untrusted data. The
application checks workspace and session identity, advances the journal cursor
only with a valid projection, and asks for a fresh baseline on a revision
mismatch. Session activity survives metadata refreshes until execution evidence
changes. Cue decisions take an explicit clock value so simulations can verify
quiet enrichment and provider restarts without rendering a board. React owns
subscriptions and expiry timers. The demo uses a finite in-memory feed and
keeps preference edits local. The application owns the live preference queue
across board subscriptions. The queue receives a save function and a diagnostic
sink. The demo writer has no persistence effects. Each live save waits for the
previous response, and only a mounted live board can start a request. This
preserves cookie ordering when a mode switch overlaps a pending save. The feed
signals each snapshot attempt so the application can compare the start of a
retry with the completion of a save. A pending edit takes precedence over the
snapshot requested during it.

The browser adapter reports replay and reconnect failures locally, even when
the server is unreachable. Keep bounded counters with each live connection.
Only fixed categories and counts reach the console. No diagnostic request
should compete with recovery.

Unmounting the live board aborts agent and pull request lookups. A failed title
refresh can fall back to cached details only while the inspector still owns the
lookup. An annotation write already submitted may have committed on the server.
Its response belongs to the originating store, even when the demo uses the same
workspace and task identifiers. On return, the new live store receives saved
annotations through its snapshot and revision stream.

Distinguish visually and semantically:

- Agent activity: pending, running, waiting for permission, idle, unknown.
- Evidence quality: metadata-only, persisted/synced, persisted/unavailable, or
  carried forward from an earlier collector generation.
- Collector health: following, reconnecting, unavailable.
- Workflow stage: justified only by explicit PR association and lifecycle
  facts. Never equate `waiting` with a dependency or `turn.finished` with
  Merged.

Use daisyUI 5 for application-level controls and semantic tokens, and Tailwind
4 for layout and responsive density. Use native buttons for the mark grid and a
labelled complementary region for the docked inspector. Add Radix Primitives
only when an interaction needs them; this inspector has no modal lifecycle.
Keyboard selection and screen-reader labels must identify session title,
repository when known, runtime state, and evidence freshness; support reduced
motion.

CSS bootstrap:

```css
@import "tailwindcss";
@plugin "daisyui";
/* Define Ishiban-specific paper/pine/oxide semantic variables here. */
```

## 9. Verification plan and acceptance criteria

### Contract and unit tests

- Fixtures for every Lody event type, metadata-only snapshots, missing optional
  fields, `ready` semantics, unversioned error records, unknown versions,
  duplicates and invalid ordering.
- Turn finished without observed start; quick completion represented only in
  `latestTurn`; failure/cancellation without an Assistant; same IDs reopened;
  metadata update after durable completion.
- Crash after parse but before commit, and restart after commit: no duplicate
  journal rows, no partial projection, stable Ishiban event cursor.
- Collector source disconnect: previously running turns remain last-known, with
  explicit stale/disconnected evidence; no invented terminal events.
- Simulated catalogue refresh changes a repository association without
  inventing a Lody observer event.

### Integration and UI tests

- Run a deterministic fake Lody CLI executable against a temporary SQLite
  database and real Falcon ASGI app; verify append, projection and SSE replay
  end to end. A real authenticated Cloud workspace smoke test is a separate,
  explicitly recorded acceptance step, not assumed by fixture success.
- Bootstrap race: an event committed between snapshot and EventSource
  connection appears exactly once in the UI.
- Browser disconnect/reconnect/reload, `Last-Event-ID`, out-of-order delivery,
  duplicate events, slow reader and graceful shutdown.
- 1,000 historical metadata-only sessions without proportional history-room
  consumption (validate Lody observer behaviour separately), and a synthetic
  workload of 120 repository rows with uneven mark counts.
- Visual regression for 5, 6, 10, 11 and 13 marks per stage in demo mode;
  keyboard focus, the docked inspector, and responsive panorama.
- Confirm *no* endpoint, CLI invocation or UI control mutates Lody.
  Source-health failures remain visible while the API itself stays healthy.

**Spike exit criteria:**

1. Real Cloud observer can attach to the configured workspace, ingest v1
   messages and persist a durable local journal.
2. The collector restarts cleanly without duplicate processing or false
   terminal outcomes.
3. A user can refresh or reconnect the live board and recover the same
   materialized session state from snapshot plus SSE replay.
4. An inspector shows source event provenance and distinguishes fresh durable
   evidence, metadata-only unknowns and stale observations.
5. Panorama handles the 120-repository demonstration without stage truncation
   or misleading live-data classification.
6. The final [spike report](observation-spike-report.md) records bounded
   latency, CPU, RSS and file-descriptor measurements (including the `lody`
   child), SQLite write throughput, SSE fan-out, observed failure cases, and
   missing Lody metadata fields, with measurement limits stated.

Do not set arbitrary performance thresholds as passing evidence before
measuring a real workload. Record latency from **local SQLite commit to
rendered UI** separately from upstream Lody/GitHub observation latency.

## 10. Suggested implementation sequence

**Increment A: durable observer.** Implement schema fixtures, subprocess
supervisor, protocol validation, SQLite WAL, transactional journal and
session/turn projections. Prove failure and restart semantics before adding a
UI.

**Increment B: query and replay.** Implement Falcon snapshot/detail/SSE APIs,
transactionally consistent cursor hand-off, replay and source-health events.
Test with a synthetic observer and actual HTTP client.

**Increment C: live interface.** Port the mockup's design system into React
components, wire an Effect-managed EventSource client, implement the session
fleet and inspector, then run the 120-repository density regression. Keep
synthetic and live datasets unmistakably separate.

**Increment D: operational smoke and findings.** Test one authenticated Cloud
workspace; document gaps, resource usage and the next narrow upstream change
worth proposing. No production hardening without evidence from the spike.

## 11. Risks, trade-offs and follow-on decisions

| Risk                                                            | Containment in the spike                                                                                                                  |
| --------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| Lody CLI observation cannot attach to local-only OSS deployment | Declare Cloud authentication prerequisite; track local daemon adapter as a future upstream request.                                       |
| Observer misses history-only changes of unopened idle rooms     | Preserve its documented limits; use targeted single-session observation later if needed.                                                  |
| Source has no durable replay cursor                             | Store Ishiban-local append-only log; reconcile new Lody snapshots after every restart. Historical unseen transitions are not recoverable. |
| Repository/task/stage associations absent                       | Catalogue and associated GitHub PR metadata bridge, explicit Unclassified group, no activity-based stage inference.                       |
| SQLite lock contention or SSE polling overhead                  | One writer, short reads, WAL, one API worker and measured fan-out; use a broker only when justified.                                      |
| Native EventSource reconnect masks a lost source                | Persist explicit collector-health events; surface observation generation and staleness.                                                   |
| Lody auth expiry or provider failures                           | Distinguish auth errors from transient outages; bound retries; never put credentials in logs or frontend.                                 |
| CI/PR visibility not covered                                    | Later Ghillie feed or Lody PR metadata enhancement; do not silently repurpose execution state as PR state.                                |

The authentication-expiry row remains open:
[ADR 0011](adrs/adr-0011-bounded-observability-for-lookups-and-recency.md)
records why the POC does not infer an authentication category from an ambiguous
CLI failure and defers that distinction to a later rollout.

**Future integration seam:** Ghillie can eventually provide independent GitHub
PR, review and CI projections; another adapter can supply df12 work-item and
workflow-stage mappings. Join those facts to Lody sessions using explicit
identifiers and provenance. That is a follow-on design, not part of this spike.

## 12. Sources and verification boundary

- [Lody CLI observation specification](https://github.com/LodyAI/Lody/blob/main/specs/cli-session-observe.md)
- [Lody observer implementation](https://github.com/LodyAI/Lody/blob/main/apps/cli/src/commands/session-observe.ts)
- [Lody workspace observer](https://github.com/LodyAI/Lody/blob/main/apps/cli/src/commands/session-observe-workspace.ts)
- [Lody session CLI catalogue implementation](https://github.com/LodyAI/Lody/blob/main/apps/cli/src/commands/session.ts)
- [Falcon ASGI SSE API](https://falcon.readthedocs.io/en/stable/api/request_and_response_asgi.html)
- [Effect v4 documentation](https://effect.website/docs/v4/onboarding)
- [daisyUI React/Tailwind installation](https://daisyui.com/docs/install/react/)
- [Radix Primitives](https://www.radix-ui.com/primitives)
- Supplied `reference/ishiban-mockup.html`, specifically its five-stage schema,
  120-repository panorama, density toggle, inspector and wrapping logic.

**Source-derived claims** above concern the current Lody implementation and
published library APIs. **Proposed contracts** such as `/api/v1/events`, the
SQLite tables, `Unclassified sessions`, cursor handling and test plan are
Ishiban design choices, not features Lody already provides.

## Inspector session links and error details

Provider-aware projections carry a destination and supported actions. The board
filters by family owner and retains offline rows. Opening a family uses the
same destination contract as the inspector. Only the adapter constructs a URL
from the validated route. The inspector scopes agent and pull request queries
to the selected workspace and revision and cancels obsolete work. The server
checks that pair independently before each agent read, title refresh and title
read. The browser checks responses again because the selection can change in
flight. Demo sessions never start these reads.

Visible messages use the same owner route. The session viewer requires the
`history` action before a request, and the server resolves the recorded owner
again. It never reads through another provider after a missing owner, a missing
capability or an outage. The response carries the board workspace, the public
session ID and the requested revision; the upstream identities stay private.

Before requesting agent details, the inspector requires `agent` in the selected
session's `supportedActions` list. If the list is absent, only a legacy session
without a `providerInstance` can trigger an agent read.

For legacy sessions the inspector links to the originating Lody workspace.
Snapshot navigation metadata may include the configured `workspaceSlug`; absent
a usable slug, the workspace-qualified native session URI remains available.
Demo sessions must not generate links to fictitious Lody sessions.

An optional source-supplied turn `error` is retained in bounded public turn
JSON for failed outcomes and rendered as plain text in the inspector. Missing
error details are labelled explicitly. This extension is accepted on snapshots
and turn-finish envelopes, but the installed observer does not currently emit
the provider diagnostic. The CLI's visible transcript also omits it. Neither
assistant text nor unrelated collector errors may substitute for the failed
turn's actual diagnostic. Reopened turns clear stale errors.

## Remembered controls and lazy activity

[ADR 003](adrs/adr-0003-interface-state-and-lazy-activity.md) defines signed
MessagePack cookie storage for density/presentation and read-only lazy
activity. The footer discloses the preference cookie. These mechanisms remain
separate from the durable journal: lazy results preserve the local event
cursor, do not claim a collector generation, and update frames without a pulse.
Only visible real unknown sessions trigger bounded, deduplicated reads; stale
responses cannot overwrite newer journal evidence.

Task-cell feedback has its own stacking context beneath the sticky repository
column. Selected marks and pulse overlays disappear behind that opaque column
when scrolled underneath it. Panorama banks have zero horizontal padding so the
sticky column does not jump when scrolling begins.

The inspector copies the selected tab’s public Ishiban session ID. It lazily
resolves agent type and configuration display name through a bounded TTL cache.
The inspector chooses the top PR in a stack before resolving its name; a
prerequisite title arriving later cannot replace it. GitHub branch/fork facts
used by the inspector and collector identify graph tips, with lifecycle,
merge-time and stable-URL fallback when relationships are unavailable. The
collector persists the selected primary PR's target-branch provenance; the
exact PR title is the linked heading, the session title remains a subtitle, and
PR links show muted numbers. Missing names for terminal PRs are resolved on
inspector demand. Metadata-only unknown updates must not erase browser-local
on-demand activity; fresh execution evidence and workspace changes retain
precedence.

The collector and inspector share a bounded repository default-branch cache.
`DefaultBranchCache` holds at most 256 repositories for a one-hour monotonic
TTL; `repository_default_branches` persists branch names with wall-clock
observation and last-use times. The collector writes its discoveries back; the
inspector only seeds its process-local memo from the table. Seeding preserves
the remaining TTL, adopts a newer shared observation and never replaces a newer
local value; the upsert keeps the newest observation and prunes by last use.
[ADR 009](adrs/adr-0009-enrichment-command-query-boundary.md) records the
collector-owned read-through boundary. The collector resolves a repository
default only from the primary PR's own repository and refreshes a cached
terminal PR once that default expires.
[ADR 012](adrs/adr-0012-primary-pr-target-evidence.md) records the selection
rule, retention policy and diagnostics.

[ADR 0004](adrs/adr-0004-persist-on-demand-activity.md) extends the original
activity lifetime with a workspace/session cache in a separate SQLite sidecar.
API snapshots, detail and SSE restore those runtime fields onto current
metadata; the durable journal and raw replay readers remain unchanged.
Collector execution watermarks invalidate older cached outcomes even across
missed updates. Refreshes and process restarts retain failures and supplied
diagnostics without creating events or collector evidence generations.

## Batched cold reads and restart cues

[ADR 005](adrs/adr-0005-batched-activity-and-update-cues.md) adds progressive
batched activity reads with four shared observer slots. Metadata-only revision
changes retain pending reads; actual execution watermarks invalidate them. The
browser establishes a quiet baseline during collector startup and compares
meaningful facts for subsequent pulses. Restart replay remains in the journal
without creating a flood of update animations.

## Logical session families

[ADR 007](adrs/adr-0007-session-tab-families.md) accepts one board entry per
root session family, linked only by `parentSessionId`. The root supplies PR,
branch, title, and workflow context; each actual tab retains its own runtime
state, errors, agent details, and public session ID. `SessionFamily` is a
presentation view and leaves journal, API, and cache identities untouched.
Inspector URLs retain the root route and add `?tab=session:<actual-member-id>`
for a selected tab.

[ADR 0023](adrs/adr-0023-lody-admission.md) applies one durable Lody budget to
both CLI processes. Only explicit requests can initiate bounded per-member
`latestHistoryAt` reads in the running application. Exact history time selects
activity only when all member reads are available. While reads are pending or
unavailable, running is the provisional choice under the
one-active-tab-per-logical-family assumption; successful empty history uses
`createdAt` for comparison. Workspace, member, and execution-watermark checks
reject late facts. Selection-only recency changes are quiet, while meaningful
runtime changes pulse the family after a quiet startup baseline.

The shared session-show reader serves recency and inspector agent metadata
through at most two CLI children, identity and watermark singleflight, bounded
LRU/TTL caches, and a 45-second queue-inclusive deadline. It is process-local;
an API restart leaves durable activity facts and admission deadlines intact.
Board and resource integration have passed the repository gates and local
browser acceptance checks; hosted Chromium evidence is not available. The
ExecPlan records candidate revisions and the remaining review work.

[adr-003]: adrs/adr-0003-interface-state-and-lazy-activity.md
[adr-004]: adrs/adr-0004-persist-on-demand-activity.md
[adr-005]: adrs/adr-0005-batched-activity-and-update-cues.md
[adr-007]: adrs/adr-0007-session-tab-families.md
[adr-008]: adrs/adr-0008-runtime-evidence-policy.md
[adr-010]: adrs/adr-0010-domain-serialization-boundary.md

## Local agent interface

The [MCP adapter decision](adrs/adr-0022-local-mcp.md) keeps the observer
read-only. An agent reads the same public projections as the browser through a
sibling adapter. The [capability matrix](mcp-capabilities.md) distinguishes
local editing from provider reads and text-only command previews.
