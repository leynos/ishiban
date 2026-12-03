# Architectural decision record (ADR) 0011: Static status feed export

## Status

Accepted on 2026-12-03. Ishiban exports an allowlisted, static status feed to
local files through `ishiban export`. Uploading those files is a separate,
operator-owned step outside the application.

## Date

2026-12-03.

## Context and problem statement

Ishiban serves one workspace on loopback, so task status is visible only on the
machine that runs the collector. A remote reader, such as an assistant running
on another computer, cannot check whether observed sessions are healthy. Giving
that reader its own Lody sign-in failed in practice: the remote computer lost
its CLI installation and credentials between checks.

The reader needs a small set of facts: each task's title, session link,
activity, last progress and any blocker. It must also be able to tell "the
agents are idle" apart from "the reporting machine stopped reporting". The
journal holds private titles, repository associations and observation evidence,
and
[the proof-of-concept limits](../users-guide.md#understand-the-proof-of-concepts-limits)
rule out access beyond loopback without an explicit design. This record is
that design for one narrow, read-only case.

## Decision drivers

- Lody credentials, transcripts, prompts and raw logs must stay on the
  collector's machine.
- The collector's observation path must not depend on object storage
  credentials, network reachability or upload failures.
- A recently written file must not make old evidence look current.
- The exported fields must be an explicit allowlist that later projection
  changes cannot widen by accident.
- The existing read model already separates agent activity, evidence freshness
  and collector health, as required by
  [ADR 0002](adr-0002-workflow-evidence.md); a second observer would duplicate
  it.

## Options considered

### Option A: Authenticate the remote reader against Lody

The reader runs its own `lody` CLI. This needs a durable sign-in on a computer
that does not keep state, and it duplicates observation. Rejected.

### Option B: Expose the Falcon API beyond loopback

The reader calls `GET /api/v1/snapshot` through a tunnel or reverse proxy. This
publishes the whole projection, including fields the reader does not need, and
requires the authentication and transport design that the proof of concept
defers. Rejected.

### Option C: Have the collector upload snapshots

The collector pushes to object storage after each change. This places storage
credentials and upload failure handling in the observation path, and couples
the sole journal writer to a network dependency. Rejected.

### Option D: Export local files, upload separately

A separate `ishiban export` command reads the retained state and writes static
files. A timer owned by the operator uploads them to a private bucket. Chosen.

| Concern                              | A   | B   | C   | D   |
| ------------------------------------ | --- | --- | --- | --- |
| Lody credentials stay on one machine | No  | Yes | Yes | Yes |
| Collector independent of the network | Yes | Yes | No  | Yes |
| Published fields are an allowlist    | No  | No  | Yes | Yes |
| Needs a new authentication design    | No  | Yes | No  | No  |
| Reader works while the API is down   | Yes | No  | Yes | Yes |

_Table 1: Trade-offs between the considered ways to give a remote reader
status._

## Decision outcome

`ishiban export` is a retained-data query in the sense of
[ADR 0009](adr-0009-enrichment-command-query-boundary.md). It opens the store
with `Store.initialize(migrate=False)`, reads the last journal write and one
activity-overlaid snapshot, and closes the store. It starts no Lody or GitHub
child, writes no journal row and takes no collector lock. Like the API, it may
initialize the disposable activity sidecar.

The pure `ishiban/status_feed/` package shapes the snapshot. Its source records
declare only the fields the feed may read, and `msgspec` ignores every other
key. Each exported session carries its identifier, bounded title, Lody link,
repository, branch, parent, activity state, session freshness, workflow stage
and reason, associated pull requests, last progress time and an optional
blocker. Machine identifiers, turn identifiers, turn lists, generations and
event cursors are not exported.

A blocker reports agent attention only. `waiting` reports Lody's waiting state.
`turn_failed` reports a failed latest turn with the first non-blank line of its
error, stripped of control characters and bounded to 200 characters. Activity
and workflow stage remain separate facts: a blocker never implies a blocked
workflow dependency.

The feed's `evidence` block answers whether the collector is still reporting.
The supporting fact is the newest journal row's receipt time. Every collector
write appends a row, and a following collector records health after each
catalogue refresh, every 300 seconds, so this timestamp advances even while
every session is idle. The status is the first matching condition:

| Status        | Condition                                                     |
| ------------- | ------------------------------------------------------------- |
| `unavailable` | No readable journal write exists.                             |
| `stale`       | The collector state is not `following` or `catalogue_ready`.  |
| `stale`       | The last journal write is older than the threshold at export. |
| `degraded`    | The collector is attached and recent, but records a warning.  |
| `current`     | The collector is attached, recent and records no warning.     |

_Table 2: Evidence status, evaluated in order._

The threshold defaults to 900 seconds, three catalogue refresh intervals. The
feed also carries `exportedAt`. A reader applies the same threshold to
`exportedAt` to detect that the exporter or uploader itself has stopped.

Files are written to `export/` in the state directory by default. Each file is
written to an owner-only temporary file beside its destination, flushed and
renamed into place, so an uploader never reads a partial document. The optional
`index.html` is rendered from the same feed, contains no script and loads no
external asset. It is replaced before `latest.json`, and removed by an export
that does not request it.

Uploading, bucket policy and reader credentials are operator concerns,
documented in [Publish the status feed](../publish-status-feed.md). Ishiban
holds no object storage credential and gains no network client.

## Known risks and limitations

- The feed publishes private session titles, repository names, branch names and
  pull-request titles. The destination must be private; the application cannot
  enforce that.
- A failed turn's first error line may contain diagnostic text supplied by
  Lody. It is bounded and single-line, but not otherwise redacted.
- `current` evidence means the collector is attached and writing. It does not
  prove that every session history or machine is live, as the
  [users' guide](../users-guide.md#read-the-board) already states for
  `following`.
- A hung observer whose catalogue refresh still succeeds reads as `current`.
- The export time comes from the exporter's wall clock, and the journal times
  from the collector's. Both run on one machine in the supported deployment.
- Link construction mirrors the browser's `src/ui/lody-link.ts`. The two
  implementations must change together.

## Revisit triggers

- A reader needs turn history, transcripts or per-session detail.
- More than one workspace or more than one reader identity is required.
- The feed must be pushed on change rather than on a timer.
- The collector gains a dedicated liveness record, which should then replace
  the journal-write heartbeat.
