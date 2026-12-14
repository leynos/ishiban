# Adopt Femtologging v0.2.0-beta1 for Ishiban diagnostics

Status: planning complete; dependency, docs and collector integration in
progress. This plan tracks [issue #119][issue-119] and the working branch
`issue-119-adopt-femtologging-v0-2-0-beta1-for-ishiban-diagnostics`. Lody
session: <https://lody.ai/leynos/sessions/6d63d79f-020e-452f-99f6-fbdc1218915b>.

## Purpose

Replace Ishiban's stdlib-module-logger diagnostics with the published
Femtologging `0.2.0b1` release, starting with `ishiban collect`, proving that
diagnostics stay useful and that logging never stalls collection, then
extending to Ishiban-owned server diagnostics only where measured benefit and
lifecycle behaviour justify it. Follow the downstream adoption shape used for
Cuprum in [issue #117][issue-117]: keep the dependency, implementation and
results as separate reviewable commits.

## Conformance basis

- Repository guidance: `AGENTS.md`, `docs/developers-guide.md` (the ADR 0011
  warning allowlist and its table), `docs/scripting-standards.md`,
  `docs/adrs/adr-0011-bounded-observability-for-lookups-and-recency.md`,
  `docs/adrs/adr-0009-enrichment-command-query-boundary.md`, and the Cuprum
  adoption precedent `docs/postmortems/cuprum-v0-2-0-beta3-adoption.md`.
- The pinned upstream guides vendored in milestone 2.
- Six-core Rocky Linux 10 host, CPython 3.14 (project baseline
  `requires-python = ">=3.14"`).

## Hard invariants that must survive

1. **Diagnostic allowlist unchanged.** The exact logger-name/message pairs in
   ADR 0011 Table 1 and `tests/diagnostic_assertions.py` stay the contract.
   Redaction (no identities, exception text, payloads, paths, raw stderr,
   tracebacks) is preserved and re-proved.
2. **Activity/health data is separate from operator diagnostics.** SQLite
   health rows, collector events and SSE frames are not replaced by log
   records, and log records are not promoted into them.
3. **No blocking of the event loop.** A slow or stalled sink must not stall
   collection. This is the central performance claim and must be measured.
4. **Bounded shutdown.** Flush and close are bounded; normal shutdown drains
   accepted diagnostics; each expected message appears exactly once.
5. **Third-party loggers stay on stdlib.** Uvicorn, Alembic and SQLAlchemy
   keep stdlib logging. Do not replace `logging`'s root logger and do not
   monkey-patch `logging`.
6. **No import-time handler installation.** Handlers are configured at the
   owning CLI boundary (`collect`), never on import.
7. **File size and style.** 400-line maximum per code file; complete
   docstrings; en-GB-oxendict prose.

## Verified facts (measured during planning)

These were established empirically and pin the design:

- PyPI publishes `femtologging==0.2.0b1` (only version). `requires_python
  >=3.12`. cp314 manylinux_2_17_x86_64 wheel present (5,074,135 bytes, sha256
  `ecffec727358aa37bce18579707a5636420e3b35d76d3cbf9cdf9872ad8677dc`). No
  source build needed on the supported deployment target.
- Tag `v0.2.0-beta1` resolves to commit
  `5b3c5abe2e2f5fae9ca5217c0cac3a982861a3ed`; its direct parent is
  `72870631c8e8862e09624a723ca123bf7b2bdf60`. The PyPI publish attestation names
  `72870631...`, and the diff between the two commits is release packaging,
  documentation and tests only (no runtime source). Recorded separately from
  the wheel digest.
- Installed and smoke-tested on CPython 3.14.7: `get_logger`, a
  `FemtoStreamHandler.stderr()`, `info` returning the rendered string, and
  `flush_handlers()` all behave as the guide states.
- **Platform boundary: no 3.15 and no free-threaded wheel.** PyPI publishes
  only cp312/cp313/cp314 (including cp314 manylinux x86_64/aarch64, macOS,
  Windows). A 3.15 free-threaded interpreter resolves to "no usable wheels",
  and a source build then needs the Rust toolchain (rustc/cargo/maturin). The
  project's `requires-python` is `>=3.14` with no upper bound, so a resolver
  free to pick 3.15 or a free-threaded build would fail or silently fall back
  to a long source build. This host's `uv` defaults to 3.15.2 free-threaded,
  which is *not* the CI interpreter (CI pins 3.14 everywhere). Resolution: pin
  the development interpreter to 3.14 with a committed `.python-version`
  (verified: `uv sync` then selects 3.14.7) so the local venv matches CI and
  gets the wheel, and record the 3.15/free-threaded incompatibility as an
  explicit unsupported combination. CI already pins 3.14, so no CI change is
  needed beyond confirming it.
- **Caller never blocks and flush is bounded under a stalled sink.** Verified
  against both a full OS pipe and a Python handler whose `handle` never
  returns: 2,000–5,000 emits completed in ~16–23 ms with the caller unblocked,
  records were dropped and counted (`get_dropped()`), and `flush_handlers()`
  returned `False` at the documented ~2 s deadline. This is the measured basis
  for the "logging does not stall collection" claim.
- **Lazy `%s` formatting is gone.** `logger.warning("...%s", x)` raises
  `TypeError`. Every call site that currently uses parameterized logging must
  build the final string (f-string) first. This touches the ADR 0011 note that
  says messages use parameterized logging.
- **Records carry a structured `handle_record(record)` dict** with `logger`,
  `level`, `message`, `levelno`, `metadata` (`key_values`, `timestamp`,
  `thread_id`, `filename`, `module_path`, `line_number`), plus optional
  `exc_info` and `stack_info`. A Python handler must implement `handle`; if it
  also defines `handle_record`, only `handle_record` is called. This is the
  natural recording-handler seam for tests.
- **Levels are per logger.** A child never inherits the root level. Records
  are enqueued when the emitting logger's level admits them; the root level
  does *not* filter a propagated child record at the root handler (verified:
  root=ERROR, child default INFO still delivered INFO to the root handler). So
  level control must be set on the emitting logger, or via
  `ConfigBuilder().with_default_level(...)` for loggers named in the config.
- `with_default_level` applies to loggers named in the configuration; a logger
  not named and not given a level stays at INFO. So a narrow "collector at
  INFO" override means naming `ishiban.collector` in the config with that
  level. This preserves the existing documented `ishiban.collector` INFO
  override.
- `flush_handlers()` has a single two-second absolute deadline; a Python
  handler's `flush` returning falsy (other than `None`) fails the barrier.
  `close()` waits for the handler worker only up to its own timeout.
- Drops are counted on the logger (`get_dropped`), and femtologging's own
  drop warnings go to **stderr**, bypassing application loggers — so a
  saturated application queue cannot recurse into logging.
- `setup_rust_logging()` routes femtologging's internal warnings to stderr.
- Femtologging's registry is independent of stdlib `logging`; mixing is
  unsupported by upstream, but the two can coexist in one process (verified: a
  stdlib `uvicorn.error` handler and a femto handler both worked). We keep
  third-party loggers entirely on stdlib and never configure femto for them.
- `reset_manager()` removes every logger and is test-only; use it only inside
  tests, never in production code.

## Milestones

### Milestone 1 — Baseline harness and measurement (no production change)

Extend the existing benchmark tooling, not production. Keep the baseline
revision (`e78435d`, the Cuprum adoption head) reproducible.

- Add a small benchmark that replays the collector's diagnostic pattern
  (allowlisted warnings at the owning boundaries, including the
  `category=capacity suppressed=<n>` form) through two interchangeable sinks:
  the current stdlib path and a femtologging path.
- Measure: calls/second of the logging call itself (p50/p95/p99), event-loop
  lag under burst, dropped records, and shutdown drain latency with a stalled
  sink. Include a slow-sink and a during-burst-stall case.
- Record methodology and caveats. Do not add production telemetry.

Acceptance: the harness runs against both paths from one command; results are
recorded for later comparison in milestone 5.

### Milestone 2 — Dependency pin and vendored guides

Independent of runtime integration.

- Add `femtologging==0.2.0b1` (pinned exactly, with the standard
  prerelease-pin comment like Cuprum) to `pyproject.toml`; regenerate `uv.lock`.
- Vendor `docs/femtologging-users-guide.md` and
  `docs/femtologging-v0-2-0-migration-guide.md` with the agent-helper-scripts
  vendoring tool at tag `v0.2.0-beta1`; record the tool revision and
  invocation. Do not hand-edit generated guides.
- Link the guides in `docs/contents.md` and `AGENTS.md`; add a developer-guide
  subsection naming the pinned wheel digest and the tag/parent provenance.
- Verify the installed wheel smoke-test from a clean, non-editable environment
  (already done here; re-run in the committed test path if one exists).

Acceptance: `uv.lock` has the pin; vendored guides reproduce; Markdown gates
pass; the docs are discoverable.

### Milestone 3 — Collector diagnostic boundary and integration

`ishiban collect` first. Introduce a small, explicitly owned logging boundary
module (for example `ishiban/diagnostics.py`) that:

- owns the femto logger acquisition and the `collect` handler configuration
  (a bounded stderr handler), with a documented overflow policy;
- exposes a narrow structural logger type the collector-side modules depend on,
  so tests can inject a recording logger without a femto import in every test;
- documents ownership and reuse scope in the architecture documentation.

Migrate the collector-reachable modules: `collector`, `collector_retry`,
`collector_publication`, `collector_defaults`, `background_diagnostics`,
`background_tasks`, `background_schedule`, `background_state`,
`native_sweep_batch`, `github_pr`, `github_transport`. Build final strings (no
`%s`); keep expensive context behind the level check using `isEnabledFor`.

Map the stdlib `LogRecord`-based assertions to an injected recording handler;
keep redaction and level assertions, and the exact message/logger sequence. Do
not weaken any assertion.

Acceptance: collector diagnostics appear once each, on stderr, at the mapped
level; redaction holds; collection is not stalled by a stalled sink (proved by
the milestone-1 harness and a real-process test).

### Milestone 4 — Correctness, overflow, shutdown and tests

- Unit tests: boundary configuration applies only at `collect`; third-party
  loggers are untouched; level override honours the existing
  `ishiban.collector` INFO setting.
- Process tests: stdout/stderr separation, normal shutdown drains, overflow is
  observable without recursing, no duplicate or misrouted records, and
  cancelled shutdown stays bounded.
- Retain independent redaction and level tests.

Acceptance: all gates pass; new behaviour has failing-before/passing-after or
explicit new coverage; no assertion weakened.

### Milestone 5 — Measurement, postmortem and report

- Extend adoption to `ishiban serve`-owned diagnostics *only if* milestone 3–4
  evidence and the lifecycle tests justify it; otherwise record why it is
  deferred. `github_pr` and `github_transport` are shared by both processes —
  decide one consistent home for them.
- Write `docs/postmortems/femtologging-v0-2-0-beta1-adoption.md` with the
  before/after numbers, unmeasured cases, documented limitations, retained
  stdlib paths, and quantified code added/removed (excluding generated docs and
  lockfiles). Link from the issue and the PR.
- File or link focused upstream gaps with evidence; do not change Ishiban's
  diagnostic contract to paper over them.

Acceptance: results and a candid postmortem are linked; unresolved gaps are
visible before expanding rollout.

## Risks and open questions

- **Shared modules.** `github_pr`/`github_transport` are reached by both
  `collect` and `serve`. Either both processes configure femto for them
  consistently, or they remain stdlib until serve adoption. Decide in milestone
  3 with the benchmark in hand.
- **`caplog` breadth.** ~18 test modules assert on stdlib `LogRecord`. The
  recording-handler seam must be shared so the migration is mechanical and the
  allowlist check is unchanged.
- **Prerelease API churn.** Pin exactly; do not broaden resolution.
- **Unsupported combinations.** Record any platform/source-build requirement
  rather than relying on an accidental compiler fallback.
- **Release manifest.** `scripts/release_package_files.py` is a hand-maintained
  allowlist, not a discovery rule, so a new package module must be added to it.
  Adding `ishiban/diagnostics.py` was missed locally and only the
  `test-dist`/`test_release_dist_inspect` gates caught it; `make test-dist` is
  not part of the default local loop, so run it (or the distribution-contract
  test) before pushing a commit that adds a module.

## Progress log

- Planning probes complete (PyPI metadata, tag provenance, wheel smoke on
  3.14, level/propagation/format/queue semantics).
- Branch renamed and pushed; issue commented with the Lody session link.
- Milestone 1 (harness) is folded into milestone 5: the planned before/after
  benchmark compares the stdlib sink and the femto sink in one tool. The
  stalled-sink behaviour is already measured during planning (see Verified
  facts); the harness will reproduce it and add throughput and event-loop lag.
- Milestone 2 (dependency and docs) complete: `femtologging==0.2.0b1` pinned in
  `pyproject.toml`, `uv.lock` regenerated (only cp314 wheels resolve), and
  `.python-version` pins the dev interpreter to 3.14 so the wheel is used and
  the venv matches CI. Both guides vendored reproducibly at `v0.2.0-beta1` and
  linked from `docs/contents.md`, `AGENTS.md` and the developers' guide. The
  clean installed-wheel smoke from a fresh 3.14 venv imports `femtologging`
  (native `_femtologging_rs.cpython-314-...so`) and runs `ishiban --help`.
- Milestone 3 (collector boundary) complete, scoped to collector-exclusive
  loggers. `ishiban/diagnostics.py` owns logger acquisition, the per-logger
  level policy (`ishiban.collector` at INFO, other collector loggers at
  WARNING) and a bounded stderr handler installed only at the `collect` CLI
  boundary and shut down on every exit path. Migrated modules: `collector`,
  `collector_retry`, `collector_publication`, `collector_defaults`,
  `background_diagnostics`, `background_tasks`, `background_schedule`,
  `background_state`, `native_sweep_batch`. Every parameterized message became
  a final f-string.
- Decision: `ishiban.github_pr` and `ishiban.github_transport` are reached by
  both `collect` and `serve`, so they stay on the standard library for now.
  Migrating them while `serve` does not configure Femtologging would silently
  drop their serve-side diagnostics.
- Test bridge: `tests/conftest.py` forwards Femtologging records into pytest's
  `caplog` via `StdlibHandlerAdapter` and wraps `caplog.at_level` so a narrowed
  level governs the Femtologging loggers. `diagnostic_assertions.drain()` is
  the explicit flush the direct `caplog.records`/`caplog.text` readers call;
  `assert_warning_contract` drains itself. No allowlist, redaction or level
  assertion was weakened.
- Milestone 4 (correctness) complete: added `test_diagnostics_boundary.py`
  (ownership, level policy, third-party isolation, handler install/close,
  level-bridge) and `test_diagnostics_process.py` with a real stalled-sink
  child proving the caller never blocks and shutdown is bounded.
- Milestone 5 (measurement and report) complete:
  `tools/benchmark_diagnostics.py` (with the `tools/diagnostics_benchmark_*`
  support and path modules) compares stdlib and Femtologging per-call cost, the
  suppressed path, caller CPU/RSS, a realistic reconnect cycle, a stalled-sink
  burst, and event-loop lag.
  `docs/postmortems/femtologging-v0-2-0-beta1-adoption.md` records the results
  and upstream recommendations, and
  `docs/adrs/adr-0014-femtologging-diagnostics-boundary.md` records the
  decision. The serve path is deferred with its rationale in the postmortem.
- Pull request [PR #123][pr-123] merged to `main` as `a637459` on 2026-12-14.
  Local gates all pass: `make check-fmt`, `make lint`, `make typecheck`,
  `make markdownlint`, `make nixie`, `make dead-code`, `make duplication`; the
  only local test failures are the pre-existing `release_*` cases that need the
  pinned Python 3.14 and fail under the host 3.12 `python3`.
- Pre-merge CI failures were real and are fixed. `make test-dist` rejected the
  built wheel and sdist because `ishiban/diagnostics.py` was absent from
  `PACKAGE_SOURCE_FILES`; that manifest omission was the single cause of both
  the CI `lint-test` failure and the Act Validation `test_release_dist_inspect`
  failure. The final green evidence on `9d21ce3`: CI `lint-test` (`1049 passed`,
  `make test-dist` 4 passed) and Act Validation (`1049 passed`) both
  succeeded, as did Gecko Security and CodeRabbit. Post-merge `main` runs `CI`,
  `Coverage (main)` and `Act Validation` all succeeded.
- Corrected a weak assertion while reviewing the process test: the child had
  never installed the boundary's stderr handler, so `stderr == b""` proved
  nothing about stream separation. The child now installs it and emits a probe
  before the stall; the test asserts the probe reaches stderr and not stdout. A
  record emitted *after* the stall is never delivered, because the worker is
  stuck inside `handle` for good — an honest property of a permanently stalled
  sink, now stated in the child's docstring.

### Remaining work at hand-off

- Nothing outstanding for the collector scope. The deferred serve adoption is
  the next change, with its rationale in the postmortem's "serve decision".

[pr-123]: https://github.com/leynos/ishiban/pull/123

[issue-119]: https://github.com/leynos/ishiban/issues/119
[issue-117]: https://github.com/leynos/ishiban/issues/117
