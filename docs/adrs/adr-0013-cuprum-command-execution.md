# Architectural decision record (ADR) 013: Cuprum command execution

## Status

Accepted on 13 December 2026. This record amends the process-boundary sections
of [ADR 009](adr-0009-enrichment-command-query-boundary.md) and
[ADR 005](adr-0005-batched-activity-and-update-cues.md) without changing their
workflow or batching rules. It is the downstream half of the Cuprum adoption
recorded in [issue #117][issue-117]; the evidence and caveats live in the
[adoption postmortem](../postmortems/cuprum-v0-2-0-beta3-adoption.md).

## Date

2026-12-13.

## Context and problem statement

Before this decision, every production external command in Ishiban ran through
one in-house asyncio adapter: `_OwnedChild` in
`ishiban/lody_process_cleanup.py`, with `discard_pipe`, `_terminate`,
`_finish_child` and `reap_child`, plus bounded JSON framing in
`ishiban/lody.py`. That adapter was correct but local: it re-implemented
process spawning, stderr draining, TERM/KILL escalation, live byte streams and
cancellation-safe teardown that a maintained library can own. The repository's
own [scripting standards](../scripting-standards.md) already prescribed
[Cuprum](https://github.com/leynos/cuprum/) for scripts, yet the application
depended on it nowhere and the standards' example header pinned no version.

Cuprum 0.2.0-beta3 was published on 13 December 2026. It adds the capabilities
this application needs: project catalogues and executable bindings,
`start_bytes` owned live byte streams, bounded capture, streaming stdin, and
owned running-command handles. Adopting it removes duplicated process machinery
and aligns application and script execution under one abstraction.

## Decision drivers

- One external-command abstraction for application and scripts.
- Preserve every behavioural and resource-management invariant already
  documented: fixed argument vectors and no shell, discarded stderr, output
  caps that raise `ProtocolError`, first-complete-object early exit, observer
  EOF as a protocol error, bounded deadlines and concurrency, and a non-zero
  `gh` exit as a partial outcome.
- Keep the application-domain and dependency-injection seams: `GitHubTransport`,
  `PullRequestLookup`, the executable parameters and the collector's `child`
  seam become narrower or move, never disappear.
- Do not depend on private Cuprum API, and do not reimplement upstream
  capabilities downstream.
- Keep independent real-process evidence rather than verifying Cuprum against
  CmdMox alone.

## Decision outcome

### Adapter and ownership

A new module, `ishiban/commands.py`, owns the Cuprum integration. It declares
one project catalogue with a `lody-cli` project and a `github-cli` project, a
`Command` bundle naming the program, its executable and its fixed argument
vector, the `live_bytes` scope that allows and binds only this catalogue, and
the `run_bytes` helper for complete bounded captures. `ishiban/lody.py` keeps
the catalogue-specific reads and the JSON and line framing, including the
`JsonReadOptions` bounds and the root-array support used by the background
probes; the GitHub transport keeps its GraphQL request construction and
response decoding.

Cuprum owns process creation, teardown, live byte streams and cancellation. The
application owns argument vectors, output caps and framing. `_OwnedChild` and
its module are deleted. The generic foreign-child teardown survives only in
`tests/merged_output_process.py`, because two test harnesses deliberately start
a raw `asyncio` child for evidence Cuprum does not provide: the user-guide
command runner reads a fixed prefix before the child exits, and the Bun capture
writes a private FIFO.

### Preserved invariants

The behavioural invariants listed as decision drivers are preserved by the new
adapter and are covered by tests. The mapping from each old mechanism to its
Cuprum replacement is recorded in the postmortem's engineering-outcomes section.

### Deliberately changed behaviour

Two guarantees are deliberately relaxed, documented here and in the postmortem:

- **Teardown backstop.** The old adapter bounded teardown with a seven-second
  backstop that included its post-SIGKILL reap. Cuprum bounds only the grace
  between SIGTERM and SIGKILL; it then awaits the direct child's own reap
  without a bound (`_settle_shielded` in `cuprum._process_lifecycle` loops
  until the reap completes, even under caller cancellation). For a normally
  responsive child that reap returns promptly, because SIGKILL cannot be caught
  or ignored.

  A process in uninterruptible sleep (Linux state `D`) does not act on SIGKILL
  until its kernel wait completes, so in that pathological case the
  post-SIGKILL reap, and therefore the teardown of a cancelled `live_bytes`
  read, can wait indefinitely.

  This is a **deliberate, documented exception** to the repository invariant in
  `AGENTS.md` that "subprocess lifetime stays bounded and cancellation cleans
  up the child and its waiters". The consequence, recorded here so it is not
  concealed:

  - The old seven-second backstop did not actually bound the *child's* lifetime;
    it bounded only the caller's patience, by abandoning the wait and leaving the
    child unreaped. Cuprum's shielded reap instead completes the reap, which is
    what "cancellation cleans up the child and its waiters" asks for, at the cost
    of the caller waiting for a `D`-state child.
  - The repository cannot add a caller-facing bound without upstream support:
    the shielded reap is internal to `start_bytes`, and detaching it would
    re-leak the waiter the invariant forbids. A focused upstream request for a
    bounded, supervised background reap is recorded in the
    [adoption postmortem](../postmortems/cuprum-v0-2-0-beta3-adoption.md) so a
    future Cuprum release can close the gap.
  - Every other bound is preserved: the read deadline still bounds a normal
    read, the SIGTERM-to-SIGKILL grace is three seconds, and cancellation still
    propagates once the reap completes. Only a `D`-state child, unkillable by any
    signal, can extend the teardown wait.
  - **Collector reconnection is affected, not only one read.** The observer
    pump's teardown joins a `live_bytes` block, so a `D`-state observer child
    makes `observer_lines`' `finally` wait for the reap. While it waits,
    `Collector._observe_generation` cannot return to `run`'s backoff, so no new
    generation starts and fresh observations pause until that child leaves `D`
    (or the process restarts). The repository does not abandon the reap to
    reconnect sooner, because abandoning it would leak the waiter the invariant
    forbids; instead the pause is a known consequence of the same upstream
    limitation, addressed by upstream recommendation 3
    ([cuprum#832](https://github.com/leynos/cuprum/issues/832)). Every other
    reconnect path — a clean exit, a record failure with a healthy child, or a
    storage retry — still reaches the backoff within its bound.
- **Cleanup-failure chaining.** The old adapter attached a cleanup failure as
  the cancellation's `__cause__`. Cuprum reports teardown failures through its
  structured `teardown_error` and `stdio_error` events and keeps the caller's
  cancellation unchanged. The cancellation contract (`CancelledError`
  propagates after the child is reaped) is preserved; the `__cause__` coupling
  is not.

Neither change weakens a documented invariant of the observation journal or the
public API.

### Verification

The migration keeps the dedicated child-executable fixtures as independent,
real-process evidence and reads the operating system's own signals through
Cuprum's `observe()` events, so Cuprum and CmdMox do not merely validate each
other's assumptions. The full gate list, plus a before/after performance
comparison, is recorded in the postmortem.

## Alternatives considered

- **Retain the in-house adapter.** Rejected: it duplicates a maintained library
  and contradicts the repository's own scripting standards, at continuing
  maintenance cost. Cuprum lacks only the old seven-second caller-facing
  teardown backstop (see "Deliberately changed behaviour"); that one gap is
  raised upstream rather than reason enough to keep maintaining a private
  process manager.
- **Substitute an unreleased Cuprum checkout.** Rejected: the issue requires the
  published `cuprum==0.2.0b3` distribution.
- **Rewrite observer line reading through `SafeCmd.lines()`.** Rejected: the
  journal stores each observer record byte for byte, and a decoded line stream
  would replace undecodable bytes and drop the terminator. `start_bytes` keeps
  the raw bytes under the same one-megabyte bound.

## Consequences

- One external dependency, pinned to an exact prerelease, and a lockfile update.
- Less process-management code in the application.
- A documented reliance on Cuprum's post-SIGKILL reap guarantee, and a moved
  cleanup-failure channel; both are recorded above and benchmarked in the
  postmortem.
- Future scripts and application code share one abstraction.

## Amendments

### 2026-12-23: pull-request lookups leave `gh`

[PR #107](https://github.com/leynos/ishiban/pull/107) moves pull-request
lookups from `gh` to an HTTPS GitHub App transport. For those lookups, this
supersedes the decision driver that treats a non-zero `gh` exit as a partial
outcome: `GitHubAppTransport` reports partial results through a fixed failure
category instead. No application code starts `gh` after this change, although
the `github-cli` catalogue project remains declared. Every external command
still runs through Cuprum.

[issue-117]: https://github.com/leynos/ishiban/issues/117
