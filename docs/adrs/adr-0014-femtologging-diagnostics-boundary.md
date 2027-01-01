# Architectural decision record (ADR) 0014: Femtologging diagnostics boundary

## Status

Accepted on 14 December 2026. This record selects the logging library beneath
the diagnostic contract in
[ADR 0011](adr-0011-bounded-observability-for-lookups-and-recency.md) without
changing that contract: the warning allowlist, redaction rules and
bounded-observability policy are unchanged. It is the downstream half of the
Femtologging adoption recorded in [issue #119][issue-119]; the evidence and
caveats live in the
[adoption postmortem](../postmortems/femtologging-v0-2-0-beta1-adoption.md).

## Date

2026-12-14.

## Context and problem statement

Every Ishiban operator diagnostic went through a standard-library module
logger. Formatting and I/O therefore ran on the calling thread: the collector's
event loop, the same thread that reads Lody, decodes the observer stream and
writes SQLite. A slow sink could, in principle, stall collection. The
repository wanted to move that work off the event loop while keeping the
diagnostic contract exactly as ADR 0011 defines it.

Femtologging 0.2.0-beta1 hands each record to Rust worker threads: the caller
enqueues and returns, and the handler runs elsewhere with a bounded queue that
drops and counts rather than blocks. It is published for CPython 3.12–3.14.

## Decision drivers

- Move diagnostic formatting and I/O off the collector's calling thread.
- Keep the ADR 0011 allowlist, redaction and level contract unchanged.
- Keep third-party loggers (Uvicorn, Alembic, SQLAlchemy) on the standard
  library; do not replace the standard-library root logger or monkey-patch
  `logging`.
- Configure handlers at an owning CLI boundary, never on import, and bound
  shutdown.
- Scope the first adoption to the collector, which is a separate lifecycle from
  the server.

## Options considered

1. **Keep the standard-library loggers.** Safe and familiar, but leaves
   formatting and I/O on the event loop and gives no measured answer to the
   stall question.
2. **Adopt Femtologging for every Ishiban logger at once.** Simplest to
   describe, but the shared `github_pr`/`github_transport` loggers are reached
   by both `collect` and `serve`; migrating them while `serve` configures no
   handler would silently drop serve-side records.
3. **Adopt Femtologging for the collector-exclusive loggers, through one
   boundary module.** Moves the collector diagnostics off the event loop, keeps
   the shared and serve loggers on the standard library, and defers the server
   path to a change that configures and proves it.

Option 3 is chosen.

## Decision

`ishiban/diagnostics.py` is the single owner of Ishiban's operator-diagnostic
loggers and the only module that imports Femtologging. It:

- exposes `get_logger(name)` so call sites keep their contract logger names but
  acquire them through one boundary;
- applies the per-logger level policy in `configure_levels()`, because
  Femtologging loggers keep their own level and never inherit a parent's: the
  collector at INFO and the other collector loggers at WARNING;
- installs one bounded stderr handler on the Femtologging root at the `collect`
  CLI boundary through `install_stderr_handler()`, and flushes then closes it
  through `shut_down()` on every exit path;
- defines a narrow `LoggerSink` protocol so an injected logger stays typed
  without a Femtologging import at each call site.

The governed set is the collector-exclusive loggers only: `ishiban.collector`,
`ishiban.background_tasks`, `ishiban.background_schedule`,
`ishiban.background_state` and `ishiban.live_background_probe`.

Because Femtologging has no `%`-style lazy formatting, call sites build final
f-strings. The queue is bounded, so a saturated handler drops and counts rather
than blocking the caller or the event loop, and Femtologging's own drop
warnings bypass the application loggers and go straight to standard error.

`ishiban.github_pr`, `ishiban.github_transport` and the serve-only loggers stay
on the standard library until a change configures the boundary in `serve` and
migrates the shared loggers consistently in both processes.

## Consequences

- The collector's caller-side diagnostic cost falls and the event loop is not
  stalled by a slow sink; the benchmark and the stalled-sink child in
  `tests/test_diagnostics_process.py` record the evidence.
- Tests reach Femtologging records through a `StdlibHandlerAdapter` over
  `caplog.handler`, and `caplog.at_level` is wrapped so a narrowed level
  governs the Femtologging loggers. The existing allowlist and redaction
  assertions are unchanged.
- The development interpreter is pinned to 3.14 in `.python-version`, because
  published wheels do not cover 3.15 or free-threaded builds.
- The server still formats diagnostics on its own threads until serve adoption;
  that is a known, recorded gap, not a silent one.
- The diagnostic contract in ADR 0011 is preserved: same logger names, same
  messages, same redaction, same bounded levels. Only the mechanism beneath it
  changed.

## Amendments

### 2026-12-16: stale-active and observer diagnostics join the boundary

Stale-active reconciliation and observer diagnostics now acquire their loggers
through `diagnostics.get_logger` rather than the standard library. The governed
set above is unchanged; this amendment records four additions and one reuse on
the same boundary:

- `ishiban.stale_active_reconciler` is governed at `INFO`, because its
  identity-free sweep summary is cumulative and useful at that level.
- `ishiban.observer_backoff`, `ishiban.observer_diagnostics` and
  `ishiban.stale_active_scheduler` are governed at `WARNING`.
- `ishiban.task_ownership` reuses the already governed `ishiban.collector`
  logger for its auxiliary-task failure report, because that report is
  currently collector-exclusive.

### 2026-12-18: collector enrichment and idle-status diagnostics join the boundary

Collector enrichment and shared idle-status probes now acquire their loggers
through `diagnostics.get_logger` as well. The governed set gains two loggers:

- `ishiban.activity_enrichment` is governed at `INFO`, because its
  identity-free sweep summary is cumulative and useful at that level; its
  warning for unavailable storage remains a WARNING record.
- `ishiban.session_status` is governed at `WARNING`, because an unavailable
  idle-status probe retains the redacted `category=` warning contract.

### 2026-12-23: GitHub App batch timing

`ishiban.github_app_transport`, the logger for GitHub App batch timing, token
retries and rate limits, joins `ishiban.github_pr` and
`ishiban.github_transport` on the standard library. `collect` and `serve` share
it, and `serve` installs no Femtologging handler.

### 2026-12-25: Studio and roadmap diagnostics

The Studio and roadmap loggers stay on the standard library for the same reason.
`serve` owns the Studio routes, the prompt bank, the remote cache and the
roadmap exporter. Moving `ishiban.studio_*`, `ishiban.roadmap_*` or
`ishiban.storage.remote_cache*` to `diagnostics.get_logger` before `serve`
installs a handler would silently drop their warnings. This also applies to a
module that `collect` shares. A module that only `collect` runs uses the
boundary, whatever its name.

### 2026-12-25: `serve` owns a handler, and every Ishiban logger moves

This amendment implements [issue #182][issue-182]. It replaces the governed set
in the decision, both earlier amendments that keep loggers on the standard
library, and the recorded gap in the server path.

- `ishiban serve` now applies the level policy and installs the same bounded
  handler as `ishiban collect`, through
  `command_diagnostics.owned_stderr_handler()`. That module owns the handler's
  lifetime, the shutdown limit and the SIGTERM action. Those are process-wide
  effects, so a module that only logs may not import it.
- `ishiban collect` now owns the handler from before discovery until its GitHub
  client closes. It used to install the handler after opening the store, which
  would have lost the store's own warnings once their loggers moved.
- Every Ishiban logger comes from `diagnostics.get_logger`. The migrated
  loggers default to `WARNING`. The exception is `ishiban.event_log_api`,
  governed at `INFO` so that `serve` reports recovery once after an index read
  failure. The failure itself remains a warning. Logger names, messages and
  redaction follow ADR 0011.
- A test rejects a module that imports `logging` or names an ungoverned logger,
  so a new logger cannot lose its records.
- The handler is flushed and closed after a normal stop, a failed startup,
  SIGINT and SIGTERM. Exit statuses do not change.
- Shutdown now repeats a timed-out flush, so a reader that pauses briefly still
  receives every accepted record. It starts no flush after five seconds. With
  the last two-second flush and a one-second close, it ends within about eight.
  A reader that stays stalled loses the remaining records, because it must not
  hang the command. A SIGTERM that arrives during the last drain waits for it.
  A second SIGTERM ends the process at once.
- Since 1 January 2027 this owner also handles SIGINT
  ([issue #184][clean-exit]). The first Ctrl+C stops the command and writes the
  queued records. A second one takes the signal's default action, as for
  SIGTERM, and may lose them. While Uvicorn still serves, it handles the second
  one itself and stops sooner. `ishiban/__main__.py` applies that action during
  the imports, before any record exists. Neither prints a stack trace. Other
  exceptions still do.
- `shut_down()` returns whether every record was confirmed. If not, the command
  writes `Diagnostic records abandoned at shutdown` directly to standard error
  and waits at most half a second for room. A pipe that stays full cannot carry
  that line either. No exit status or file reports it, because the exit status
  is part of the contract and a second log would need its own owner.
- That line's `root_dispatch_dropped` field counts records the root logger
  refused before dispatch. Femtologging's Python stream handler exposes neither
  the number of records it refused when its queue filled nor the number still
  waiting when it closed. A zero count can accompany lost records. A process
  test verifies this by pausing the reader while a second handler confirms that
  the root logger dispatched every record.
- Ishiban exports no counter for overflow or abandonment. It has no metrics
  backend, and the counts end with the process. [Issue #113][issue-113] tracks
  the metrics, and the RFC in pull request #180 may add these.

Three effects are visible to an operator. A `serve` record now starts with its
logger name and level, for example `ishiban.studio_service [WARN]`; Python's
fallback handler printed only the message. A burst larger than the handler's
1,024-record queue can lose records without delaying a request. `collect` also
writes its queued records on SIGTERM, which used to end it without a flush.

One limitation remains. Femtologging writes a record and its newline
separately, so a line from Uvicorn can sometimes follow a record without a
break. Both messages are complete.

Third-party loggers stay on the standard library.

## Related records

- [ADR 0011](adr-0011-bounded-observability-for-lookups-and-recency.md), whose
  allowlist and redaction contract this record preserves.
- The
  [adoption postmortem](../postmortems/femtologging-v0-2-0-beta1-adoption.md)
  and the vendored [Femtologging users' guide](../femtologging-users-guide.md).

[issue-113]: https://github.com/leynos/ishiban/issues/113
[issue-119]: https://github.com/leynos/ishiban/issues/119
[issue-182]: https://github.com/leynos/ishiban/issues/182

[clean-exit]: https://github.com/leynos/ishiban/issues/184
