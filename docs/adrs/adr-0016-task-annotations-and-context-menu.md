# Architectural decision record (ADR) 0016: Persistent task annotations and Radix context menu

## Status

Accepted on 2026-12-09. Complements [ADR 003][adr-0003], [ADR 004][adr-0004],
[ADR 007][adr-0007], [ADR 009][adr-0009], and [ADR 0015][adr-0015].

## Context

Ishiban displays read-only Lody observations and GitHub pull-request workflow
stages, but operators also need lightweight local triage annotations on tasks:

1. A persistent user-authored note associated with a task.
2. A persistent task status enumeration (starting with `Blocked`, designed to
   accommodate additional statuses without a database migration).
3. Direct manipulation through an accessible right-click context menu built
   with Radix controls, an unmistakable visual halo on `Blocked` tasks, and
   view/edit controls inside the docked session inspector.

Three existing architectural invariants constrain where these annotations may
live:

- `observatory.sqlite3` is strictly collector-owned and read-only from
  `ishiban serve` ([ADR 009][adr-0009]). Writing user notes into the
  observation journal would violate collector ownership and advance the replay
  cursor.
- `observatory.sqlite3.activity.sqlite3` is a disposable runtime cache with
  least-recently-used eviction ([ADR 004][adr-0004]). Resetting or evicting
  cached activity must never delete user-authored notes or status labels.
- The signed MessagePack `ishiban_interface_state` cookie stores only
  browser-local density and presentation ([ADR 003][adr-0003]) and must not
  hold workspace task data.

## Decision

1. **Dedicated persistent annotations sidecar.** Store user task annotations in
   a sibling SQLite database (`<journal>.annotations.sqlite3`), owned by
   `ishiban/storage/annotations.py` (`TaskAnnotationsStore`) and initialized
   alongside `Store`. Each row is keyed by `(workspace_id, task_id)` using the
   logical family's canonical `rootId` ([ADR 007][adr-0007]) and holds
   `status TEXT NULL`, `note TEXT NOT NULL`, `updated_at TEXT NOT NULL`, and
   `revision INTEGER NOT NULL`. A one-row workspace clock retains the revision
   after a clear; existing sidecars gain the revision column at initialization.
   Clearing both `status` and `note` deletes the row. Per-workspace rows are
   bounded at 10,000, and notes are bounded to 4,096 characters without NUL
   bytes.
2. **Extensible status enumeration.** Backend validation (`TASK_STATUSES`) and
   frontend contracts (`TaskStatusSchema`, `TASK_STATUS_OPTIONS`) define one
   shared enumeration containing `"blocked"` and `"prioritized"`. Adding future
   statuses requires only updating those enum declarations and styles without
   altering the SQLite table schema.
3. **Bounded local HTTP API and quiet SSE synchronization.** Expose
   `GET /api/v1/task-annotations` and `PUT /api/v1/task-annotations` (bounded
   to 16,384 bytes, strict `msgspec` decoding, HTTP 404 for unknown workspace
   task IDs). Include `taskAnnotations` on `GET /api/v1/snapshot`. Publish
   committed changes through an in-process bounded `AnnotationBroadcaster` as
   `event: annotation` Server-Sent Events (SSE) without an `event_id`, so open
   browser tabs synchronize immediately without mutating `source_events`,
   advancing `Last-Event-ID`, or pulsing task tiles. A shared API worker lock
   serializes saves with each SSE registration and authoritative annotation
   baseline. Every update and clear carries the durable monotonic revision;
   clients discard older responses and events. PUT may update either field
   without replacing the other.
4. **Radix UI interaction and visual separation.** Wrap real task controls in
   table, matrix, list, and workflow-exception views with
   `@radix-ui/react-context-menu` (`TaskContextMenu`), leaving empty
   placeholders inert and preserving left-click selection and middle-click Lody
   thread navigation. Mount one shared `@radix-ui/react-dialog`
   (`TaskNoteDialog`) at board level so Escape closes an active dialog without
   closing the docked inspector. Render editable status and note controls inside
   `SessionInspector` (`TaskAnnotationEditor`). One family mark displays the
   root annotation first, then a member fallback. The inspector exposes each
   annotated member's original status and note in a separate editor, retaining
   that editor if its saved row is cleared. An open editor or note dialog keeps
   its original task identity when a saved annotation disappears or another
   member becomes the mark fallback.
5. **Indicative status halos.** Present user-labelled `Blocked` and
   `Prioritized` tasks with a shared `2px` dashed outer ring (`::before` on
   marks, scaling to an inset `1px` ring at Overview, and a `2px` dashed border
   on list items) over a translucent CSS `box-shadow` glow so neighbouring
   tiles stay visible: oxide (`--color-oxide`) for
   `data-task-status="blocked"`, and slate-blue (`--color-info-content`) over
   translucent pending blue (`--color-blue`) for
   `data-task-status="prioritized"`. Both halos remain distinct from Lody's
   `waiting` diagonal stripe (`data-blocked="true"`), the top-right non-default
   PR target cut-out (`::after`), keyboard/selection outlines, and transient
   update pulses.

## Consequences

- User notes and `Blocked` labels survive browser reloads, server restarts, and
  activity-sidecar resets while keeping `observatory.sqlite3` collector-only.
- Upstream Lody sessions and GitHub pull requests remain strictly read-only.
- Synthetic demo mode applies context-menu and inspector annotation edits only
  within the local browser tab without writing to the server API. A status-only
  edit retains the locally saved note and leaves an unsaved draft available for
  an explicit note save.

## 2026-12-12 family collision clarification

