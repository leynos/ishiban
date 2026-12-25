# Architectural decision record (ADR) 0010: Domain and serialization boundaries

## Status

Accepted on 2026-12-01 as the proof-of-concept boundary between typed records,
pure policy and adapter effects. This record reconciles the Domain Architecture
finding retained from [PR #9][pr-9] and its
[saved review comment][saved-comment]. [Assessment 19][assessment-19] accepted
that a wholesale `msgspec` rewrite was not required solely for this POC row.
Candidate-specific evidence and follow-up work are tracked in
[issue #14][issue-14]. Amended by
[ADR 012](adr-0012-primary-pr-target-evidence.md) (2026-12-10). The
[2026-12-12 background-source amendment](#2026-12-12-background-source-policy)
narrows another retained policy boundary, and the
[2026-12-14 amendment](#2026-12-14-pure-native-candidate-input-and-read-only-scan-queries)
keeps its schedule reads pure and its native input domain-shaped. The
[2026-12-20 amendment](#2026-12-20-activity-response-mapping) records where the
HTTP adapters translate missing activity.

This record does not claim that the original automated finding is a confirmed
defect, and it does not claim that any skipped check passed.

## Date

2026-12-01.

## Context and problem statement

The Domain Architecture finding asks for separate wire and domain records,
translation at the protocol boundary, domain-shaped transitions outside
storage, and translation at the storage and API boundaries. The POC currently
uses `msgspec.Struct` records with camel-case serialization declarations in
`ishiban/domain.py`, and `ishiban/protocol.py` decodes transport JSON directly
into those records. [ADR 008](adr-0008-runtime-evidence-policy.md) already
separates pure transition plans from public-projection encoding, so the open
question is narrower than a wholesale record-model rewrite: which concrete
couplings remain between domain decisions and framework or serialization
effects, and which boundary does the POC actually promise?

The observation model has one local workspace, one collector-owned journal and
one read API. It also retains projections written by earlier POC revisions,
including malformed or unknown fields that current merge rules must preserve. A
second transport, a second persisted schema or an external journal consumer
does not exist. The decision therefore balances a narrower, testable boundary
against the cost of duplicating records and changing legacy tolerance.

## Decision drivers

- Keep protocol version 1, the append-only journal and the public JSON shapes
  compatible.
- Preserve the documented treatment of legacy and malformed saved projections.
- Keep pure workflow and runtime-evidence decisions free of storage, process,
  network and clock effects.
- Keep framework and serialization effects at their existing boundaries.
- Avoid abstractions with no current second consumer.
- Keep changes auditable through meaningful unit, behavioural and property
  tests.

## Four concrete couplings

The finding is concrete in four places. Each row names the callers that make
the coupling observable and the tests that hold the contract.

| Coupling                                                                                                                    | Location                                                              | Callers                                                                                                 | Contract evidence                                                          |
| --------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------- |
| Wire records double as the validated domain records, including camel-case field naming.                                     | `ishiban/domain.py`                                                   | `ishiban/protocol.py`, `ishiban/storage/journal_writer.py`, `ishiban/storage/serialization.py`          | Protocol v1 decode tests, catalogue tests and raw-payload retention tests. |
| Transport decoding composes validation and record construction in one step.                                                 | `ishiban/protocol.py` (`decode_event`, `decode_catalogue`)            | Collector read loop and catalogue ingestion                                                             | Sequence, workspace, timestamp, enum and identity rejection tests.         |
| Storage adapters apply typed transition plans to decoded dictionaries; watermark eligibility was their remaining pure rule. | `ishiban/storage/projections.py`, `ishiban/storage/session_events.py` | Journal writes and on-demand activity resolution                                                        | Adapter fallback, turn-transition property and watermark suites.           |
| Presentation and transport adapters own encoding and framework outcomes.                                                    | `ishiban/public_projection.py`, `ishiban/activity_api.py`             | Snapshot, detail, SSE, lazy and batch activity routes, plus `batch_activity_api.py` for the 404 mapping | Revision/preview tests, golden digest test and batch partial-result tests. |

_Table 1: Concrete domain-to-adapter couplings, their callers and contract
evidence._

The third coupling contained the only remaining pure rule that storage still
owned: whether an event advances the session execution watermark. The other
adapter behaviour is presentation, legacy tolerance, encoding or transport
policy, which belongs at its boundary.

## Options considered

| Option                                                                                | Outcome                                                                                                                                                                                           |
| ------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Separate wire records from domain records and translate at every boundary             | Rejected for the POC. It duplicates every record and changes protocol, storage and API behaviour without a second consumer to justify the translation layer.                                      |
| Rename record fields to Python names and map wire names in each adapter               | Rejected. It has the same duplication cost as the previous option while replacing one tested `msgspec` rename declaration with several handwritten mappings.                                      |
| Decode every saved projection into a stricter domain record                           | Rejected. Existing merge rules deliberately preserve unknown and malformed values; strict decoding would change retained behaviour, as [ADR 008](adr-0008-runtime-evidence-policy.md) records.    |
| Apply turn transitions to a domain aggregate outside storage                          | Rejected for the POC. The projection also carries presentation and legacy fields, and the pure plans already keep transition policy out of the encoder.                                           |
| Return a typed outcome instead of raising `falcon.HTTPNotFound` in `resolve_activity` | Rejected for the POC. The singular resource and batch route already rely on that outcome, and replacing it would widen the API refactor without changing behaviour.                               |
| Replace the revision digest with a canonical, serializer-independent encoding         | Rejected for the POC. It would change the public revision contract for existing clients and needs a canonical encoding for every wire record; the golden vector detects serializer drift instead. |
| Extract the storage-owned execution-watermark rule into the runtime policy module     | Accepted. It is the one pure decision still misplaced, it has no storage dependency, and the move preserves exact semantics.                                                                      |

_Table 2: Options considered and their disposition._

## Decision outcome

Retain the shared `msgspec.Struct` records and their camel-case serialization
declarations as the reconciled POC exception. They are validated wire records
and typed domain records at once; `ishiban/protocol.py` remains their single
validation and decoding boundary. Renaming them or pairing them with separate
wire records is deferred until a second consumer exists.

Keep pure typed policy in the existing policy modules. `ishiban/workflow.py`
classifies PR evidence without storage or framework effects.
`ishiban/runtime_evidence.py` selects observation and turn plans and now also
owns `advances_execution_watermark(envelope)`, moved from
`ishiban/storage/session_events.py`. That function decides whether a validated
event advances `lastActivityEventId` under the
[ADR 004](adr-0004-persist-on-demand-activity.md) rules: named turn transitions
qualify by identity, while every other event qualifies only from an attached
persisted session with a known state. `_commit_session_event` calls it inside
the existing single transaction and keeps both cursor assignments unchanged.

Accept the following adapter responsibilities, each at its current boundary.

- `ishiban/storage/collector_boundary.py` translates SQLAlchemy operational
  failures on collector-owned calls into `StorageUnavailableError`. Collector
  retry and shared-default decisions consume that neutral exception or an
  explicit status. The general Store API retains its existing failure contract
  for API and other callers. The scoped wrapper preserves cancellation and
  unrelated exceptions.
- `apply_turn_event` copies the decoded projection, applies the typed plan,
  and preserves legacy items and unknown fields; it retains the documented
  malformed-item treatment and input immutability.
- `_turn_fields` encodes the shared optional turn shape, including camel-case
  keys, omitted unavailable fields and the bounded failed-turn error.
- `public_session` computes the full-set multiset revision and the
  deterministic bounded preview over wire-named fields, as
  [ADR 006](adr-0006-public-turn-previews-and-cursors.md) defines. The revision
  and preview tie-break keep the existing `msgspec` JSON encoding; replacing it
  with a canonical serializer-independent digest is rejected above.
- `resolve_activity` reports an absent session as `falcon.HTTPNotFound`, which
  the singular resource and batch route already translate into their public
  outcomes.
- Transport limits remain at the protocol and batch boundaries: the
  one-megabyte observer line, the supported timestamp range and the
  [ADR 005](adr-0005-batched-activity-and-update-cues.md) frame bound.

## Compatibility guarantees

- Protocol version 1 envelopes and their validation rules are unchanged.
- The raw journal remains append-only, retains validated source payloads and
  deduplicates by workspace, stream and sequence before dispatch.
- Workflow evidence classification follows
  [ADR 002](adr-0002-workflow-evidence.md) unchanged.
- Execution-watermark semantics follow
  [ADR 004](adr-0004-persist-on-demand-activity.md) unchanged; only the rule's
  location moved.
- Public projection encoding, including the revision and preview contract,
  follows [ADR 006](adr-0006-public-turn-previews-and-cursors.md) unchanged.
- Activity-sidecar overlay, freshness and update-cue behaviour are unchanged.

## Known risks and limitations

- Domain records still carry wire naming, so a future wire rename can touch
  domain code and persistence in one change.
- Adapter fallback relies on runtime type checks over decoded dictionaries, so
  malformed saved shapes are not statically excluded.
- A framework exception appears inside the activity resolver rather than only
  in resources, which would complicate a non-Falcon delivery mechanism.
- Transport bounds are protocol and batch policy, not domain invariants.

## Revisit triggers

- A second delivery mechanism, storage schema or API process needs the same
  domain transitions, making record duplication pay for itself.
- Protocol version 2 or an external journal consumer formalizes the wire
  contract separately from the POC records.
- Retained pre-POC projections no longer require legacy or malformed-value
  tolerance.
- A persistence or serializer change, including a canonical
  serializer-independent digest replacement, alters the public revision and
  preview tie-break and needs its own decision.
- Multi-user or remote deployment expands the trust and authentication
  boundaries beyond the single-workspace POC.
- A dedicated record-model rewrite receives its own approved scope and
  validation budget.

## Amendments

### 2026-12-10: primary-PR policy module

[ADR 012](adr-0012-primary-pr-target-evidence.md) moves primary-PR selection,
target classification and terminal retention into `ishiban/primary_pr.py`.
`ishiban/workflow.py` keeps stage classification, and both modules remain pure
typed policy with no storage or framework effects.

### 2026-12-12: background-source policy

The accepted shared `msgspec.Struct` exception remains. Background-source
membership and native candidate selection now live in `background_state.py` and
`background_policy.py` without process or storage effects. The storage adapter
translates saved projection rows before tracker hydration. The Lody adapter
decodes automation waits, schedule pages and native status under their existing
byte, time and cancellation bounds. `CatalogueEntry` rejects a background
summary whose flag disagrees with its sources. The public projection is the
only server-side idle elevation. Browser carry of lazy activity recomputes the
effective state when source metadata changes.

### 2026-12-13: dashboard export composition boundary

The read-only `GET /.json` resource reads the Store's injected wall clock and
supplies its UTC value to the pure dashboard builder. The builder reads no
clock and writes no journal or sidecar. Task-status vocabulary lives in
`ishiban/domain.py`; the export maps the shared
`runtime_evidence.effective_activity_state` result onto its fixed activity
summary vocabulary. The family ordering and Lody link rules remain in the
presentation adapter, `ishiban/dashboard_families.py`, over the existing public
projection dictionaries. A second typed wire record would duplicate the
accepted proof-of-concept format without a second consumer. The Python family
ordering mirrors `src/session-families.ts`, so its documented drift risk is
checked by paired missing-versus-empty, timestamp and activity selection
regressions in both runtimes.

### 2026-12-14: pure native-candidate input and read-only scan queries

The native sweep boundary now matches the policy split above more closely.
`ishiban/background_policy.py` accepts domain-shaped `LiveStatusCandidate`
values (`session_id`, `is_archived`, `persisted_idle`, finite
`last_activity_ms`) and holds no wire decoding or subprocess code.
`ishiban/live_background_probe.py` owns the `RawSession` to candidate
translation, so the Lody wire shape stops at the adapter. The persisted-idle,
no-active-turn and machine-running rule remains pure in
`classify_native_background`, tested without subprocess or storage fixtures.

Schedule reads no longer mutate caller-retained state. `ScheduleScan` is an
immutable record whose transitions (`resume`, `discarded`, `checkpointed`,
`completed`) return proposed replacements. `advance_schedule_scan` is a query
that carries its proposal in `ScheduleAdvance.scan`, and
`ishiban/background_state.py` commits that proposal at the tracker update,
which is a command. `ishiban/background_schedule_policy.py` still holds no
`ishiban.lody`, `msgspec` or subprocess import. The schedule adapter returns a
policy-owned failure kind, and the adapter or collector owns logging.

Catalogue publication is fenced against partial failure. When
`LiveBackgroundSweeper.publish_catalogue` fails partway, it invalidates the
cached revision and entries so decisions captured before the failure cannot
persist against a cache that no longer matches committed rows.

### 2026-12-17: stale-active catalogue input translation

The stale-active path follows the same boundary.
`ishiban/live_background_probe.py` owns the `RawSession` to `IdleCatalogueRow`
translation through `idle_catalogue_rows`, so
`ishiban/stale_active_candidates.py` and `ishiban/stale_active_reconciler.py`
hold no Lody wire type. The storage adapter `snapshot_candidate_projections` in
`ishiban/storage/projection_evidence.py` validates the public snapshot shape
and returns typed `CandidateProjection` values, so orchestration no longer
reads storage dictionary keys directly.

### 2026-12-20: activity response mapping

The
[activity request amendment](adr-0009-enrichment-command-query-boundary.md#2026-12-20-activity-request-orchestration)
supersedes the `resolve_activity` exception mapping above.
`ActivityResolver.resolve_and_remember_activity` propagates
`MissingSessionError` when the local projection is absent. The single-session
HTTP adapter maps this to HTTP 404. The batch adapter emits a null frame for
that member and continues with its siblings. `ActivityResolver.prepare_batch`
owns eligibility and returns an `ActivityBatch` to the HTTP adapter. The
application exchanges `SessionProjection` records. The query adapter in
`ishiban/storage/session_queries.py` and the sidecar adapter in
`ishiban/activity_sidecar.py` handle storage dictionaries. Both activity
resolution and persistence use the domain predicate `needs_activity`.

`ishiban/provider_read.py` translates provider errors into `ReadResult`
outcomes. The resolver uses `ReadStatus` from
`ishiban/session_read_results.py`. The sidecar adapter translates storage
failures. Falcon exceptions stay in the HTTP adapters.

### 2026-12-20: owner read projections

The storage adapter decodes identity, state, removal, execution basis and
revisions once in `ishiban/storage/session_queries.py`. The owner coordinator,
read fence and provider sweep consume these named `SessionProjection` fields
through `SessionQueries`. They must not import storage modules or inspect
storage keys. For example, the fence uses `message_revision` to decide when
metadata needs a different cache revision.

The domain record has no storage row. `session_projection(row)` produces plain
domain facts, including the catalogue fields needed to decide what survives a
live observation. The activity adapter uses `captured_projection(row)` to pair
these facts with the original display row in a separate `CapturedProjection`.
Each request retains its own view. Sharing a map keyed by session ID could mix
concurrent observations. Reading the row again could pair the observed state
with a newer revision.

The resolver uses an injected `facts` callback to read domain values from a
view. Plain projections and fake ports exercise the same policy without storage
in `tests/test_activity_resolution.py`. The domain function `retain_activity`
preserves the machine, title, archive and removal flags and last evidence
generation while accepting observed activity. The `ActivityUpdate` passed to
the adapter carries the retained facts, observation, source generation and
timestamp. The sidecar adapter maps these values to storage keys and sets the
private `_sourceGeneration` and `activitySource` markers. HTTP adapters apply
`public_session` before encoding a response. Never send the private row to the
browser or a provider.

Native sweep orchestration consumes the ownership and lookup ports. Their
adapters translate storage faults. The direct import guard in
`tests/test_policy_imports.py` keeps storage and SQLAlchemy dependencies out of
`ishiban/native_sweep_batch.py`.

### 2026-12-25: turn-shape encoder

`encode_turn_fields` in `ishiban/turn_fields.py` replaces the private
`_turn_fields` encoder in the storage projections, so that the history route
renders the same shape. Projections are encoded as before. The history route
also keeps an empty stored error.

The encoder writes wire keys, so the architecture policy groups it with
`ishiban/public_projection.py` and not with the policy modules. Domain, policy
and port modules cannot import it.

### 2026-12-25: roadmap picker translation

`ishiban/roadmap_summary.py` judges a roadmap from frozen dataclasses and
returns counts, ready task numbers and a flag. It imports no codec.
`ishiban/roadmap_picker.py` decodes a stored export into those values and
writes the browser's keys and progress label. The architecture policy gives it
a group of its own, which the roadmap decisions cannot import.

`ishiban/roadmap_plans.py` holds the rules that match branches and files to a
task. `ishiban/studio_execplan.py` keeps the GitHub queries and response
records.

## References

- [PR #9][pr-9] records the original Domain Architecture finding and the POC
  review history.
- [Saved review comment][saved-comment] lists the requested separation and
  translations.
- [Assessment 19][assessment-19] accepted the POC exception for a wholesale
  `msgspec` rewrite.
- [Issue #14][issue-14] records this deferred work and its acceptance
  criteria.
- [Runtime evidence transition policy](adr-0008-runtime-evidence-policy.md)
  defines the pure plans and adapter split.
- [Public turn previews and fixed-size cursors](adr-0006-public-turn-previews-and-cursors.md)
  defines the revision, preview and cursor contracts.
- [Persistent on-demand activity decision](adr-0004-persist-on-demand-activity.md)
  defines watermark and sidecar rules.
- [Batched activity and update cues](adr-0005-batched-activity-and-update-cues.md)
  defines the batch transport bound.
- [Workflow evidence decision](adr-0002-workflow-evidence.md) defines PR-stage
  classification.

[pr-9]: https://github.com/leynos/ishiban/pull/9
[saved-comment]: https://github.com/leynos/ishiban/pull/9#issuecomment-6769534070
[assessment-19]: https://github.com/leynos/ishiban/pull/9#issuecomment-6804814809
[issue-14]: https://github.com/leynos/ishiban/issues/14
