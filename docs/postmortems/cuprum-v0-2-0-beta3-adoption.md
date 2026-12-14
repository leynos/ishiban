# Cuprum v0.2.0-beta3 adoption postmortem

This postmortem records how Ishiban adopted the published Cuprum 0.2.0-beta3
release as its external command execution abstraction, what the adoption cost
and gained, and what upstream changes would help the next adopter. It forms
part of the wider Cuprum downstream adoption and stabilization programme
referenced by [issue #117][issue-117]. The decision itself is recorded in
[ADR 013](../adrs/adr-0013-cuprum-command-execution.md).

It is evidence-led and deliberately candid: a working integration does not by
itself show that the API or its documentation are satisfactory.

## Scope and baseline

The repository was surveyed at revision `2cf943a` on `main`. Every production
external command ran through one in-house asyncio adapter: `_OwnedChild` and its
`discard_pipe`, `_terminate`, `_finish_child` and `reap_child` helpers in
`ishiban/lody_process_cleanup.py`, plus bounded JSON framing in
`ishiban/lody.py` and the `gh` transport in `ishiban/github_transport.py`. The
programs were `lody` (session observe, list and show, and agent-config show) and
`gh api graphql --input -`.

Cuprum already appeared in repository guidance but was not a dependency. The
[scripting standards](../scripting-standards.md) prescribed it for scripts with
an unpinned example header, and the [packaged frontend ADR][adr-011] adapted
its release pipeline.

## Prerequisites verified

- PyPI publishes `cuprum==0.2.0b3`; the release resolved on 2026-12-13. The
  resolved wheel in this environment is the pure-Python
  `cuprum-0.2.0b3-py3-none-any.whl` (sha256
  `a0381eafe0a9708cff0fda26df55e0960d192320d64fc73fd10c2984b9b6ea79`).
- The upstream `v0.2.0-beta3` tag resolves to commit
  `2d1b6e25303c8357caf5e7d1d271c7e9641fbcc1`, verified independently with
  `git ls-remote` against `leynos/cuprum`.
- The tagged source and published sdist correspond: the vendored guides were
  generated from a checkout at that exact commit, and the release's own tests
  execute its documentation examples.
- The installed interpreter is CPython 3.15.2 (free-threaded). Cuprum's optional
  native Rust pump is not built for this interpreter, so `is_rust_available()`
  returned `False` and every run exercised the pure-Python backend. See the
  "unmeasured workloads" note under Performance.

## Documentation assessment

The two upstream guides were vendored at the release tag:
[Cuprum users' guide](../cuprum-users-guide.md) and
[Cuprum 0.2.0 migration guide](../cuprum-v0-2-0-migration-guide.md). Both were
sufficient to complete the adoption without reading upstream source for any
public behaviour. Specific observations:

- **Discoverability.** The users' guide's task table and the migration guide's
  obligation tables made the relevant APIs easy to find. `start_bytes`,
  `BoundedCapture`, `StdinInput`, `bind_executable`, `scoped`, `observe` and
  `ExecutionContext(cancel_grace=...)` were all reachable from the table of
  contents.
- **Most useful examples.** The "Consume output from a running child as bytes",
  "Bind a catalogued program to a specific executable", "Define an application
  catalogue" and "When a line callback fails" sections were directly reusable.
  The executed-example convention (every Python example runs in upstream's test
  suite) made them trustworthy.
- **Ambiguities encountered.**
  - The interaction between `start_bytes` and an *unobserved* stream is stated
    once, *after* the worked example: "Consume each stream concurrently when
    both may produce more than a pipe buffer". The example itself reads stdout
    to EOF and only then stderr, so the warning contradicts the code above it.
    Copied literally, with a child that writes a pipe buffer or more to stderr
    before its four stdout bytes, the example never completes: measured here as
    still running at 12 s for 64 KiB and at 90 s for 1 MB, whereas
    `asyncio.gather` over both drains finished 8 MB in about two seconds. A
    documented counterfactual is not enough when the copyable example hangs.
  - The provenance of a `run_bytes` overrun is split between two mechanisms:
    `TimeoutExpired` for deadlines and the `captures` record's `truncated` flag
    for `BoundedCapture`. The guide documents both, but a caller must know that
    a bounded capture keeps the *tail* silently and that overrun detection is the
    caller's job. The guide shows no overrun recipe, so the first integration
    added one byte to the bound and rejected any truncated record. That still
    waited for the child to finish or the deadline to expire before reporting a
    hard overrun, so the transport later moved to counting bytes on
    `start_bytes`' live stdout and rejecting the first byte over the bound
    (see the seventh-review entry below).
  - `scoped(catalogue=...)` and `bind_executable` are described as scope-local
    `ContextVar` state. The guide's concurrency notes make it clear the state is
    per-task, but a first-time reader may not realize a command built at module
    import still picks up a scope entered later. A one-line statement of that
    fact beside `bind_executable` would help.
  - The relative-binding paragraph says a separator-bearing relative path with
    no `cwd` "is taken as relative to the process's own directory". It is not:
    `allow_relative=True` validates through `PurePath(...).as_posix()`, so
    `./tool` becomes `tool` and is resolved on `PATH`. With a local `tool` and a
    `PATH` `tool` present, binding `./tool` ran the `PATH` one, which is a silent
    way to execute the wrong program.
- **Where upstream source was consulted.** None was required for public
  behaviour. Reading `_process_lifecycle`, `_process_signal` and `_wait4_*` was
  useful only to *confirm* the teardown contract (post-SIGKILL reap without a
  backstop) for this postmortem, not to use an undocumented API.
- **Vendored-guide style and portability.** Both guides use second-person
  wording ("you"), which this repository's own prose style avoids, and some
  examples assume POSIX (`OWN_GROUP`, `-15` exit codes). These are verbatim
  upstream imports, so they are upstream choices, not something Ishiban edits
  or re-vendors to change; the vendoring convention explicitly forbids hand
  edits and the tool refuses a source that already carries the note. Ishiban
  targets POSIX only, so the platform-specific examples do not affect this
  repository; they are recorded here as documentation recommendations for
  upstream rather than corrected in the vendored copy.

## API flexibility

Cuprum expressed every repository requirement without a workaround, with one
deliberate adaptation:

- **Directly migratable.** Bounded JSON reads, observer line streaming, the
  GraphQL request/response, executable substitution for tests, and the program
  allowlist all map onto documented Cuprum capabilities: `start_bytes` for live
  bytes, `RunOutputOptions(capture=False)` plus a concurrent stderr drain,
  `StdinInput` for the request body, `bind_executable` for the test fixture
  path, and a project catalogue for the allowlist.
- **Requiring adaptation.** The observer stream needed raw bytes, not decoded
  lines, because the append-only journal stores each record exactly as the
  child wrote it. `SafeCmd.lines()` decodes and drops the terminator, so the
  repository frames `start_bytes` chunks on newlines itself. This is an
  intentional composition of two documented APIs, not a missing capability.
- **No blocked sites.** No production execution site failed to migrate.

The abstractions composed naturally with the existing hexagonal boundaries.
`GitHubTransport`, `PullRequestLookup`, the collector's executable parameter
and the API's reader construction sites were kept; only the process mechanism
beneath them changed.

## API ergonomics

- **Naming and types.** `Program` as a nominal `NewType` over `str`, `SafeCmd`,
  `RunningBytesCommand` and `ByteStreamReader` read clearly and type-check
  cleanly under `ty` and Pylint. `ArgValue` gives a precise builder domain.
- **Defaults.** `capture=True` is a sensible default for `run()`, but
  `start_bytes` always pipes both streams even with `capture=False`, which is
  the single most surprising behaviour for a "read one stream" caller. It is
  correct (the live readers need pipes), but it forces the stderr drain.
- **Boilerplate.** The `async with await command.start_bytes(...) as handle`
  shape and the paired `RunOutputOptions`/`ExecutionContext` are necessary but
  verbose. Bundling the program, executable and argv in a small `Command`
  value, as Ishiban now does, removes the repetition at call sites.
- **Testability and CmdMox.** A CmdMox shim registered on `PATH` is what
  `bind_executable(program, "lody")` runs, so existing command-response
  fixtures work unchanged; the migration needed no CmdMox API change.
  Independent real-process evidence is stronger than before because Cuprum's
  `observe()` events report the OS-observed exit signal and PID, which the
  deleted adapter exposed only through private attributes.

## Engineering outcomes

Production execution-management code changed between `2cf943a` and this change,
excluding generated documentation and lockfiles, measured with
`git diff --numstat 2cf943a HEAD -- ishiban/`:

| File                                              | Added   | Deleted | Net      |
| ------------------------------------------------- | ------- | ------- | -------- |
| `ishiban/lody_process_cleanup.py` (deleted)       | 0       | 167     | −167     |
| `ishiban/commands.py` (new Cuprum adapter)        | 257     | 0       | +257     |
| `ishiban/lody_observer.py` (new observer stream)  | 236     | 0       | +236     |
| `ishiban/lody.py` (framing kept, adapter removed) | 110     | 88      | +22      |
| `ishiban/session_show.py`                         | 36      | 30      | +6       |
| `ishiban/session_agent.py`                        | 19      | 15      | +4       |
| `ishiban/lazy_activity.py`                        | 11      | 6       | +5       |
| `ishiban/github_transport.py`                     | 16      | 23      | −7       |
| `ishiban/collector.py`                            | 16      | 18      | −2       |
| `ishiban/cached_lody_reads.py`                    | 2       | 2       | 0        |
| **Total**                                         | **703** | **349** | **+354** |

The production code grew by about 354 net lines: Cuprum replaces bespoke
teardown with an explicit catalogue, a `Command`/`ByteRead` value, an
executable-binding scope and the repository's own framing and bounded observer
queue, split across `ishiban/lody.py` and `ishiban/lody_observer.py`. The
important reduction is conceptual, not lexical: one maintained library owns
spawning, teardown, live streams, cancellation and a Rust-accelerated pump,
instead of one handwritten adapter, and the deleted adapter's private
`_OwnedChild` attributes no longer appear in tests. One dependency was added
(`cuprum==0.2.0b3`, pinned exactly) and none removed; `cmd-mox` remains the
ordinary command double.

Migration effort: the mechanical rewrite was bounded, but two areas needed
care. First, several collector tests patched the deleted `child` seam with a
fake `StreamReader`; they now patch the repository's own `observer_lines` seam,
which keeps them independent of Cuprum. Second, reading raw observer bytes had
to be framed explicitly so the journal keeps the child's exact row.

A downstream review of the first integration exposed four behaviours that the
upstream guides describe only in passing, and that the adapter now makes
explicit:

- `BoundedCapture(max_bytes=N+1)` reports `truncated=False` for a stream of
  exactly `N+1` bytes, because nothing was dropped. Overrun detection therefore
  checks the returned length as well as the capture's `truncated` flag. (The
  transport has since moved to a live byte count; this remains a real property
  of `BoundedCapture` worth documenting upstream.)
- A single `start_bytes` chunk can carry the closing brace and later output; the
  JSON reader returns only through `framer.consumed_bytes`, never the whole
  buffer, so trailing bytes in the same read cannot corrupt the decode.
- `start_bytes` pipes both streams regardless of `capture=False`, so every live
  reader drains the stream it does not consume; the observer and catalogue
  readers both do this concurrently.
- The observer's hand-off queue is bounded (`OBSERVER_QUEUE_DEPTH`), so a
  consumer stalled by storage retries stops the publisher rather than growing
  an unbounded buffer, and the publisher forwards launch and stream failures to
  the consumer so it never waits for a marker that will not come.

A second review pass added three more hardening changes:

- The observer's teardown join uses `asyncio.wait`, so a caller cancelled while
  the publisher is being reaped still receives its `CancelledError` after the
  child is gone, instead of having the cancellation absorbed.
- A launch failure (a missing or unexecutable program) is reported with a fixed
  `ProtocolError` message, not the exception text, because the collector
  persists `str(error)` in its health row and a `FileNotFoundError` names a
  private filesystem path.
- The benchmark waits for the TERM-resistant fixture to emit its first record
  before cancelling, so it measures the resistant teardown rather than an
  ordinary one when startup is slow.

A third review pass exposed two `bind_executable` behaviours that the guide
does not spell out, and the adapter now handles explicitly:

- `bind_executable(..., allow_relative=True)` validates through
  `PurePath(...).as_posix()`, so `./lody` is normalized to `lody`. With no
  `cwd` set, that bare name is then resolved on `PATH`, which could run an
  installed executable instead of the selected local file. The adapter anchors
  any executable with a path separator (`./lody`, `bin/lody`) to an absolute
  path before binding, while a genuinely bare name such as `lody` stays a
  `PATH` lookup.
- An invalid binding (an empty name, a NUL byte, or a `..` segment) raises
  `InvalidExecutableBindingError`, a `ValueError` importable from
  `cuprum.executable_binding` but not from the package root, before any child
  starts. A failure that escapes an observer's publisher with no marker would
  leave its consumer waiting forever, so the publisher now forwards that
  `ValueError` to the consumer as a fixed `ProtocolError`.

A fourth review pass tightened two more edges:

- The adapter anchors an executable that names a file by resolving its
  containing directory and keeping the final component verbatim, rather than
  calling `Path.resolve()` on the whole path. `resolve()` follows a symlink,
  and because Cuprum passes the bound path as the child's `argv[0]`, a launcher
  that selects its tool from `argv[0]` would run the symlink target's name
  instead of the selected one. `Path.absolute()` was the first attempt, but it
  keeps `..` segments, which Cuprum rejects even with `allow_relative=True`;
  resolving only the directory removes them while preserving the selected name.
  Absolute bindings with parent segments are normalized the same way.
- JSON Lines permits a final record with no trailing newline. The observer
  publisher now flushes a complete unterminated remainder to the consumer
  before its terminal marker, and rejects an over-long remainder as a protocol
  error, so a cleanly exiting `lody` does not lose its final envelope.

A fifth review pass closed the same gap for the complete-capture path:

- `read_json_object` already translated a `LiveStreamError` raised either inside
  the read loop or from the block's own `__aexit__` into a `ProtocolError`, but
  `run_bytes` did not. `LiveStreamError` is a `RuntimeError`, and the GitHub
  transport's `except ProtocolError` clause does not catch it, so a failed
  stdout drain on one batch would have aborted the whole refresh instead of
  marking that batch unavailable and keeping earlier successful batches.
  `run_bytes` now wraps its whole `live_bytes` block the same way, with a
  dedicated test that fails only at context exit.

A sixth review pass cleared three edges the merge with `main` exposed:

- `main` had added root-array support to the JSON reader for the new
  background probes. The merge keeps it on the Cuprum live stream: the
  transport prelude recognizes a root array and lets an incomplete `[\n` prefix
  wait for its first item, and `read_json_object` delegates to the array-capable
  `read_json_value` as its object-only specialization.
- The test-only raw-child teardown now closes the owned stdout read transport
  when it finishes. `kill()` ends the direct child, but a descendant that
  inherits the merged pipe holds the transport open until it disconnects, so
  the helper used to leak a descriptor; the new test proves it closes.
- `AGENTS.md` now states the one exception to the subprocess-lifetime bound,
  matching the ADR, and the developers' guide records the relative-binding
  caveat rather than editing the vendored guide.

A seventh review pass closed one further gap in the observer publisher:

- The publisher enqueued a terminal marker only for the exceptions it named.
  An unexpected error, such as one raised during teardown, ended the pump with
  no marker, so the collector blocked on the queue and never reconnected. A
  catch-all after the specific handlers now publishes a fixed `ProtocolError`;
  `CancelledError` is a `BaseException` and still propagates, and the narrower
  handlers keep their own messages. The regression test hangs without it.

Retained technical debt:

- The two raw-child test harnesses keep a test-only teardown in
  `tests/merged_output_process.py`; this is deliberate and documented there.
- Cuprum's post-SIGKILL reap has no independent backstop, unlike the deleted
  adapter's seven-second bound. The [ADR][adr-013] records the precise limit: a
  normally responsive child is reaped promptly, but a process in
  uninterruptible sleep (Linux state `D`) does not act on SIGKILL until its
  kernel wait ends, so that pathological post-SIGKILL wait is unbounded.

## Performance

Methodology: two reference implementations of the same four workloads, one
through the new Cuprum adapter and one through the pre-adoption asyncio adapter
extracted verbatim from `2cf943a`. Both run on CPython 3.15.2 free-threaded on
Rocky Linux 10, alternating `in-house → cuprum → in-house → cuprum` for three
rounds of five repetitions each, so environmental drift affects both equally.
The workloads are a bounded JSON object with a lingering child, a 32 MiB
catalogue-shaped read, one thousand observer lines, and cancellation of a
TERM-resistant child. Raw medians in seconds:

| Workload              | Round | In-house | Cuprum |
| --------------------- | ----- | -------- | ------ |
| bounded JSON object   | 1     | 0.0251   | 0.0237 |
|                       | 2     | 0.0227   | 0.0245 |
|                       | 3     | 0.0211   | 0.0218 |
| 32 MiB catalogue      | 1     | 4.6234   | 4.7517 |
|                       | 2     | 4.6153   | 4.6879 |
|                       | 3     | 4.7080   | 4.7465 |
| 1000 observer lines   | 1     | 0.0403   | 0.0297 |
|                       | 2     | 0.0288   | 0.0293 |
|                       | 3     | 0.0318   | 0.0312 |
| cancel TERM-resistant | 1     | 3.3036   | 3.3157 |
|                       | 2     | 3.3070   | 3.3180 |
|                       | 3     | 3.3039   | 3.3081 |

Findings:

- **Demonstrated.** No workload shows a material regression. The 32 MiB read is
  within about 2% across rounds and tracks the cost of moving the same bytes
  through an extra queue; the observer and object reads are within noise.
  Cancellation latency is dominated by the three-second `cancel_grace` both
  implementations share, so the two are indistinguishable.
- **Hypothesis, not demonstrated.** The Cuprum adapter likely has slightly
  higher per-child fixed overhead because `start_bytes` builds two lossless
  live queues in addition to the capture. The object-read and line-read medians
  hint at this but the interleaved spread is larger than the difference.
- **Peak memory.** Process peak RSS ranged 148–195 MiB for the in-house run and
  193–223 MiB for Cuprum across rounds. The figure includes the 32 MiB fixture
  buffers and the whole five-repetition run, so it is not a steady-state
  measurement; the difference is consistent with Cuprum's live queues holding
  one bounded chunk per stream. It is not evidence of unbounded growth.
- **Unmeasured workloads.** The native Rust pump (`is_rust_available()` was
  `False` here) was not exercised; its throughput and CPU profile remain
  unmeasured on this platform. Sustained multi-hour follow-observer memory,
  Windows behaviour, and the batched lazy-activity fan-out under real load were
  not measured either. The benchmark tool (`tools/benchmark_cli_processes.py`)
  reproduces the four measured workloads.

No upstream performance investigation is recommended on this evidence; the
overhead is within the cost of the external program itself.

## Upstream recommendations

1. **Make the `start_bytes` example drain both streams, and show a fail-closed
   overrun check.**
   - Problem: the recipe's example reads `handle.stdout` to EOF and only then
     `handle.stderr`, while the concurrency warning appears *after* it. Copied
     literally against a child that writes a pipe buffer or more to stderr
     first, the example never completes. The bounded-capture section documents
     the `dropped_bytes`/`truncated` fields but shows no fail-closed pattern.
   - Evidence: with the child writing N bytes to stderr and then four to stdout,
     the guide's order was still running at 12 s for 64 KiB and at 90 s for
     1 MB, while `asyncio.gather` over both drains completed 8 MB in about two
     seconds. The bounded-capture record itself was verified directly: a 1025-byte
     stream under `BoundedCapture(max_bytes=1024)` reports `dropped_bytes == 1`.
   - Affected API: `SafeCmd.start_bytes`, the "Consume output from a running
     child as bytes" and "Bounded capture" recipes.
   - Proposed direction: move the concurrency note above the example and use
     `asyncio.gather` in it; add a two-line fail-closed overrun check beside the
     capture field table. Severity: high for first-time adopters, because the
     failure mode is a silent hang. Raised as
     [cuprum#830](https://github.com/leynos/cuprum/issues/830).

2. **Correct and complete the `bind_executable` recipe.**
   - Problem: the guide says a separator-bearing relative binding with no `cwd`
     is "taken as relative to the process's own directory". It is in fact
     normalized by `PurePath(...).as_posix()`, so `./tool` becomes `tool` and is
     resolved on `PATH`. The recipe also leaves implicit the build-now/bind-at-
     spawn timing, and never names `InvalidExecutableBindingError` or its import
     path.
   - Evidence: with a working-directory `toolprobe` printing `LOCAL-RELATIVE`
     and a `PATH` `toolprobe` printing `PATH-MATCH`, binding `./toolprobe` ran
     the `PATH` one and reported `resolved_path == "toolprobe"`. The error class
     is not exported from `cuprum`, only from `cuprum.executable_binding`.
   - Affected API: `bind_executable`, `scoped`, `InvalidExecutableBindingError`.
   - Proposed direction: correct the relative-binding sentence, state the
     timing, and document the error's type and location. Severity: medium
     (silent selection of the wrong executable is the more serious half).
     Raised as [cuprum#831](https://github.com/leynos/cuprum/issues/831).

3. **Offer a bounded, supervised background reap for `start_bytes` teardown.**
   - Problem: the shielded post-SIGKILL reap in
     `cuprum._process_lifecycle._settle_shielded` waits for the direct child's
     reap without a bound, even under caller cancellation. For a process in
     uninterruptible sleep (Linux state `D`) this makes the teardown of a
     cancelled `start_bytes` read unbounded. The old in-house adapter bounded the
     caller's wait with a seven-second backstop, but only by abandoning the wait
     and leaking the unreaped child.
   - Affected API: `SafeCmd.start_bytes` teardown, `ExecutionContext`.
   - Evidence: this is a design limitation, not a reproduced failure; a
     `D`-state child is unkillable by any signal, so it was not induced in a
     test. It conflicts with the adopter's `AGENTS.md` invariant that subprocess
     lifetime and cancellation cleanup stay bounded; see
     [ADR 013](../adrs/adr-0013-cuprum-command-execution.md).
   - Proposed direction: let a caller bound the *caller-facing* teardown and
     hand the outstanding reap to a supervised background task, reported through
     the existing `teardown_error`/`settled` events, so no waiter is leaked and
     no caller blocks indefinitely. Severity: low probability, high impact when
     it occurs. A focused upstream feature request is the right vehicle; it must
     not be re-implemented downstream, because the reap is internal to Cuprum.
     Raised as [cuprum#832](https://github.com/leynos/cuprum/issues/832).

Recommendations 1–2 are documentation and recipe improvements. Recommendation 3
is a design limitation in the teardown contract. Ishiban found no reproducible
defect that would justify raising an upstream bug against `v0.2.0-beta3`.

## Conclusion

Adopting Cuprum removed the repository's bespoke process-management code and
cost no measurable performance. The guides were sufficient to complete the
adoption; the recommendations above would reduce friction for the next adopter,
chiefly around the `start_bytes` stderr-drain obligation and bound-overrun
detection.

The behavioural invariants are preserved, with one recorded exception: the
previous seven-second caller-facing teardown backstop is not reproduced. Cuprum
bounds only the SIGTERM-to-SIGKILL grace and then awaits the direct child's own
reap without a further bound, so a process in uninterruptible sleep (Linux state
`D`) can extend a cancelled read's teardown indefinitely. That is documented
as a deliberate exception in
[ADR 013](../adrs/adr-0013-cuprum-command-execution.md) and raised as upstream
recommendation 3 above
([cuprum#832](https://github.com/leynos/cuprum/issues/832)); it is not
concealed here as a preserved invariant.

[adr-011]: ../adrs/adr-0011-packaged-frontend-and-release-pipeline.md
[adr-013]: ../adrs/adr-0013-cuprum-command-execution.md
[issue-117]: https://github.com/leynos/ishiban/issues/117
