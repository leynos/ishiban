# Femtologging v0.2.0-beta1 adoption postmortem

This postmortem records how Ishiban adopted the published Femtologging
0.2.0-beta1 release for its collector operator diagnostics, what the adoption
cost and gained, what it deliberately did not migrate, and what upstream
changes would help the next adopter. It forms part of the downstream adoption
pattern used for Cuprum and referenced by [issue #119][issue-119]; the Cuprum
precedent is [its own postmortem](cuprum-v0-2-0-beta3-adoption.md). The
decision itself is recorded in
[ADR 014](../adrs/adr-0014-femtologging-diagnostics-boundary.md).

It is evidence-led and deliberately candid: a working integration does not by
itself show that the API, its documentation or its platform support are
satisfactory.

## Scope and baseline

The repository was surveyed at `main` on `e78435d`, the Cuprum adoption head.
Every production diagnostic went through a standard-library module logger:
`logging.getLogger(__name__)` or `logging.getLogger("ishiban.collector")` in
the collector, retry, publication, defaults, background-probe and GitHub
modules, with the bounded, redacted warning allowlist in
[ADR 0011](../adrs/adr-0011-bounded-observability-for-lookups-and-recency.md)
as the contract.

This adoption covers the loggers reached **only** from `ishiban collect`:
`ishiban.collector`, `ishiban.background_tasks`, `ishiban.background_schedule`,
`ishiban.background_state` and `ishiban.live_background_probe`. It deliberately
leaves `ishiban.github_pr` and `ishiban.github_transport` on the standard
library, because both are reached by `ishiban serve` as well, and it leaves the
serve-only loggers (`cached_lody_reads`, `session_show`, `session_recency_api`,
`pull_request_details`, `inspector_api`) untouched. Migrating a logger that a
process reaches without configuring Femtologging would silently drop that
process's records; see [the serve decision](#the-serve-decision).

## Prerequisites verified

- PyPI publishes `femtologging==0.2.0b1`, and it is the only version. The
  cp314 manylinux x86_64 wheel is
  `femtologging-0.2.0b1-cp314-cp314-manylinux_2_17_x86_64.manylinux2014_x86_64.whl`,
  SHA-256 `ecffec727358aa37bce18579707a5636420e3b35d76d3cbf9cdf9872ad8677dc`.
  A clean CPython 3.14.7 venv installed it from that wheel and imported the
  native `_femtologging_rs.cpython-314-x86_64-linux-gnu.so`; no source build
  was needed.
- The upstream tag `v0.2.0-beta1` resolves to commit
  `5b3c5abe2e2f5fae9ca5217c0cac3a982861a3ed`, whose direct parent is
  `72870631c8e8862e09624a723ca123bf7b2bdf60`. The PyPI `.publish.attestation`
  for the wheel names `72870631...`, the parent, not the tag. The diff between
  the two commits is release packaging, documentation and tests only — no
  runtime source — so the wheel's extension matches the tag apart from
  non-runtime files. The wheel digest and this provenance are recorded
  separately: the digest identifies the artefact, the tag identifies the
  documentation the guides were vendored from.
- The vendored guides were generated from a checkout at that exact tag:
  [users' guide](../femtologging-users-guide.md) and
  [0.2.0 migration guide](../femtologging-v0-2-0-migration-guide.md).

### Platform boundary: no 3.15 and no free-threaded wheel

Published wheels cover CPython 3.12, 3.13 and 3.14 only. A 3.15 or
free-threaded interpreter resolves to "no usable wheels" and then needs `rustc`,
`cargo` and `maturin` for a source build. Because the project declares
`requires-python = ">=3.14"` with no upper bound, and because this host's `uv`
defaults to CPython 3.15.2 free-threaded, an unpinned development environment
would either fail or silently fall back to a long source build. The fix is a
committed `.python-version` pinning `3.14`, which `uv sync` honours, so the
local venv matches the CI lanes (all pinned to 3.14) and installs the wheel.
The unsupported combinations are recorded in the
[developers' guide](../developers-guide.md#unsupported-interpreters) rather
than left to an accidental compiler fallback.

## Documentation assessment

The two upstream guides were vendored at the release tag. Both were sufficient
to complete the adoption without reading upstream source for any public
behaviour. Specific observations:

- **Discoverability.** The users' guide's section list and the migration guide's
  obligation tables made the relevant APIs findable. `get_logger`, `set_level`,
  `StreamHandlerBuilder`, `StdlibHandlerAdapter`, `flush_handlers`,
  `get_dropped` and the back-pressure section were all reachable from the table
  of contents.
- **Most useful sections.** "How a record travels", "Handle back-pressure and
  dropped records", "Shut down cleanly" and "Reuse standard library handlers"
  were directly reusable. The "every example is run by the test suite"
  convention made them trustworthy.
- **Ambiguities encountered.**
  - "Levels are per logger" is stated, but a first reader may still expect
    `root`'s level to filter a propagated child record. It does not: a child at
    DEBUG with a root at ERROR still reaches the root handler. Level control
    belongs on the emitting logger, which is why the boundary sets levels per
    logger.
  - `with_default_level()` applies only to loggers named in the configuration.
    A logger that is neither named nor given a level stays at INFO, so the
    "default level" is not a process-wide floor. This is easy to misread.
  - Python handlers must implement `handle`; if a handler also defines
    `handle_record`, only `handle_record` is called. The guide shows both but
    does not state the precedence as plainly as the behaviour warrants.
- **Where upstream source was consulted.** None was required for public
  behaviour. Reading the `FemtoLogger` type stub clarified the positional-only
  `info`/`warning` signatures and the `flush_handlers` deadline, which the
  guide states in prose.

## API flexibility

Femtologging expressed every repository requirement without a workaround, with
two deliberate adaptations:

- **Directly migratable.** Logger acquisition, per-logger levels, a bounded
  stderr handler, flush-and-close shutdown, and a recording handler for tests
  all map onto documented capabilities: `get_logger`, `set_level`,
  `StreamHandlerBuilder.stderr().with_capacity()`, `flush_handlers`/`close`, and
  `StdlibHandlerAdapter` over a `logging.Handler`.
- **Requiring adaptation.** Two things changed shape. First, there is no
  `%`-style lazy formatting, so every parameterized message became a final
  f-string. This is a mechanical change but it removes the "build the string
  only if the level admits it" economy; the cost is negligible because the
  messages are fixed labels, and expensive context stays behind `isEnabledFor`.
  Second, the tests asserted on `caplog` records from the standard library,
  which cannot see a separate registry; the shared test bridge installs a
  `StdlibHandlerAdapter` over `caplog.handler` and wraps `caplog.at_level` so a
  narrowed level also governs the Femtologging loggers.
- **No blocked sites.** No collector diagnostic failed to migrate.

The abstraction composed with the existing hexagonal boundaries. The collector
modules kept their module logger names, and only the mechanism beneath them —
which library produces the record — changed.

## API ergonomics

- **Naming and types.** `get_logger`, `set_level`, `flush_handlers`,
  `get_dropped` and `StdlibHandlerAdapter` read clearly and type-check under
  `ty` and Pylint. `FemtoLogger.warning`/`info` are positional-only, which is
  stricter than the standard library and caught the stale `%s` call sites at
  type-check time.
- **Defaults.** Level INFO, per-logger non-inheritance and a bounded 1,024
  handler queue are sensible, but the non-inheritance is the single most
  surprising behaviour for a migrating caller.
- **Boilerplate.** The boundary removes repetition at call sites: they call
  `diagnostics.get_logger(name)` and nothing else, and the handler and level
  policy live in one place.
- **Testability.** `StdlibHandlerAdapter` is the key enabler: it lets the
  existing `caplog`-based assertions, including the redaction checks, keep
  working unchanged, and it delivers genuine `LogRecord` objects rather than a
  private record shape.

## Engineering outcomes

Production diagnostic code changed between `e78435d` and this change, excluding
generated documentation and lockfiles, measured with
`git diff --numstat e78435d HEAD -- ishiban/`:

| File                                    | Added   | Deleted | Net      |
| --------------------------------------- | ------- | ------- | -------- |
| `ishiban/diagnostics.py` (new boundary) | 174     | 0       | +174     |
| `ishiban/collector_defaults.py`         | 12      | 12      | 0        |
| `ishiban/collector_retry.py`            | 9       | 13      | −4       |
| `ishiban/collector_publication.py`      | 2       | 2       | 0        |
| `ishiban/collector.py`                  | 2       | 2       | 0        |
| `ishiban/background_state.py`           | 5       | 5       | 0        |
| `ishiban/background_schedule.py`        | 3       | 4       | −1       |
| `ishiban/background_tasks.py`           | 2       | 2       | 0        |
| `ishiban/native_sweep_batch.py`         | 4       | 5       | −1       |
| `ishiban/background_diagnostics.py`     | 6       | 5       | +1       |
| `ishiban/cli.py`                        | 7       | 0       | +7       |
| **Total**                               | **226** | **50**  | **+176** |

The production code grew by about 176 net lines, almost all of it the new
boundary module. The call-site changes are small and mechanical: a module
logger re-bound to `diagnostics.get_logger(...)`, a level policy applied once
at the CLI boundary, and parameterized messages rewritten as f-strings. The
reduction is conceptual: one explicit boundary owns the logger names, the level
policy and the handler lifecycle, and the collector modules no longer
distinguish the process that configures them.

Tests grew more than production (442 added, 2 deleted) because the bridge, the
boundary tests and the real stalled-sink child are new. One dependency was added
(`femtologging==0.2.0b1`, pinned exactly) and none removed.

## Performance

Methodology: two reference paths emit the same four allowlisted collector
warning messages, interleaved in alternating order across five rounds of 20,000
emits each, so environmental drift affects both equally. The stdlib path
formats and writes to a real temporary file on the calling thread, which is the
cost Femtologging moves off it; the Femtologging path enqueues and returns
while a counting handler runs on the shared dispatch worker. Both run on
CPython 3.14.7 on Rocky Linux 10. Raw median and p99 per-call latencies in
microseconds across four representative runs:

| Run | stdlib median | stdlib p99 | femto median | femto p99 |
| --- | ------------- | ---------- | ------------ | --------- |
| 1   | 10.9          | 43.0       | 3.8          | 13.3      |
| 2   | 9.1           | 22.3       | 3.4          | 6.2       |
| 3   | 8.0           | 17.7       | 3.0          | 5.1       |
| 4   | 10.4          | 28.5       | 3.7          | 6.2       |

Findings:

- **Demonstrated.** The per-call median is materially lower on the Femtologging
  path (roughly 3–4 µs against roughly 8–11 µs) because the caller only
  enqueues; formatting and I/O move to a worker. The tail is noisier on both
  paths under host load and occasionally crosses between them, so the median,
  not the tail, is the signal.
- **Demonstrated, with a cost.** For a level-disabled call — the common case
  when nobody is watching — the stdlib path pays a cheap in-Python level check
  at 0.18–0.42 µs, while Femtologging costs 0.91–1.54 µs because the check
  still crosses the extension boundary. The collector emits at WARNING and
  spends most of its time outside logging, so this is acceptable, but it is a
  real regression on the suppressed path and it is larger in relative terms
  than the emitting-path win.
- **Demonstrated.** A realistic reconnect cycle — five bounded warnings,
  repeated 2,000 times, with no stalls — takes 0.061–0.093 s on the stdlib path
  and 0.019–0.025 s through the boundary on an otherwise idle host, and about
  0.79 s against 0.19 s on the same host under heavy concurrent load. The
  absolute figures track host load by an order of magnitude; the roughly
  four-to-one ratio held in both conditions, so the ratio is the stable signal
  and the absolutes are only meaningful next to their load. At this volume the
  difference is tens of milliseconds across a whole reconnect storm, which is
  not by itself a throughput argument; it is mostly the same
  enqueue-versus-write split.
- **Demonstrated.** Per 20,000-emit burst, caller CPU time was 0.12–0.16 s for
  stdlib against 0.043–0.057 s for Femtologging. Resident-set growth was noise
  on both paths (0–44 kB), so no memory claim is made either way.
- **Demonstrated.** A burst of 200,000 warnings against a handler whose `handle`
  never returns does not block the caller: across runs it completed in about
  0.6–1.0 s on an idle host and up to ~7 s under heavy concurrent load, the
  bounded queue dropped and counted the overflow, and `flush_handlers()`
  returned after its fixed ~2.00 s deadline every time regardless of load. The
  dropped count was 198,976 of 200,000 in every run — the first records are
  accepted before the queue saturates, the rest are dropped and counted rather
  than queued without bound. That the caller always finished, and the flush
  deadline never moved, are the load-independent facts.
- **Demonstrated.** The event loop is not stalled by a saturated sink: the
  median 1 ms tick overshoot stayed around 20–30 µs, close to ordinary
  scheduler jitter, in both the idle and the loaded runs. The worst single tick
  ranged from about 3 ms to 24 ms on an idle host and reached ~110 ms under
  heavy concurrent load, which reflects the shared build host (other agents
  compiling Rust) rather than the logging path; the median, which barely moved,
  is the honest figure.
- **Unmeasured workloads.** Behaviour on CPython 3.12 and 3.13, the
  free-threaded build, Windows and macOS; sustained multi-hour collector
  memory; and the native Rust pump were not measured here. The collector's
  end-to-end sweep throughput was not measured either: the per-call and CPU
  figures above bracket the logging share of it but do not replace a full
  observation-replay run. The benchmark tool
  (`.venv/bin/python -m tools.benchmark_diagnostics`) reproduces the per-call,
  disabled, reconnect, stalled-sink, event-loop and CPU/RSS measurements.

No claim is made that the tail improved; the claim is that the emitting-path
caller cost is lower, that a slow sink cannot block the caller or the event
loop, and that the suppressed path costs more — which is stated rather than
buried because it is the one regression the change introduces.

## The serve decision

`ishiban serve` and `ishiban collect` are separate processes with separate
lifecycles. The collector runs a long-lived observer; the server runs a Falcon
API worker. The loggers `github_pr` and `github_transport` are reached by both,
so migrating them for the collector alone would leave the server emitting them
to a standard-library logger that has no handler because no boundary configured
one — a silent loss of serve-side diagnostics.

Adopting Femtologging for the server's own loggers is therefore deferred to a
separate change that configures the boundary in `serve`, configures the shared
GitHub loggers consistently in both processes, and repeats the lifecycle and
correctness evidence for the server. This adoption proves the collector path;
it does not infer a server benefit from it. The shared modules stay on the
standard library until that change, which is recorded in
`ishiban/diagnostics.py`.

## Upstream recommendations

1. **State propagation level semantics as plainly as per-logger levels.**
   - Problem: "Levels are per logger" is documented, but the consequence that a
     `root` set to ERROR does not filter a child's DEBUG record at the root
     handler is not stated where a migrating caller will look. A reader can
     reasonably expect the root level to gate propagated records.
   - Evidence: a child at DEBUG with `root` at ERROR still delivered its DEBUG
     record to the root handler in this environment.
   - Affected API: propagation, `set_level`.
   - Proposed direction: add one sentence beside "Understand propagation"
     stating that only the emitting logger's level filters, and that a
     process-wide floor requires setting levels on the emitters or naming them
     in `with_default_level`. Severity: medium; the misreading leads to either
     too much or too little output.

2. **Document `handle` versus `handle_record` precedence explicitly.**
   - Problem: a Python handler that defines both `handle` and `handle_record`
     has only `handle_record` called. The guide shows both forms but does not
     foreground the precedence, which a test author relying on `handle` alone
     can miss.
   - Affected API: Python handler protocol.
   - Proposed direction: state the precedence in the handler section and in the
     differences list. Severity: low; it is discovered immediately when a
     handler receives nothing.

These are documentation improvements. Ishiban found no reproducible runtime
defect that would justify raising an upstream bug against `v0.2.0-beta1`. The
missing 3.15 and free-threaded wheels are a platform-coverage gap, not a defect
in the published release; it is recorded here and in the developers' guide so
the next adopter pins the interpreter rather than discovering the source build
by accident.

## Retained standard-library paths

- `uvicorn`, `alembic` and `sqlalchemy` loggers are untouched; the boundary
  never replaces the standard-library root logger or monkey-patches `logging`.
- The serve-only loggers and the shared `github_pr`/`github_transport` pair stay
  on the standard library until serve adoption, for the reason in
  [the serve decision](#the-serve-decision).
- The stand-alone Alembic command keeps its own console logging setup.

## Conclusion

Adopting Femtologging for the collector's operator diagnostics moved formatting
and I/O off the calling thread, lowered the per-call median cost and caller CPU
on the emitting path, and proved — against a sink that never drains — that
neither the caller nor the event loop is stalled and that shutdown is bounded.
The suppressed path costs more than the stdlib level check, which is the one
regression and is recorded as such. The guides were sufficient to complete the
adoption, the diagnostic allowlist and redaction contract are unchanged, and
the two upstream recommendations above would reduce friction for the next
adopter.

The adoption is deliberately scoped to the collector. The share-logger hazard
and the separate serve lifecycle are recorded rather than papered over, and the
server path remains on the standard library until a change configures and
proves it.

[issue-119]: https://github.com/leynos/ishiban/issues/119