When separate annotated tasks join one presentation family, the board keeps the
root-first annotation choice for its single task mark. The inspector also
renders separately labelled editors for every other annotated family member.
Each editor writes to the original task ID, preserving all sidecar records
without guessing a merge winner. A status-only save does not replace a note
draft that the user has not submitted.

## 2026-12-13 clock and cue clarification

`Store` supplies its existing wall clock to the annotation sidecar, keeping
`updatedAt` deterministic under an injected clock. Adjacent status marks keep
solid selection and keyboard focus outlines inside their own boxes. The Blocked
selection remains oxide, while keyboard focus uses dark ink. Dashed status
halos extend at most one CSS pixel beyond each mark. Their soft glows are inset
so adjacent status rings stay separate at the smallest non-Overview gap.
Waiting stripes and update pulses retain their independent cues.

One broadcast produces at most one overflow warning, aggregating the number of
saturated subscribers. Capacity rejection and revision-column migration produce
info records. These fixed-field signals omit task identifiers and note text. No
persistent counter is added for this single-worker local app: the existing
bounded queues and HTTP responses carry immediate state, while logs give
operators a diagnostic when degradation occurs.

## 2026-12-19 sidecar base-class and annotation boundary refinement

`ActivityCache` and `TaskAnnotationsStore` now inherit their sidecar engine
lifecycle, initialization guard and bounded SQLite lock retry behaviour from
`SidecarDatabase` in `ishiban/storage/database.py`. `ActivityCache` keeps only
its activity table reads, writes, pruning and merges; `TaskAnnotationsStore`
keeps only annotation-table persistence. `sidecar_database_url` derives sibling
paths and `ensure_sidecar_table` applies idempotent table creation.

The annotation policy (statuses, note bounds, validation and stored-field edit
plans) moved to the pure `ishiban/task_annotation_policy.py` module, which also
owns `TaskAnnotationCapacityError`. `ishiban/task_annotations_app.py` owns the
commit-and-publish use case and `TaskAnnotationCoordinator`, an application
lock shared by annotation commits and SSE baseline registration; the storage
adapter only applies plans, counts rows and writes SQLite. In the browser,
`src/ui/task-annotation-model.ts` owns pure lookups and sibling-field merging,
`src/ui/task-annotation-api.ts` owns fetch/clock transport, and
`src/ui/use-task-annotations.ts` owns React state and the demo overlay.

Observability now logs sidecar initialization retry attempts and exhaustion at
warning level with operation, sidecar suffix, attempt and SQLite error code
(never the journal path), and raises annotation capacity rejection from info to
warning. Fixed-label saturating counters `sidecar_retry.<operation>.<outcome>`,
`task_annotation_api.capacity_rejected` and
`task_annotation_api.broadcast_overflow_reset` supplement the log signals. Each
`SidecarDatabase` owns or accepts a `SidecarRetryDiagnostics` recorder, and
each annotation broadcaster or resource receives an owned
`TaskAnnotationDiagnostics` recorder rather than sharing module-level mutable
state. The earlier addendum's info-level capacity wording and no-counter
statement describe the prior candidate; the revision-column migration now also
emits a warning record on the shared standard-library logger so it remains
observable by default during both `collect` and `serve` startup under
[ADR 0014](adr-0014-femtologging-diagnostics-boundary.md).

`ishiban/annotation_sse.py` owns annotation SSE envelope serialization,
fan-out, subscriber queues and the bounded queue helpers;
`ishiban/task_annotations_api.py` retains HTTP request validation, response
mapping, HTTP envelope construction, resource wiring and the shared
`AnnotationStream` group. In the browser, `normalizeAnnotationEdit` in
`src/ui/task-annotation-model.ts` owns trimming and empty-record clearing for
demo saves as well as field merging.

The storage adapter continues to return the public JSON-shaped annotation
record from `TaskAnnotationsStore` rather than defining a second domain record.
[ADR 0010](adr-0010-domain-serialization-boundary.md)
rejects blanket wire/domain record duplication for the proof of concept; the
pure policy owns validation and edit planning, while storage returns the public
record and committed revision from one transaction. This keeps the wire and
revision contract unchanged without adding a duplicate mapping layer. The
application use case returns that record and revision without building a public
envelope; `TaskAnnotationsResource` builds HTTP envelopes and
`AnnotationBroadcaster.publish_committed` builds the SSE envelope. The
application-owned `TaskAnnotationCoordinator` lock serializes commits,
publication and SSE baseline registration, while the broadcaster owns only
subscriber queues, fan-out and diagnostics.

The task-existence check is a precondition, not an atomic cross-database
guarantee: the observation journal and annotation sidecar are separate SQLite
databases, so a concurrent task removal may still race with an annotation save.
The application use case depends on narrow `TaskAnnotationRepositoryPort` and
`TaskAnnotationPublisherPort` protocols rather than the concrete `Store`, and
the HTTP validator delegates partial-edit and empty-edit rules to
`plan_task_annotation` so rejected updates fail before storage without
advancing the revision.

## 2026-12-25 migration warning logger

The revision-column migration warning now comes from an `ishiban.diagnostics`
logger, not the shared standard-library logger that the 2026-12-19 refinement
names. Its text and level are unchanged. Both commands own the handler before
the store opens, so it stays visible in each. See the last amendment to
[ADR 0014](adr-0014-femtologging-diagnostics-boundary.md).

[adr-0003]: adr-0003-interface-state-and-lazy-activity.md
[adr-0004]: adr-0004-persist-on-demand-activity.md
[adr-0007]: adr-0007-session-tab-families.md
[adr-0009]: adr-0009-enrichment-command-query-boundary.md
[adr-0015]: adr-0015-collector-enrichment-and-sse.md
