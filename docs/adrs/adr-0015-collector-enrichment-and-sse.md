# Architectural decision record (ADR) 0015: Collector-owned activity and recency enrichment over SSE

## Status

Accepted on 2026-12-09. Amended on 2026-12-13 for typed selection evidence and
idle-status confirmation, on 2026-12-19 for published recency state, explicit
guarded-write outcomes and independent provider lifetimes, on 2026-12-20 for
peer routing and supervision boundaries, and on 2026-12-26 for the
[paced queue](#2026-12-26-paced-queue-for-quiet-sessions) that replaces three
of its sweeps. It supersedes browser-driven viewport polling for unknown
session activity and multi-session family recency in [ADR 004][adr-0004],
[ADR 005][adr-0005], [ADR 007][adr-0007], and [ADR 009][adr-0009].
Inspector-only metadata lookups (`GET /api/v1/session-agent` and
`GET /api/v1/session-pull-requests`) remain bounded on-demand API reads.

## Context

Before this decision, the browser watched rendered task marks with
`IntersectionObserver` and issued batched `POST /api/v1/sessions/activity` and
`POST /api/v1/sessions/recency` requests to `ishiban serve`. In turn,
`ishiban serve` launched read-only `lody session observe --json` and
`lody session show --json` subprocesses independently of `ishiban collect`.
That was the former behaviour; the collector now owns proactive reads.

That split caused three practical problems during live workspace observation:

1. **Cross-process Lody contention.** Both `ishiban collect` (catalogue,
   background-task probes, live-status sweeps, stale-active reconciliation) and
   `ishiban serve` (unknown-activity and family-recency batches) spawned
   concurrent `node lody` child processes without a shared concurrency budget.
2. **Ephemeral family recency.** Because `latestHistoryAt` lived only in a
   short-lived API TTL cache and browser memory, every page reload re-issued
   `lody session show` lookups, and off-screen multi-session families remained
   provisional until scrolled into view.
3. **Browser complexity.** Viewport tracking, batch packing, NDJSON framing,
   budget caps, and transport cooldowns added hundreds of lines of stateful
   browser code for data that the collector can compute once and push over the
   existing Server-Sent Events (SSE) stream.

## Decision

Adopt Option 1 (unified collector enrichment with quiet journal updates over
SSE):

1. **Single collector-owned Lody concurrency budget.** `ishiban collect` owns a
   single shared `asyncio.Semaphore` (`COLLECTOR_LODY_CONCURRENCY = 4`) across
   its live-background sweeps, stale-active reconciliation, unknown-activity
   resolution, and multi-session family recency probes. The long-lived observer
   and catalogue reads run outside this shared four-slot budget.
2. **Collector-owned unknown-activity resolution.** After catalogue readiness,
   `ishiban collect` periodically selects non-removed projections whose
   `state == "unknown"` (unarchived first, newest `lastMessageAt` first,
   bounded at 64 per sweep, rotating the page across sweeps), queries bounded
   `lody session observe --json` under the shared semaphore, and commits
   verified persisted observations through an atomic watermark-guarded
   `ishiban.storage.enrichment_writer.enrich_unknown_activity` journal write.
   Each enrichment projection carries `activitySource = "collector"` so
   connected browsers suppress update pulses when the enrichment event arrives
   over SSE. The separate `"lazy"` source remains reserved for unjournalled,
   on-demand reads. An in-flight activity read preserves newer catalogue
   metadata inside its guarded journal transaction. Live observer observations
   and turn transitions clear `activitySource` so genuine runtime changes
   continue to pulse normally.
3. **Collector-owned multi-session family recency.** `ishiban collect` resolves
   `parentSessionId` families using the same present-record and cycle rules as
   `src/session-families.ts`, selects only members of multi-session families
   (two or more members, unarchived roots first, rotating at most 64 per
   sweep), and probes `lody session show --json` only when a member has not
   been checked for its current `lastActivityEventId` watermark or its catalogue
   `lastMessageAt` has advanced. A member whose earlier read was unavailable
   remains unchecked and is selected again even when its execution watermark
   and message timestamp are unchanged. Verified results persist
   `latestHistoryAt` (`str | None`), `recencyChecked: true`,
   `recencyActivityEventId`, and `recencyCheckedMessageAt` onto the session
   projection through
   `ishiban.storage.enrichment_writer.record_session_recency`, which commits a
   quiet journal row only when a field changes. The stored message timestamp is
   compared again after a collector restart. Repeated persisted snapshots with
   unchanged execution carry recency forward to the new activity watermark.
4. **Pure snapshot and SSE consumption in the browser.** `GET /api/v1/snapshot`
   and `GET /api/v1/events` include persisted `latestHistoryAt`,
   `recencyChecked`, `recencyActivityEventId`, `recencyCheckedMessageAt`,
   `activitySource`, and one explicit `recencyState` (`available` or `pending`)
   on public session projections. Python derives `recencyState` from
   `recency_matches_activity_watermark` in `ishiban.enrichment_candidates`; a
   checked projection without a matching execution watermark publishes
   `pending`. `src/recency-facts.ts` maps that published state to `RecencyFact`
   entries without comparing raw activity watermarks, and
   `recencyFactsFromSnapshot` passes them to `groupSessions`. Browser-side
   `IntersectionObserver` polling (`src/lazy-activity.ts`,
   `src/session-recency.ts`, and their NDJSON batch transport helpers) is
   retired.
5. **Preserved boundaries.** Read-only upstream invariants remain unchanged:
   no task dispatch, session mutation, or transcript scraping is permitted.
   Inspector-only metadata routes (`GET /api/v1/session-agent`,
   `GET /api/v1/session-pull-requests`) remain bounded on-demand reads. Legacy
   activity and recency API routes remain mounted for backwards compatibility,
   but the Ishiban board UI no longer calls them.
6. **Typed selector boundary.** Stored session projections are untrusted
   mappings at the storage boundary. `ishiban.storage.enrichment_projections`
   validates and translates them into `EnrichmentProjection` values before pure
   selection in `ishiban.enrichment_candidates`. `ishiban.enrichment_selection`
   translates wire catalogue rows into domain `CatalogueFacts`, and
   `EnrichmentCandidatePager` selects stateless pages from explicit offsets
   while `CollectorEnricher` owns rotation advancement;
   `EnrichmentSweepExecutor` in `ishiban.enrichment_sweep` orchestrates bounded
   workers and guarded writes. `ishiban.enrichment_readers` makes injected,
   caller-owned and executor-owned reader ports explicit, while
   `ishiban.enrichment_idle`, `ishiban.enrichment_commits` and
   `ishiban.enrichment_sweep_logging` own idle-contradiction policy, guarded
   commit dispatch and sweep reporting. `ishiban.enrichment_families` resolves
   parent graphs over domain facts; `ishiban.session_status` owns bounded
   transport for both status readers and returns typed outcomes, while
   `ishiban.session_status_decode` decodes typed facts and reports malformed
   frames as a protocol failure. Private fence and message-revision fields
   remain opaque storage-issued tokens validated by guarded writers. These
   boundaries keep storage and transport effects out of pure candidate policy.
   Injected activity and show readers receive the same public watermark and
   private evidence as the owned readers, including message time and revision
   for show reads. Aggregate sweep diagnostics count the recency page selected
   after activity writes because a quiet execution change can add a candidate.
   The guarded writers return explicit `EnrichmentCommitted`,
   `EnrichmentDuplicate` or `EnrichmentDeclined` outcomes; only a new
   `EnrichmentCommitted` result advances a sweep count, while duplicates,
   declined writes and superseded generations do not count as commits.

## Consequences

- `ishiban collect` is the sole Lody subprocess owner for board rendering,
  coordinating enrichment, stale-active and live-background probes under one
  four-slot concurrency bound; the long-lived observer and catalogue reads run
  outside it.
- `ishiban serve` serves board snapshots and live updates purely from SQLite
  and SSE without spawning Lody subprocesses during board browsing or reloads.
- Multi-session family recency survives browser reloads and settles off-screen
  families proactively without viewport scrolling or a 512-member browser cap.
- Quiet enrichment commits advance the durable journal cursor while preserving
  quiet visual semantics: neither unknown-activity backfill nor recency updates
  pulse board tiles.
- Re-running the collector reconciles unchanged projections as no-ops and
  re-probes only members whose execution watermark or message timestamp has
  advanced, or whose earlier read was unavailable and left them unchecked.

## 2026-12-12 freshness clarification

An unavailable persisted activity read skips that member and leaves other
bounded sweep work running. A quiet targeted read must retain a proven failed
turn if the new result omits its turn. A changed execution advances the
activity watermark and invalidates confirmed recency without discarding
last-known history. Catalogue writes publish the latest message timestamp and
make recency provisional as soon as that timestamp advances. The guarded
recency writer rechecks both execution and message time under the storage
transaction lock, so an in-flight result cannot restore a stale confirmation.

## 2026-12-13 private cache-fence clarification

The collector's generation-owned activity and show readers can outlive many
sweeps. A rejected in-flight activity read must not remain reusable when an
unknown persisted observation changes a turn without advancing ADR 004's public
`lastActivityEventId`. The collector includes the private enrichment execution
fence in its activity cache key. Its show reader keys by that fence too, along
with a private monotonic message-evidence revision. Catalogue changes advance
that revision even when `lastMessageAt` moves from null to a timestamp and back
to null between sweeps. The guarded recency writer compares the captured
revision inside the transaction, preventing that ABA sequence from confirming
an obsolete show result. Both private values stay out of public projections,
and the existing bounded cache capacities and lifetimes still apply. Direct
legacy recency writes without a captured revision retain their previous guard
behaviour.

## 2026-12-13 unknown-evidence fence

ADR 004 keeps `lastActivityEventId` stable for `unknown` and metadata-only
observations. A persisted `unknown` snapshot can nevertheless change the latest
or active turns. The collector records that event ID in the private
`_enrichmentEvidenceEventId` projection field and clears `recencyChecked`.
Unknown-activity and recency reads capture this fence before their subprocess
work, then compare it under the shared write lock. A fresh activity read after
the change uses a distinct journal stream. This fence does not alter the public
activity watermark or the append-only journal. Public session projections omit
the private field. Older projections without it use their public watermark as
the fence, so valid recency writes remain possible.

Catalogue message time becoming null also makes checked recency provisional.
The recency writer rejects a show result based on the former timestamp, while
legacy projections without a stored `lastMessageAt` remain eligible. A first
check can also commit when the stored time is null but the current catalogue
already supplies a timestamp. The candidate records that null basis before the
read so a later transition to null rejects older in-flight work.

## 2026-12-13 typed selection and idle confirmation

Unknown activity candidates may be enriched only from a persisted, synced
observation. If the current catalogue says idle but that observation retains a
stale active state, the collector asks the bounded status reader for
identity-checked persisted status. An unavailable or malformed status leaves
the projection unknown and eligible for a later sweep. Only confirmed idle
without an active turn normalizes the observation to idle; contrary status does
not erase the observed active evidence.

The pager selects at most 64 activity candidates and 64 recency candidates,
rotating each offset between sweeps. The executor runs at most two enrichment
tasks at a time, while enrichment, stale-active and live-background probes
share the four-slot semaphore; the long-lived observer and catalogue reads run
outside it. A worker failure does not discard successful sibling results.
`CollectorEnricher` advances its rotation offsets only after the selected sweep
completes, so a failed sweep retries the same page. Its scheduler retries a
transient storage `OperationalError` after the fixed sweep interval. The
candidate selectors consume typed projection facts and the persisted family
graph; they do not read storage, invoke Lody, or access the clock. Status reads
preserve the opaque session ID after `--` and use the bounded JSON reader's
byte and deadline limits.

[adr-0004]: adr-0004-persist-on-demand-activity.md
[adr-0005]: adr-0005-batched-activity-and-update-cues.md
[adr-0007]: adr-0007-session-tab-families.md
[adr-0009]: adr-0009-enrichment-command-query-boundary.md

## 2026-12-19 published recency state and explicit write outcomes

The browser no longer decides whether persisted family recency is available.
`ishiban.public_projection.public_session` derives one explicit `recencyState`
from `recency_matches_activity_watermark` and includes it in snapshot, detail,
SSE and activity projections. A checked projection without a persisted
`recencyActivityEventId`, or whose watermark no longer matches execution,
publishes `pending`; only a confirmed match publishes `available`. The browser
maps the published state to `RecencyFact` and never compares
`recencyActivityEventId` with `lastActivityEventId`.

The quiet-activity invalidation rule for `recencyChecked` lives in the domain as
`ishiban.runtime_evidence.quiet_activity_invalidates_recency`. The enrichment
writer decodes stored execution facts through the storage adapter and calls
that rule; its remaining guard checks stay at the writer boundary. Guarded
writes return typed `EnrichmentResult` outcomes so duplicate activity rows and
superseded generations are not counted as new commits.

## 2026-12-19 independent provider lifetimes

One workspace lock and one journal cursor cover all providers. Give each
configured instance its own observer, generation, readiness phase, catalogue
membership, checkpoint reader, retry clock and diagnostic recorder. Use a
maximum of four attached sources and two concurrent catalogue refreshes. One
refresh per source prevents any one provider from occupying both slots. Cancel
an admitted refresh after 120 seconds and await cooperative cleanup before
admitting the next worker. This leaves time for several bounded reads within
the five-minute interval. The Cuprum reap exception in
[ADR 013](adr-0013-cuprum-command-execution.md) still applies. A workspace
mismatch retires the conflicting worker and leaves the stored identity and
healthy siblings intact. Serialize only short database transactions across
workers. Cancel and reap each generation before starting its successor.

Each observer owns the targeted reads for its instance. Share the four slots
across observers, but cancel only the departing generation's workers. A healthy
peer must keep reading even while the primary reconnects. Keep pending cache
loads separate by generation and drain them before backoff, even when their
last waiter has already left. A permit stays with a loader through teardown.
Restrict unknown-activity candidates to the worker's available providers before
applying the 64-member page limit. This keeps unrelated sessions out of the
rotation without changing the shared concurrency budget.

Reserve a share of the four targeted-read slots per provider before entering
the shared semaphore. An entire page of slow native probes must not queue ahead
of another observer. Keep this allocation fixed while an owner is idle so a new
read can start even if other providers are blocked in teardown. Retained
readers also participate. When more than four owners need slots, admit one
waiter per owner to the shared queue. Progress then depends on an active reader
releasing its slot. The Cuprum reap exception still applies.

Refusal suspends targeted online reads for that provider. Keep the next
catalogue poll deadline across generations, including a cancelled read.
Catalogue polling can update known metadata during backoff without replacing
complete sweep membership. This limits egress while retaining visibility of new
discoveries. See [issue #133](https://github.com/leynos/ishiban/issues/133) for
the rate-limit interaction and
[PR #130](https://github.com/leynos/ishiban/pull/130) for the separate polling
work. This decision adds no polling-only mode. When integrating that mode,
distinguish explicit polling from a refused stream. Check that a polling worker
drains its own cached reads on shutdown, that refusal still suspends targeted
reads and that healthy peers keep progressing in both cases.

`tests/test_source_coexistence.py` exercises the interaction by running
explicit catalogue ticks against a disconnected primary while a peer stream
backs off. The hosted title changes during the refusal. The peer resumes at its
own checkpoint. [Issue #165](https://github.com/leynos/ishiban/issues/165)
tracks the separate integration of the draft scheduler and CLI.

Snapshots and committed health events expose a provider's own phase and
generation. The board compares each session to its owner's generation and
establishes quiet startup baselines separately. A recovering source cannot
silence changes from a healthy neighbour. Retain explicit removal as the only
authority to tombstone a session, including after complete discovery.

## 2026-12-20 peer activity and recency routing

`EnrichmentSweepExecutor` still schedules bounded workers. It selects the
reader for the recorded owner. For a peer, `ProviderEnrichment` in
`ishiban.provider_enrichment` uses the captured `ProviderSweep` and a commit
dispatcher scoped to that provider. A stale activity or recency result cannot
reach the dispatcher, even if it carries a value. An admitted observation still
needs to pass the writer's generation and evidence checks.

## 2026-12-20 supervision boundaries

A collector uses the same lifecycle commands for a primary or secondary source.
The peer journal adds checkpoint lookup and identity reservation. Keep
source-health transitions in pure policy and enforce their decisions inside the
generation transaction. An accepted observation records its receipt even when
its startup phase is stale. Return phase changes to the transaction owner so a
rollback cannot announce a transition. The generation queries never reject a
command on the caller's behalf.

Separate worker construction and catalogue reconciliation from the shared
refresh budget. The worker's refusal clock survives cancellation and a change
of observer generation. Restoring retained background facts is a local query,
independent of permission to probe the provider. Observer adapters pass an
explicit group to the shared cache so that draining one generation cannot
cancel another worker's reads. The
[supervision contract](../developers-guide.md#source-supervision) lists the
ports, counters and bounded diagnostics.

## 2026-12-24 offline catalogue polling during refusal

An online catalogue read during refusal backoff can renew the refusal. The
bounded five-minute poll therefore reads only `SourcePorts.offline_catalogue`,
which for Lody is its local cache. A source without that port gets no poll, and
never an online one. Neither case counts as recovery: health stays
`disconnected` and known sessions stay. Online reads resume when a new observer
generation starts after the backoff.

## 2026-12-24 native probe submission and catalogue wake-ups

A native status sweep submits at most four probes at a time through
`run_bounded_workers`. It used to create a task for each of up to 64
candidates. Their permit requests queued ahead of later metadata and activity
reads, which could reach their time limit before they started. The semaphore
still sets the shared limit; the worker count now keeps its queue short.

Stale-active reconciliation starts its next sweep when a catalogue is
published, or after 60 seconds if none is. A new catalogue can show that a
session is idle, and waiting for the interval kept the old label on the board.
A sweep that a newer catalogue overtakes stops reading, because the publication
fence would refuse those results anyway.

## 2026-12-26 paced queue for quiet sessions

The unknown-activity, native-status and stale-active sweeps started reads for
up to 64 sessions at a time, whether or not anything had changed. Most of those
reads could not help. A synced `unknown` answer stayed unknown, so the next
sweep asked again. One queue in `ishiban collect` now replaces all three. See
[issue #187](https://github.com/leynos/ishiban/issues/187).

- **Order.** A session joins the queue when it has had no update and no poll
  for ten minutes. The session that has waited longest goes first. Any update
  starts its wait again. An update is a change of state, turn or message time,
  not a replayed event, so a reconnect does not count as activity. The first
  scan has no earlier scan to compare with. It counts the wait from the later
  of the last message and the receipt of the last execution event.
- **Pace.** At most one read starts in any ten seconds. The interval runs from
  the end of one read to the start of the next, because an admitted read can
  still wait for a process permit. The first read also waits one interval, and
  the queue survives observer generations, so neither a restart nor a reconnect
  causes a burst. Slow reads and a longer queue lengthen the waits.
- **Back-off.** The wait doubles after each poll that finds nothing new, up to
  one hour. A session that shows native background work stays at ten minutes,
  so that its label can clear.
- **Failed activity reads.** An activity read that reaches its time limit, or
  gives no usable answer, says nothing about the session. It is tried again
  after two minutes. That wait doubles separately, up to one hour, so a failure
  does not lengthen the usual wait. Sessions that have waited longer still go
  first. The other two kinds of poll still count a failed read as finding
  nothing.
- **Time limits.** One activity observation may take 45 seconds instead of the
  20 seconds in [ADR 0005][adr-0005] and [ADR 0009][adr-0009]. Lody can need 40
  seconds to synchronize a session on a busy host. The total lifetime, which
  includes the wait for a permit, is 90 seconds.
- **Completed turns.** Lody can answer `unknown` and still report how the last
  turn ended. A synced, persisted `unknown` whose last turn completed, with no
  turn in progress, counts as `idle`. This is an inference: Lody has not
  confirmed it. A failed or cancelled turn does not count. The journal keeps
  Lody's own answer. `resolved_state` in `ishiban.runtime_evidence` applies the
  rule to every observation, so a replay cannot undo it. Such an answer is
  known activity for the watermark in [ADR 0004][adr-0004].
- **Final answers.** Any other synced, persisted `unknown` observation is final
  until the session changes. It is not journalled, because it adds no evidence.
  The `settled_sessions` table keeps the state, turn and message time that it
  answered for, so a restarted collector does not ask again. It also keeps the
  private execution fence. Removal moves that fence, so a session that is found
  again with the same facts is asked about again. The private message revision
  does the same for a message time that changes and then returns to its earlier
  value. An answer that an update overtook during the read is not stored. The
  key also names the rule that produced the answer. An answer from a build
  without the rule for completed turns therefore lapses, and the collector asks
  once more.
- **Skipped polls.** A poll that gains no process permit has read nothing. The
  session is tried again after ten minutes, whatever its wait was, and a
  finished turn keeps its check. A read that started and failed does use up the
  check.
- **Finished turns.** A session is checked once, a minute after its turn ends,
  ahead of quiet sessions. A stored active state that the catalogue contradicts
  counts as a turn end that was missed. So does a finished turn on a session
  that the queue has not seen before, if its last message is recent or the
  observer saw the turn end. A private mark in the projection records such an
  end. A turn that ended between two observer generations gets no mark, because
  its age is unknown. The `checked_turns` table keeps the last turn that had
  its check, so a restart or a replay does not repeat it. A session without a
  message time starts its wait when it is first seen.
- **Eligibility.** Archived and removed sessions never join. Each session gets
  the one read that can help: a stale-active repair, an activity read or a
  native status. The former rules for native status still apply: an unmerged
  session with a message in the last 24 hours. Visible native background work
  also admits an older session. Schedules and automations do not, because they
  come from the catalogue and a native status cannot clear them. A finished
  turn admits one for its single early check, because the message time comes
  from the five-minute catalogue read and can lag behind the turn. The limit is
  applied when a session is chosen, not again while its poll waits for a permit.
- **Rate limits.** A Lody diagnostic that reports a rate limit pauses the queue
  for five minutes. It then resumes at the same pace. A failed CLI read does
  not say whether a rate limit caused it, so only the observer can report one.
  The pause is not stored. A collector that restarts during one still waits ten
  seconds for its first read, and the next report pauses it again.
- **Last check.** A chosen poll can wait for a shared process permit. When it
  gets one, it checks the pause and the session's stored activity again. An
  update, an archive or a removal declines the poll. A declined poll starts no
  process and records no outcome. The next scan then restarts the wait after an
  update, or drops the session.

Each kind of read keeps its reader, revision checks and guarded write. The
queue decides only when to call them, for one session at a time. The paragraphs
above about activity pages, activity rotation, native probe workers and the
60-second stale-active interval describe the former design.

The queue does not limit the observer stream, the five-minute catalogue read,
family recency or the on-demand API reads. Family recency keeps its page of 64
members, its rotation and its two workers.

### 2026-12-28. Share the pace across attached providers

Primary and peer workers share one order, one `ReadPacer` and one pause. Keep
each provider's timers in its own `QuietQueue` so identical session IDs cannot
overwrite each other. When a read slot opens, compare the earliest due turn
across active providers, then the oldest ordinary wait. This requires a scan
from each participating generation and can delay a read behind a slow scan. A
disconnect or storage failure withdraws the provider from that comparison. Only
the winning generation uses its readers. The worker with the next slot holds
the poll lock until its read finishes, including the wait for a process permit
and any separately paced idle confirmation. This prevents overlapping reads
even when a provider takes longer than ten seconds. A slow provider can
therefore delay other providers' polls. Live events are not delayed.

Select peer capabilities by provider instance and upstream workspace. Reject
archived or removed sessions in the selection rule as well as in the query. A
change from active to unknown needs an explicitly terminal turn to earn an
early check. Record the user ID, assistant ID and state as a JSON array so a
missing field and an ID containing a separator remain distinct. Old identities
with delimiters no longer match, so an upgraded collector can check an affected
turn again.

The one-hour cap applies to the ordinary wait. After a missed update, time
behind other sessions in the queue can leave a label wrong for longer than one
hour.
