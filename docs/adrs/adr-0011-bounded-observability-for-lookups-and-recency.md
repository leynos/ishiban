# Architectural decision record (ADR) 0011: Bounded observability for lookups and recency

Renumbered from 0010 on 2026-12-09 (duplicate number).

## Status

Accepted on 2026-12-01 as the proof-of-concept (POC) local-diagnostic boundary
for lookup and recency reads. This record reconciles the Observability warning
retained from [PR #9][pr-9] and its [saved review comment][saved-comment].
[Assessment 19][assessment-19] accepted that a telemetry platform is not
required solely for these rows. Follow-up work is tracked in
[issue #15][issue-15].

Numbers 0009 and 0010 were already allocated to the
[enrichment command and query boundary][adr-0009] and the
[domain and serialization boundary][adr-0010], so this record takes the next
free number, 0011.

This record does not claim that the original automated finding is a confirmed
defect, and it does not claim that any skipped check passed.

Amended by [ADR 012](adr-0012-primary-pr-target-evidence.md) (2026-12-10). The
[2026-12-12 background-probe amendment](#2026-12-12-background-probe-diagnostics)
registers fixed source and scan outcomes.

Amended by [ADR 014](adr-0014-femtologging-diagnostics-boundary.md)
(2026-12-14), which selects Femtologging as the library beneath this contract
for the collector-exclusive loggers. The allowlist, redaction rules and levels
below are unchanged.

See the [stale-active sweep amendment](#2026-12-12-stale-active-sweep-summary),
the [owner read amendment](#2026-12-20-owner-read-outcomes), and the
[roadmap summary amendment](#2026-12-27-roadmap-summary-diagnostics). See also
the [event log amendment](#2026-12-28-event-log-schema-changes).

## Date

2026-12-01.

## Context and problem statement

The saved Observability row on [PR #9][saved-comment] requested cache outcome,
latency, error and capacity metrics plus tracing across recency tasks, storage
and subprocesses. The POC instead records bounded, redacted warnings at its
lookup and recency boundaries. An earlier concrete session-show rejection
logging defect was fixed separately and accepted.

[Assessment 19][assessment-19] accepted that a telemetry platform is not
required solely for these rows, and CodeRabbit withdrew the unplanned
telemetry-stack requirement during the PR #9 review. The request nevertheless
raises legitimate questions about what operators can and cannot learn from
local diagnostics, how future instrumentation should be bounded, and who owns a
trace that crosses async tasks, subprocesses and database reads.

[Issue #15][issue-15] asks for five outcomes:

- define the operational questions and the required telemetry scope for the POC
  or a later rollout;
- reconcile the accepted diagnostic boundary or implement justified
  bounded-cardinality instrumentation;
- define trace ownership across async tasks, database and subprocess
  boundaries;
- exclude tokens, raw stderr or transcripts, session IDs and other sensitive or
  unbounded labels; and
- test redaction and boundedness, and update the indexed architecture and
  developer documentation.

The POC is a local, single-workspace application on loopback with one API
worker and no authentication. The collector is the sole journal writer and the
API is a read-only observer. Those constraints make a telemetry platform a poor
fit for the current deployment while leaving the documentation and
trace-ownership questions unanswered. This record answers them without adding
runtime dependencies.

## Decision drivers

- Local diagnostics must answer the POC's operational questions without a
  metrics or tracing backend.
- Diagnostics must not expose credentials, transcripts, identities or
  unbounded payloads.
- Existing process, output, time, cache and concurrency bounds must not be
  weakened.
- Cancellation and partial results are normal control flow, not failure
  categories.
- A future rollout needs explicit, bounded ownership for metrics and traces
  before instrumentation is added.
- Adding an observability dependency must be justified by a named operational
  question that the POC cannot answer otherwise.

## Requirements

### Functional requirements

- Define the operational questions the POC answers, deliberately does not
  answer and defers to a later rollout.
- Keep one fixed, redacted warning per failed load at its owning boundary.
- Preserve cancellation and partial-result semantics in every bounded read.
- Add local regression tests for the warning allowlist, redaction, cancellation
  and partial results.

### Technical requirements

- Allow only fixed category strings, one integer suppressed count and bounded
  outcome enumerations in diagnostics.
- Exclude tokens, raw stdout or stderr, transcripts, session IDs, workspace
  IDs, PR identities, exception text and tracebacks.
- Do not add a metrics or tracing backend to the POC.
- Keep database reads and subprocess lifetimes bounded and attributable to one
  owning scope.
- Never classify cancellation as a failure category.
- Make the developer guide the exact allowlist and keep it synchronized with
  the tests that enforce it.

## Operational questions and telemetry scope

Table 1 classifies each question the Observability row implies. "Answered
locally" means a fixed warning or an existing public frame answers it without a
backend. "Deliberately unavailable" means the POC refuses the data because it
is private or unbounded. "Deferred" means the question is legitimate but its
instrumentation belongs to a later rollout.

| ID  | Operational question                                                         | POC answer                                                                                                                                                                                                                                                                                                                                                                      | Scope                           |
| --- | ---------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------- |
| Q1  | Is a lookup failing, at which owning boundary, and in which category?        | Only an expected failure that raises a known error gets a fixed warning. Some bounded rejections return `None` silently.                                                                                                                                                                                                                                                        | Partly answered locally.        |
| Q2  | Is a failed read being retried unnecessarily?                                | Completed expected lookup loads are negative-cached with a 30-second TTL, subject to LRU eviction; cache hits are silent. Capacity rejections are not cached. A recency projection `OperationalError` returns an unavailable frame without caching, so a repeat request may read the projection and warn again. Unexpected exceptions are not cached and may retry immediately. | Answered for expected failures. |
| Q3  | Is admission at capacity?                                                    | Yes, coarsely. A rate-limited capacity warning reports how many rejections were suppressed.                                                                                                                                                                                                                                                                                     | Answered locally.               |
| Q4  | Does one failed batch member discard successful siblings?                    | No. Each member has an independent frame; only warned failures emit a warning. Silent outcomes such as a missing or known member, a cache hit or an unavailable observation emit no warning.                                                                                                                                                                                    | Answered by contract.           |
| Q5  | How long do lookups, subprocesses or queue waits take?                       | Activity and session-show reads have a 20-second child deadline within a 45-second total lifetime that includes semaphore wait. A PR-title lookup has a 20-second adapter timeout plus any reader-lock wait. Agent details perform a session-show read followed by a separate 30-second configuration read. No durations are recorded.                                          | Deferred.                       |
| Q6  | What are the cache hit, miss, negative-hit and eviction ratios?              | No counters exist.                                                                                                                                                                                                                                                                                                                                                              | Deferred.                       |
| Q7  | How many subprocesses, cache entries or waiters are active?                  | Only the fixed code bounds are visible. No runtime gauge exists.                                                                                                                                                                                                                                                                                                                | Deferred.                       |
| Q8  | Which session, workspace, PR, token or payload failed?                       | Deliberately excluded.                                                                                                                                                                                                                                                                                                                                                          | Prohibited.                     |
| Q9  | Was a failure caused by authentication expiry?                               | Not distinguished. An ambiguous CLI failure becomes `cli` or `protocol`.                                                                                                                                                                                                                                                                                                        | Deferred open question.         |
| Q10 | Was a member cancelled, timed out or failed?                                 | Failures have categories and a timeout is `deadline`. Cancellation is never logged, so it is not observable.                                                                                                                                                                                                                                                                    | Deliberately unavailable.       |
| Q11 | Can one trace follow a request across tasks, subprocesses and processes?     | No tracing exists; this record binds future ownership.                                                                                                                                                                                                                                                                                                                          | Deferred.                       |
| Q12 | Is a partial result still visible when a sibling fails?                      | Yes. Typed frames and successful sibling preservation are tested.                                                                                                                                                                                                                                                                                                               | Answered by contract.           |
| Q13 | Is the collector healthy, and are the health and readiness routes available? | Yes. `/health`, `/ready` and the snapshot's collector health are retained-data evidence rather than enrichment diagnostics.                                                                                                                                                                                                                                                     | Answered by retained data.      |

_Table 1: Operational questions and the POC's telemetry scope._

## Bounded dimensions and measured values

The only diagnostic dimensions the POC permits are:

| Dimension     | Values                                                                                                                 | Source                                   |
| ------------- | ---------------------------------------------------------------------------------------------------------------------- | ---------------------------------------- |
| `category`    | Fixed strings owned by one module: `capacity`, `deadline`, `protocol`, `cli`, `negative`, `storage` and `partial`.     | Warning messages in the developer guide. |
| `suppressed`  | A positive integer count of capacity rejections since the previous capacity warning. Only the integer varies.          | `ishiban.cached_lody_reads`.             |
| `outcome`     | `available` or `unavailable` in public recency frames. These are not log fields.                                       | `ishiban.session_recency_api`.           |
| member result | A resolved session object, `null` or a `response_too_large` marker in batch activity frames. These are not log fields. | Batch activity API.                      |

_Table 2: Permitted diagnostic dimensions and measured values._

`category` and `outcome` are bounded labels. `suppressed` and member results
are measured values. A label must come from its fixed enumeration; never use an
identity, journal cursor, source stream ID, source sequence number, payload or
other unbounded value as a label. Future latency measurements are measured
values, not labels: record a numeric duration with a fixed unit and aggregation
rather than a label carrying an arbitrary value.

The POC does not record durations, cache-hit ratios, child counts, queue
depths, payload sizes, byte counts or throughput. Those values are deferred
until a rollout defines a cardinality budget, an exporter and a retention
policy.

Capacity warnings are limited to one per reader in each 30-second monotonic
interval. The next warning reports how many rejections were suppressed. The
suppressed count is process-local and resets on restart; there is no timer and
no close-time flush.

## Prohibited private data

Diagnostics must never contain:

- credentials, tokens, cookies, authorization headers or environment values;
- raw CLI stdout or stderr, transport chatter, transcripts, prompts, assistant
  text or turn content;
- session IDs, workspace IDs, agent configuration IDs or machine IDs;
- PR URLs, PR numbers, titles, repository names or branch names;
- exception messages, exception tracebacks (`exc_info`), stack information,
  absolute paths, hostnames or process identifiers; or
- SQL text, SQL parameters or database file paths.

The fixed category and the suppressed integer are the complete diagnostic
payload. Public response frames may carry identities and results because they
are part of the application contract; they are not diagnostic records.

## Trace ownership

No tracing instrumentation exists in the POC. The following ownership rules are
binding on any future instrumentation so that adding traces cannot silently
change cancellation, cache ownership or process bounds.

| Scope                     | Owner                                     | Relationship to parent                                                                      | Bounded attributes                                                                                | Ends when                                                      |
| ------------------------- | ----------------------------------------- | ------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------- | -------------------------------------------------------------- |
| HTTP request              | Falcon request task                       | Root request span.                                                                          | Route class and method class, never a raw path or query string.                                   | The handler returns or the response stream closes.             |
| Batch member              | Per-member task from `start_results`      | Child of the request span.                                                                  | Outcome enumeration.                                                                              | Its frame is yielded or its waiter is cancelled.               |
| Projection read           | The owning `Store` call                   | Child of the member or request span.                                                        | Operation enumeration such as `session_projection` or `events`, never SQL text.                   | The database call returns.                                     |
| Shared service-owned load | The reader service, not a waiter          | Detached span; it must not be parented by the first waiter.                                 | Reader kind and final category.                                                                   | The load settles, independent of any waiter.                   |
| Waiter                    | The request or member span                | Records a span link to the shared load or cache entry and join, cache-hit or cancel events. | No identity labels.                                                                               | The waiter completes or is cancelled.                          |
| Subprocess                | The owning load or collector task         | Child of the shared lookup load, or of the collector's observation task.                    | Command class (`observe`, `show`, `catalogue`, `pr-titles`), deadline class and outcome category. | The child is spawned, its pipes are drained, and it is reaped. |
| Cancellation              | The cancelled waiter or service owner     | Ends the current span as cancelled.                                                         | No error category.                                                                                | Cancellation is observed and cleanup completes.                |
| Partial result            | Each member span                          | Independent of its siblings.                                                                | Outcome enumeration and at most one category.                                                     | That member settles.                                           |
| Journal process boundary  | The collector process and the API process | Separate trace roots; no trace context crosses SQLite.                                      | None.                                                                                             | Each process exits.                                            |

_Table 3: Binding trace ownership for future instrumentation._

The rules that follow from Table 3 are:

- `singleflight_task` currently creates its shared task with
  `asyncio.create_task`, which inherits the creating caller's `contextvars`.
  Future instrumentation must detach the shared load into a service-owned
  context or span. The first waiter must not become its parent, and cancelling
  that waiter must not end the load's span.
- Waiters link to the shared load and record join or cancellation events. A
  cache hit records a link or event to the cache entry and starts no child.
  Waiters, including cache hits, do not parent the load. Exactly one log or
  trace outcome is emitted at the load's owning boundary, not once per waiter.
- A projection read's transaction ends before a Lody child starts. Do not hold
  a SQLite transaction open across a subprocess; the transaction-before-Lody
  boundary is part of the ownership contract.
- A subprocess span never carries an argument vector, raw output, stderr,
  environment, trace context or session identity. Instrumentation must not
  inject a trace header or `traceparent` into the child environment or
  arguments. The span covers spawn, both pipe drains and child reaping, not
  only the successful exit. Command class and category are sufficient
  attributes.
- Cancellation ends the current span with a cancelled status. It is never an
  error status, an error category or a warning. The shared load is cancelled
  only by service close or process shutdown.
- An unexpected exception in a batch stream ends the stream scope, the request
  span, with an error status. Frames already emitted for successful siblings
  remain delivered. The exception is not converted into a warning, swallowed or
  reported as a normal partial result.
- Partial results keep member spans independent. One member's failure must not
  set the request's status or discard a successful sibling.
- SQLite is a process boundary. The collector and API are separate trace roots,
  and trace identifiers must not be stored in the journal. Journal cursors,
  source stream IDs and source sequence numbers are not trace identifiers and
  must not be used as span IDs or labels. A later design may correlate traces
  through explicit, bounded fields, but `JournalWriter.health` remains a
  human-readable health record rather than a trace carrier.
- Exporting logs or traces beyond loopback is a security decision. It requires
  authentication, authorization, transport security and a retention policy
  before any exporter is enabled.

### Journal health and ProtocolError

`JournalWriter.health` persists `lastError` into the append-only journal and
the public projection, capped at 500 characters. It is therefore a durable,
user-visible diagnostic surface, not a private log.

Collector `ProtocolError` messages are fixed by construction and may flow into
health, for example "Observer stdout unavailable." or "Observer exited;
historical gaps cannot be replayed upstream." Any new `ProtocolError` whose
message could embed source data, an identity or a payload must be mapped to a
fixed message before the health write. Exception text from other error types
must never become `lastError`.

## Decision outcome / proposed direction

Option A is adopted: reconcile the Observability warning with the accepted POC
boundary and document the exact contract. Do not add a metrics or tracing
backend, and do not change runtime behaviour.

The decision is:

1. The developer guide carries the exact warning allowlist, with one owner,
   condition and message for every permitted warning.
2. Fixed categories, one suppressed integer and bounded public outcomes are the
   only diagnostic dimensions.
3. Every load emits at most one warning at its owning boundary. Cache hits,
   successful loads, closed readers and silent protocol rejections emit nothing.
4. Cancellation is normal control flow and is never a warning category.
5. Unexpected exceptions propagate to the caller and are not cached or logged
   as an allowlisted category.
6. Local tests enforce the allowlist, redaction, cancellation and partial-result
   semantics. Adding a warning requires updating the helper and the developer
   guide in the same change.
7. Table 3 binds future trace ownership. Instrumentation that cannot satisfy
   those rules needs a new decision record or an amendment to this one.

## Options considered

### Option A: Reconcile and document the accepted boundary (chosen)

Keep the current local diagnostics, make their allowlist exact and testable,
and record the operational questions and trace-ownership rules. This answers
the documentation and boundedness parts of issue #15 without adding
dependencies or changing the POC's runtime contract.

### Option B: Add bounded in-process metrics now

Add counters and duration histograms for cache outcomes, rejection categories,
child starts and queue waits, exposed through structured logs or a local
endpoint. This would answer Q5, Q6 and Q7, but it adds new state, new
cardinality and new export decisions to a single-worker POC whose bounds are
already fixed in code. It also needs a consumer, a retention policy and tests
that the added dimensions remain bounded. The POC has no operator workflow that
would use the data, so this is deferred until a rollout names the questions and
the sink.

### Option C: Adopt an external metrics and tracing platform now

Add an OpenTelemetry exporter and a backend. This answers Q5 to Q7 and Q11, but
it adds dependencies, credentials, network egress and a security review to a
loopback POC. It would also be the first component permitted to export data
outside the host, which contradicts the POC's local-only scope. The telemetry
stack requirement was withdrawn during PR #9 for this reason.

| Dimension                     | Option A           | Option B                        | Option C                   |
| ----------------------------- | ------------------ | ------------------------------- | -------------------------- |
| Answers latency and ratios    | No                 | Yes, if consumed                | Yes                        |
| New runtime state             | None               | Counters and histograms         | Exporters, SDK and backend |
| New dependencies              | None               | A metrics library or local sink | Telemetry SDK and backend  |
| Sensitive-data export surface | None               | Local only, until exported      | Host-external by default   |
| Fits the single-worker POC    | Yes                | Marginal                        | No                         |
| Review and operational cost   | Documentation only | Medium                          | High                       |

_Table 4: Comparison of observability options._

## Goals and non-goals

Goals:

- Record the operational questions the POC answers, refuses and defers.
- Make the warning allowlist exact, redacted and testable.
- Bind future trace ownership across tasks, subprocesses and processes.
- Preserve cancellation and partial-result semantics.

Non-goals:

- Add a metrics, logging or tracing backend.
- Add latency, hit-rate, capacity-gauge or concurrency measurements.
- Add authentication-failure classification.
- Export diagnostics beyond the local host.
- Change public frames, the journal, the sidecar or cache bounds.
- Add identities or payloads to diagnostics for easier debugging.

## Migration plan

No runtime migration is required. This decision becomes visible through the
developer guide, the design document, the documentation index, an ExecPlan
entry and local regression tests. Production code is unchanged unless a test
exposes a leak in an existing warning site.

## Known risks and limitations

- Operators cannot answer latency, hit-rate, eviction or concurrency questions
  from the POC's logs alone.
- Capacity warnings are rate-limited aggregates. They intentionally do not
  identify the rejected keys.
- Cancellation is silent by design, so an operator cannot count cancelled
  waiters or distinguish a cancellation from a cache hit from logs alone.
- Bounded rejections in lazy activity are silent, so an operator cannot tell
  which of the documented rejection causes applied.
- Authentication expiry is indistinguishable from other CLI failures, so an
  operator may see `cli` where a credential refresh is required.
- Logs are written to the API process's standard error. Retention, rotation and
  access control are operator concerns outside this record.
- `singleflight_task` inherits the creator's context. Until future
  instrumentation detaches it, a trace implementation could accidentally parent
  a shared load to one waiter.
- `JournalWriter.health` is durable and public within the journal. A careless
  `ProtocolError` message would persist source data.
- Tests assert exact message text. Changing a warning message is a contract
  change and must update the helper and the developer guide together.
- There is no cross-process trace correlation, sampling or export.

## Outstanding decisions

- When a rollout should add latency, capacity and hit-rate metrics, and what
  cardinality budget and sink it should use.
- Whether and how to distinguish authentication expiry from other CLI
  failures.
- Which tracing backend or exporter to use, with what sampling, retention and
  access controls.
- Whether diagnostics may ever leave the loopback host, and under which
  security review.
- Whether `JournalWriter.health` should carry structured codes instead of human
  messages.
- Whether the developer guide allowlist should be generated from code rather
  than maintained by hand.
- Whether a local operational endpoint is justified before a backend exists.

## Consequences

The public contract and runtime behaviour do not change. The Observability
finding is reconciled with the accepted POC boundary rather than treated as a
demonstrated missing-telemetry defect.

The developer guide becomes the normative allowlist. The new
`tests/diagnostic_assertions.py` helper encodes the same allowlist, and the
lookup, recency, session-show and pull-request tests use it. New local cases
cover a redaction matrix, cancellation with a surviving sibling, reader close
during a load, unexpected-exception propagation and recency and activity
partial results.

Adding a warning requires three coordinated changes: the warning site, the
developer guide and the test helper. A warning that cannot be expressed as a
fixed category with no private data does not belong in the POC.

## Architectural rationale

The decision keeps effects at existing boundaries and keeps diagnostics
separate from public data. It preserves the two load-bearing invariants of the
spike: Lody and GitHub are read-only, and the collector is the sole journal
writer. It also keeps the POC local and dependency-free while giving a future
rollout a concrete ownership model for traces. The accepted trade-off is
explicit: the POC can say that a bounded read failed and in which category, but
it cannot say how long it took, how often it succeeds or which identity was
involved.

## Amendments

### 2026-12-10: primary PR target diagnostics and accepted metrics exception

[ADR 012](adr-0012-primary-pr-target-evidence.md) extends the bounded
`category` dimension with `fallback` and registers these messages:

- `GitHub PR lookup unavailable category=deadline|protocol|cli`
  (`ishiban.github_pr`);
- `GitHub PR lookup incomplete category=partial` (`ishiban.github_pr`); and
- `PR target default branch unavailable category=fallback`
  (`ishiban.collector`).

The same amendment registers `category=storage` for the shared default-branch
cache: `Shared default branches unavailable category=storage` and
`Shared default branches not saved category=storage` (`ishiban.collector`), plus
`PR target defaults unavailable category=storage` (`ishiban.inspector_api`).

The developer-guide Table 1 and `tests/diagnostic_assertions.py` carry the same
entries and remain the enforcing pair for each new warning.

### 2026-12-12: local cache outcomes and GraphQL timing

This amendment supersedes the original Q5 and Q6 answers only for the
default-branch cache and GitHub GraphQL batches. Other lookup durations, cache
ratios and queue waits remain deferred. The default-branch cache keeps four
fixed-label, process-local saturating hit, miss, expired and evicted counts.
The collector emits one cumulative summary at INFO after each reconciliation.
An operator can opt into that level for the collector logger. No repository or
PR identity enters the record.

The GitHub GraphQL transport emits one capped timing record per read. `ok` is
DEBUG, `cancelled` is INFO, and `partial|deadline|protocol|cli|error` is
WARNING. It carries only `command_class=graphql`, `deadline_class=45s`, a fixed
outcome and elapsed milliseconds from 0 through 60,000. It carries no identity,
command arguments, stdout, stderr or exception text. These are local log
records rather than a tracing or metrics backend; no exporter or new runtime
dependency is introduced. The developer guide and focused tests enforce the
fixed labels, levels and redaction.

The transport calls a zero-exit response `partial` when requested data, an
indexed repository alias or its PR record is absent, even without GraphQL
errors. It inspects only the bounded response shape and does not log the
missing alias, repository or PR identity. The lookup retains its separate
partial-result warning and any usable sibling records.

### 2026-12-12: background-probe diagnostics

This amendment supersedes Q1 for collector background probes only. The bounded
automation and schedule reads warn with a fixed source and one of `deadline`,
`protocol`, `cli` or `unavailable`. A native status read has a single contract,
`read_native_status_outcome`, which returns that fixed category instead of
logging, so the native sweep batch owns the one warning per category. Schedule
checkpoint changes add `catalogue_changed`, `scan_changed` and `capacity`. The
tracker warns once when an available automation or schedule source becomes
unavailable and resets that warning state after a successful read. Native
sweeps summarize each fixed `deadline`, `protocol`, `cli` or `unavailable`
failure category once per sweep with a numeric count bounded by the 64-probe
cap. They do not warn per session. Confirmed native membership changes log only
a numeric active count at INFO.

No warning contains workspace or session identity, raw CLI data, exception text
or traceback. Cancellation remains control flow and produces no failure
warning. These records stay local to the collector and do not add a metrics
backend or exporter. The developer guide and regression tests specify the
source labels, severity and finite bounds.

### 2026-12-12: stale-active sweep summary

Each sweep emits one identifier-free `operation=stale_active_reconcile`
summary, including an empty or aborted pass. This extends the original
diagnostic payload only with bounded counts and elapsed milliseconds. The
fields are `candidates`, `committed`, `unavailable`, `ineligible`, `not_synced`,
`catalogue_changed`, `rejected`, `missing`, `not_stale`,
`refused_preserved_evidence`, `aborted` and `elapsed_ms`. `rejected` totals
every declined guarded write and is broken down by its three fixed reasons.
`aborted=True` marks a pass that raised before it could finish. The owning
task's `observed_task` callback records exactly one
`operation=collector_aux_task outcome=aborted task=stale_active
error_class=<ClassName>`
ERROR and the scheduler does not log the same defect again. A failed targeted
read must never include a candidate identity, workspace, generation or raw
observation in the diagnostic.

### 2026-12-20: owner read outcomes

The API and collector maintain separate, process-local counters for activity
saves, HTTP failures, owner reads and peer sweep admission. The fixed label set
and saturating counts bound memory independently of the number of owners,
sessions or attempts. These outcomes remain visible when debug logging is
disabled. Briefly enable debug logging to distinguish individual stale reads
without retaining identifiers in metrics. Neither a metrics backend nor a new
HTTP route is needed.

An initial agent projection failure emits one storage warning and returns HTTP
503. A batch activity storage failure produces a null member in an already
successful stream. Count that member separately from a failed single-session
request. See the
[read diagnostics and limits](../developers-guide.md#read-diagnostics-and-limits)
for the snapshot interface and exact counter names.

### 2026-12-11: GitHub App installation transport diagnostics

Replacing `gh api graphql` subprocesses with the `ishiban-observatory` GitHub
App installation HTTPS transport extends the bounded `category` dimension with
`auth`, `not_installed`, `rate_limited`, and `http`, and registers these fixed
redacted messages:

- `GitHub PR lookup unavailable category=auth|not_installed|rate_limited|http`
  (`ishiban.github_pr`); and
- `PR titles unavailable category=auth|not_installed|rate_limited|http`
  (`ishiban.pull_request_details`).

Keys, RS256 App JWTs, `ghs_*` installation access tokens, installation IDs, and
repository URLs remain strictly excluded from diagnostics. The developer guide
Table 1 and `tests/diagnostic_assertions.py` carry the same allowlist.

### 2026-12-11: Issue-to-Prompt Studio remote-cache diagnostics

The disposable Studio remote cache (`remote-cache.sqlite3`) and read-only
`/api/v1/studio/*` routes reuse the same fixed redacted category vocabulary and
register these allowlisted messages:

- `Remote cache reset category=storage` (`ishiban.storage.remote_cache`);
- `Studio GitHub sync unavailable category=deadline|protocol|auth|not_installed|rate_limited|http|partial|storage|unexpected`
  (`ishiban.studio_service`); and
- `Studio Lody catalogue unavailable category=deadline|protocol|cli|storage|unexpected`
  (`ishiban.studio_service`).

Each failed sync logs one of these once, however many requests share it, and
even if all of them have left. `unexpected` marks a defect rather than a
provider failure. Waiting requests still receive that error, and the record
never includes its text.

The cache also reports rows that it deletes before they expire. These warnings
carry a fixed reason and at most a row count, never a repository, an App ID or
a host:

- `Remote cache purged reason=identity` (`ishiban.storage.remote_cache`), when
  the GitHub App or its host changes;
- `Remote cache purged reason=eviction rows=<n>`
  (`ishiban.storage.remote_cache`), when the cache exceeds its issue limit; and
- `Remote cache purged reason=access_revoked rows=<n>`
  (`ishiban.studio_github`), when the App loses access to a private repository.

The `partial` category means that at least one installation's selected
repositories could not be listed. Accessible repositories remain readable.

Studio adds no metrics or traces. The board's constraints apply to it too: one
local process without a receiver, and identities that must stay out of
telemetry. [Issue #113](https://github.com/leynos/ishiban/issues/113) tracks
that work, and [PR #180](https://github.com/leynos/ishiban/pull/180) proposes a
design.

Issue bodies, CodeRabbit comment text, tokens, keys, and local paths remain
strictly excluded from diagnostics. The developer guide Table 1 and
`tests/diagnostic_assertions.py` carry the same allowlist.

### 2026-12-12: GitHub App batch timing parity

The GitHub App transport retains the earlier GraphQL timing contract at the
shared `GitHubAppTransport.read_pr_batch` boundary. Its single 45-second total
deadline includes installation resolution, token exchange, GraphQL requests,
one authorized retry, and queue waits. Each batch emits one fixed-label record
with capped elapsed milliseconds: `ok` at DEBUG, `cancelled` at INFO, and
`partial`, `deadline`, `protocol`, `auth`, `not_installed`, `rate_limited`,
`http`, or `error` at WARNING. Missing `data`, aliases, PR fields, or GraphQL
errors are partial even if the HTTPS response succeeds. Accessible siblings
remain available. The diagnostic carries no URL, owner, installation ID, token,
payload, exception detail, or traceback. The local diagnostic registry and
synthetic App transport tests enforce the record shape.

### 2026-12-23: GitHub App token retries and rate limits

Batch timing shows that a lookup was slow or refused, but not why. Two more
fixed-field records on `ishiban.github_app_transport` answer that:

- `event=token_retry attempt=2 outcome=…` records how the one attempt after a
  rejected installation token ended. `ok` is DEBUG, `cancelled` is INFO and
  every failure is WARNING.
- `event=rate_limited retry_after_seconds=… remaining=…` is a WARNING for each
  refusal. Both values come from GitHub's headers as whole numbers capped at
  999,999, or `unknown` when GitHub omits them or sends another format.

Neither record carries a URL, owner, installation ID, token or response text.

Metrics and spans for this transport stay deferred, as they are for the other
lookups in this record. The proof of concept has one local process and no
exporter to receive them. [Issue #113][issue-113] covers counters and timings
for GitHub reads. Spans have no issue yet; raise one when a rollout chooses a
tracing backend.

### 2026-12-23: Roadmap read, export and prompt diagnostics

The roadmap page reports an unavailable source, a rejected export and a refused
save to the browser only as a status or a fallback. These fixed messages let an
operator tell the causes apart:

- `Studio roadmap read unavailable category=deadline|protocol|auth|not_installed|rate_limited|http|storage|os`
  (`ishiban.studio_roadmap`);
- `Roadmap export rejected category=<c> outcome=<o> exit_code=<code|None>`
  (`ishiban.roadmap_exporter`), where `<c>` is `deadline`, `os`, `oversized`,
  `stream`, `signal`, `exit` or `format`, and `<o>` is `final` or `transient`;
- `Roadmap exporter unavailable category=unreadable`
  (`ishiban.roadmap_exporter`);
- `Roadmap export not saved reason=access`
  (`ishiban.storage.remote_cache_roadmaps`), when the App cannot read the
  repository by the time the result is stored, usually because access ended
  while the read ran; and
- `Roadmap prompt request rejected category=conflict|storage`
  (`ishiban.roadmap_prompt_api`).

An invalid template or setting is recorded at INFO with `category=invalid`,
because the preview runs while the operator types. Successful reads and exports
are recorded at DEBUG. A missing `mapsplice` logs nothing, because the Markdown
outline is the intended result.

The cache's existing identity warning becomes
`Remote cache purged reason=identity rows=<n>`
(`ishiban.storage.remote_cache`). The count covers issue and roadmap text and
can be 0.

Repository names, roadmap text, templates, settings, paths and tokens stay out
of these records. Counters and spans remain deferred, as for the other reads in
this record. [PR #180](https://github.com/leynos/ishiban/pull/180) proposes the
metrics, including cache results. The developer guide Table 1 and
`tests/diagnostic_assertions.py` carry the same allowlist.

### 2026-12-23: Visible history diagnostics

The session viewer adds three warnings under `ishiban.session_reads`:

- `operation=session_history category=storage` and
  `operation=session_history category=deadline`, for a selection that cannot be
  checked or a read that waits too long; and
- `operation=turn_evidence category=storage`, for retained turns that cannot be
  read.

Each carries pseudonymous workspace and session tags. Fixed counters record
cache decisions, stale selections and limited turn lookups. Message text, turn
IDs and session IDs stay out of every record.

### 2026-12-24: Roadmap revision diagnostics

Studio can read a roadmap from the default branch, from `main` or from the
latest release. Each record of such a read now names that revision:

- `Studio roadmap read unavailable category=<c> revision=<r>`
  (`ishiban.studio_roadmap`) replaces the message of 2026-12-23 that has no
  `revision`. The categories do not change, and `<r>` is `head`, `main` or
  `release`. A storage failure outside the revision's own read, such as in the
  access check, stays `category=storage` without `revision`.
- `Studio roadmap read outcome=<o> revision=<r>` (`ishiban.studio_roadmap`) is
  recorded at `DEBUG` when GitHub answers, because absence is a normal result.
  `<o>` is `refreshed` after a new export, `revalidated` when the commit and
  the exporter have not changed, or `absent`.

`revision` is one of three fixed values, so it adds no caller-supplied text.
Repository names, release tags and commits stay out of these records.
[PR #180](https://github.com/leynos/ishiban/pull/180) proposes the metrics for
these reads. The developer guide Table 1 carries the same allowlist as
`tests/diagnostic_assertions.py` and `tests/diagnostic_patterns.py`.

### 2026-12-24: Roadmap collection diagnostics

The collector now publishes linked roadmaps. Its worker logs under
`ishiban.collector_roadmaps`, which `collect` governs at INFO:

- `Roadmap <check|discovery> unavailable category=<c>; retrying next pass.`,
  where `<c>` is `deadline`, `protocol`, `auth`, `not_installed`,
  `rate_limited`, `http`, `storage` or `os`;
- `Roadmap export unavailable; retrying next pass.`, after a check whose result
  was not stored for good. The record before it names the cause. A transient
  export has a category from `ishiban.roadmap_exporter`, and a lost permission
  has `reason=access` from `ishiban.storage.remote_cache_roadmaps`. With
  neither record, a later check by the API had already stored its result;
- `Roadmap repository discovery <degraded|unavailable>.`, when a pass cannot
  confirm every linked repository; and
- `Roadmap repositories retired count=<n>` at INFO, when a confirmed loss or a
  rebuilt cache makes the worker forget its checkpoints.

A page read that the shared cache answers records `outcome=cached` in the
message `Studio roadmap read outcome=<o> revision=<r>`.

A failed plan lookup records `Studio plan lookup unavailable category=<c>`
(`ishiban.studio_execplan`), with the same categories. A completed lookup
records `Studio plan lookup outcome=found|absent` at DEBUG.

Repository names, branches, paths, commits and task numbers stay out of these
records. Counters and spans remain deferred.
[PR #180](https://github.com/leynos/ishiban/pull/180) proposes them.

### 2026-12-24: Event log indexing diagnostics

The collector indexes the event log under `ishiban.collector_log`, which
`collect` governs at INFO:

- a warning when a batch fails and will be retried; and
- an INFO record after a recovery and after the first backfill.

Each record is one line. They are wrapped here:

```text
operation=event_log.index outcome=unavailable error_class=<ClassName>
  after=<id|None> journal_id=<id|None> attempt=<n> failures=<n> retry_seconds=<s>
operation=event_log.index outcome=<recovered|caught_up>
  indexed_through=<id> batches=<n> failures=<n>
```

`error_class` is the validated class name from `source_failure_category`. The
identifiers are journal row numbers. Exception text, paths, titles and session
identities stay out of these records. Counters and spans remain deferred.
[PR #180](https://github.com/leynos/ishiban/pull/180) proposes them.

### 2026-12-24: Studio document listing diagnostics

A roadmap check also lists the repository's documents. The roadmap is still
served when the listing fails, and a later check retries it. The outcome has
its own messages (`ishiban.studio_roadmap`):

- `Studio document listing unavailable category=<c>`, where `<c>` is
  `deadline`, `protocol`, `auth`, `not_installed`, `rate_limited`, `http`,
  `storage` or `os`; and
- `Studio document listing outcome=found|absent` at `DEBUG`, when GitHub
  answers.

Each GitHub answer also stores the remaining quota, so a listing can fail in
storage. A damaged cache is not reported here: it fails the whole read, which
rebuilds the cache. Document names and paths stay out of these records.

The proof of concept has no metrics backend. This change adds no listing
counters, duration histograms or tracing. The five-second deadline is visible
as the fixed `deadline` category.
[PR #180](https://github.com/leynos/ishiban/pull/180) proposes counters.
[Issue #15][issue-15] tracks timing and trace ownership.

### 2026-12-24: Owner of the malformed export warning

[ADR 0021](adr-0021-studio-dependency-boundaries.md) moves response formatting
out of the cache reader. `ishiban.studio_payloads` now logs
`Roadmap summary unavailable category=malformed_export`. Before the split,
`ishiban.studio_github_readers` logged the same warning. The message and its
meaning are unchanged.

### 2026-12-25: One library beneath every record

Every Ishiban logger now uses Femtologging, in `serve` as well as `collect`.
The last amendment to [ADR 0014](adr-0014-femtologging-diagnostics-boundary.md)
extends the collector-only selection that the status section records. The
allowlist gains one warning, which `ishiban.command_diagnostics` writes
directly to standard error.

```text
Diagnostic records abandoned at shutdown reason=deadline elapsed_ms=<n> root_dispatch_dropped=<n>
```

The count covers refusals at the root logger before dispatch. Logger names,
messages, levels and redaction are otherwise unchanged.

### 2026-12-25: Event log reads

`ishiban.event_log_api` reports a change in whether the index can be read, and
not each refused request:

- `operation=event_log.read outcome=unavailable error_class=<ClassName>` is a
  warning; and
- `operation=event_log.read outcome=recovered` is an INFO record.

The page reads once for each request that a person makes, and any other client
may poll, so a record for each refusal could repeat. `serve` prints both
records. Counters remain deferred, as above.

### 2026-12-25: Uneven roadmap tables

`Roadmap export rejected category=<c> outcome=<o> exit_code=<code|None>`
(`ishiban.roadmap_exporter`) gains the category `table_width`. It means that a
table row in the export has a different number of cells from its header. The
outcome is always `final`, because the same binary writes the same table again.
The browser refuses such an export and cannot report why, so the worker does.
The record names no phase, step or table.

### 2026-12-26: Quiet-session polls

The paced queue in
[ADR 0015](adr-0015-collector-enrichment-and-sse.md#2026-12-26-paced-queue-for-quiet-sessions)
adds three records from `ishiban.quiet_polls`:

- `operation=quiet_poll` is INFO, once for each poll, so each provider's queue
  writes at most six in a minute. It carries `kind`, `outcome`, `sessions`,
  `elapsed_ms` and `wait_seconds`, the quiet time before the session's next
  poll. `sessions` is the number of live sessions, not a list of them. An
  `outcome` of `declined` means that an update or a pause stopped the poll.
  `skipped` means that no read could start, for example because the provider
  was away. `failed` means that an activity read started and gave no usable
  answer. Its child may now run for 45 seconds, and wait and run for 90 in
  total.
- `operation=quiet_poll_pause category=rate_limited pause_seconds=<n>` is
  WARNING, once when a pause starts. A repeated report extends the pause
  without another record.
- `Quiet session poll storage unavailable; retrying.` is WARNING. It replaces
  the storage warnings of the native-status and stale-active sweeps. An outcome
  that could not be stored is written again before the next poll.

`Native background sweep probes unavailable category=<c> count=<n>` becomes
`Native background probe unavailable category=<c>`, because a probe now reads
one session. `operation=stale_active_reconcile` and the unknown-activity form of
`operation=collector_enrichment` keep their fields and cover one session. No
record names a session. Counters remain deferred to [issue #113][issue-113].

### 2026-12-27: Roadmap summary diagnostics

When the response formatter cannot decode a non-empty stored export,
`ishiban.studio_payloads` logs the warning
`Roadmap summary unavailable category=malformed_export`. The picker keeps the
fallback label for that repository and omits its totals, ready tasks, and
graph. The warning contains neither the repository name nor the export.

### 2026-12-28: Event log schema changes

Before replacing an incompatible index, `ishiban.collector_log` records
`operation=event_log.index outcome=rebuilding` at INFO. The two integers
`old_version` and `new_version` explain why a replay began. SQLite reports zero
for a fresh database. Opening a matching index emits no rebuild record.

## References

- [PR #9][pr-9] records the implementation and review history.
- [Saved Observability comment][saved-comment] records the original request.
- [Assessment 19][assessment-19] accepted the POC diagnostic boundary.
- [Issue #15][issue-15], now closed, recorded the original deferral.
- [Issue #113][issue-113] tracks counters and timings for GitHub reads and
  collector retries.
- [ADR 0009][adr-0009] defines the enrichment command and query boundary.
- [ADR 004](adr-0004-persist-on-demand-activity.md) defines the activity
  sidecar.
- [ADR 005](adr-0005-batched-activity-and-update-cues.md) defines batched
  activity, update cues and their bounds.
- [Observation spike design](../ishiban-lody-observation-spike-design.md)
  records the topology, persistence model and route table.
- [Developer guide](../developers-guide.md) carries the exact warning
  allowlist and the trace-ownership summary.
- [Observation proof-of-concept plan](../execplans/initial-spike.md) records the
  dated decision entry and verification evidence.

[pr-9]: https://github.com/leynos/ishiban/pull/9
[saved-comment]: https://github.com/leynos/ishiban/pull/9#issuecomment-6769534070
[assessment-19]: https://github.com/leynos/ishiban/pull/9#issuecomment-6804814809
[issue-15]: https://github.com/leynos/ishiban/issues/15
[issue-113]: https://github.com/leynos/ishiban/issues/113
[adr-0009]: adr-0009-enrichment-command-query-boundary.md
[adr-0010]: adr-0010-domain-serialization-boundary.md
