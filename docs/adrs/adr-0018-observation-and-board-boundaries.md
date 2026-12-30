# Architectural decision record (ADR) 0018: Observation and board boundaries

## Status

Accepted on 2026-12-19. Ishiban owns session identity and observation policy.
Provider integration and browser transport belong at the edges.

## Date

2026-12-19.

## Context and problem statement

Two providers can assign the same session ID or event sequence. A change to the
default provider must leave existing sessions reachable through their original
owners. Today's single Lody integration has no need to disambiguate these
identifiers. [Issue #134](https://github.com/leynos/ishiban/issues/134) tracks
the transition. This decision defines its contracts. Only the initial import
checks ship with this decision.

## Decision

### Entry points and ownership

- `ishiban/cli.py` assembles the collector for `ishiban collect`. The
  application coordinates discovery, observation, reconciliation and bounded
  enrichment. Source adapters own transport, identity validation, decoding and
  cleanup. The application supplies independent GitHub facts to workflow
  policy. Only explicit PR evidence determines stage under
  [ADR 0002](adr-0002-workflow-evidence.md). Activity, source health and
  freshness remain separate.
- `ishiban serve` delegates HTTP assembly to `ishiban/api.py:create_app`.
  Falcon resources translate requests into board queries, committed change
  feeds and bounded inspector reads. The collector alone appends observations.
  On-demand activity stays in its sidecar under
  [ADR 0004](adr-0004-persist-on-demand-activity.md).
- `src/main.tsx` selects live or demo data for React. A live feed validates
  snapshots and server-sent events (SSE) at the transport boundary. Board
  policy groups families and rejects foreign or stale results. Demo sessions
  never initiate live reads.
- The board's idle automation stripe is presentation over the selected
  family's activity member. Its private mark helpers combine effective idle
  activity with that member's explicit `backgroundTaskSources` and evidence
  age. They are shared by table and list marks only; they do not alter source
  reads, journal records, workflow stage or the MCP family projection. A
  running member retains the solid running treatment.
- Each use case owns the narrow contracts it consumes. Composition roots
  choose implementations. Adapters exchange facts through application code.
  Future placement, dispatch and control require a separate authority decision.
  The observer remains read-only and has no transcript scraping role.

### Identity and evidence

Within one Ishiban workspace, bind each opaque public session ID durably to a
provider instance, upstream workspace and exact external session ID. Resolve
parents and subsequent reads through that binding. Preserve legacy public IDs.
An offline owner retains its sessions, even after a placement change.

Only a complete catalogue for the owning source can establish absence.
Deduplicate replay by source instance within the workspace, stream and
sequence. Save progress per source. Polling providers must declare gaps in
replay support. Keep one committed journal cursor for browser recovery.
Duplicate replay leaves it unchanged. Quiet enrichment advances it without
pulsing a tile.

An available empty result is positive evidence. Unsupported means the source
lacks the capability. Unavailable means it could not answer. Missing identifies
an unknown session at that source. Reject stale revisions and retain successful
members of partial batches. Preserve last-known evidence across transient
failures.

## Consequences

A second adapter can share policy while retaining its own replay guarantees.
The cost is a durable identity registry and independent source supervision.
Merely switching a global executable would lose ownership on rollback.

Keep the [ADR 0010](adr-0010-domain-serialization-boundary.md) compromise from
[issue #14](https://github.com/leynos/ishiban/issues/14). Existing `msgspec`
records and runtime replacement operations can remain. Workflow and primary PR
policy use domain records through type annotations. Family and recency policy
import only types from the Effect-backed public contract. New provider facts
must keep wire decoding and framework types outside policy.
