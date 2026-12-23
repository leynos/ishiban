# RFC 0001: OpenTelemetry metrics

## Preamble

- **RFC number:** 0001
- **Status:** Proposed
- **Created:** 2026-12-23

## Summary

Ishiban can say that a read failed, but not how long reads take, how often a
cache helps, or how close it runs to its limits. This RFC proposes a small,
opt-in set of [OpenTelemetry][otel-metrics] metrics to answer those questions.

Metrics are off by default. When enabled, `ishiban collect` and `ishiban serve`
each push them over the OpenTelemetry Protocol (OTLP) to a collector on the
same host. Every label comes from a fixed list, every instrument has a hard
series limit, and no identity, path or payload is recorded.

Accepting this RFC would settle the metrics questions that [ADR 0011][adr-0011]
left open, and [issue #113][issue-113]. Tracing stays out of scope.

## Problem

[ADR 0011][adr-0011] classified the operational questions that Ishiban can
answer. It deferred these, because a rollout first needed a named purpose, a
cardinality budget, an exporter and a retention policy:

- **Q5:** How long do lookups, subprocesses and queue waits take?
- **Q6:** What are the cache hit, miss, unavailable-hit and eviction ratios?
- **Q7:** How many reads and waiters are active?

Since then the need has grown. The same request has returned in reviews of the
default-branch cache, the GitHub App transport and Issue-to-Prompt Studio. Each
answer added another set of process-local counts or timing records. They are
bounded and safe, but they cannot be graphed or compared across restarts, and
reading some of them requires code running inside the process.

The practical questions are:

1. Is the board slow because of Lody, GitHub, SQLite or a queue in Ishiban?
2. Do the caches prevent enough reads to justify their expiry times?
3. Is a limit too tight, so that reads are refused during normal use?
4. When did each collector pass last succeed?
5. Is Studio showing stale data, and is a retry delay the reason?

## Current state

- `ishiban/diagnostics.py` owns fixed-label, saturating read-outcome counts for
  each process.
- `ishiban/github_app_diagnostics.py` times each GitHub batch and logs a fixed
  outcome.
- `CachedLodyReads` shares pending reads, caches results and warns when it
  refuses one at capacity. It counts neither hits nor durations.
- `ishiban/commands.py` is the only module that starts external commands.
- `serve` has an HTTP listener on loopback. `collect` has none.
- ADR 0011 forbids identities, paths, payloads and exception text in
  diagnostics. It also requires a security decision before any telemetry leaves
  the host.

## Goals and non-goals

- Goals:
  - Answer Q5 to Q7 and the five practical questions above.
  - Keep every label fixed, private data out, and memory bounded.
  - Cost almost nothing when disabled, and never slow or fail a read when
    enabled.
  - Work with any OTLP receiver, without choosing a vendor.
- Non-goals:
  - Add traces, spans, exemplars or log export.
  - Send telemetry beyond the local host.
  - Replace the warnings in ADR 0011 or the collector health record.
  - Identify which session, repository or pull request was slow.
  - Record browser metrics.

## Proposed design

### Overview

Each process owns one meter provider. A background thread collects the current
totals every 60 seconds and posts them to a receiver on loopback.

For screen readers: the following diagram shows `collect` and `serve` recording
through one metrics boundary, each exporting to an optional OpenTelemetry
Collector on the same host, which feeds a metrics store and dashboard.

```mermaid
flowchart LR
    subgraph host["Local host"]
        subgraph collect["ishiban collect"]
            CP["Collector passes"] --> CM["Metrics boundary"]
        end
        subgraph serve["ishiban serve"]
            SR["Reads, HTTP and Studio"] --> SM["Metrics boundary"]
        end
        CM -->|"OTLP over loopback"| OC["OpenTelemetry Collector"]
        SM -->|"OTLP over loopback"| OC
        OC --> DB["Metrics store and dashboard"]
    end
```

_Figure 1: Metrics flow, all on one host._

### Metrics boundary

A new module, `ishiban/metrics.py`, is the only place that names instruments
and labels. Callers use typed methods and enumerations, never free-form strings:

```python
class LookupResult(enum.StrEnum):
    """How one read of a cached lookup was answered."""

    HIT = "hit"
    UNAVAILABLE_HIT = "unavailable_hit"
    JOINED = "joined"
    LOADED = "loaded"
    REJECTED = "rejected"


class LookupMetrics(typ.Protocol):
    """Record bounded facts about cached lookups."""

    def answered(self, reader: Reader, result: LookupResult) -> None: ...

    def loaded(self, reader: Reader, outcome: Outcome, seconds: float) -> None: ...
```

Domain and policy modules do not import OpenTelemetry. Adapters receive the
narrow protocol that they need, and the default implementation does nothing.
`ishiban/metrics_export.py` builds the real implementation, and only the CLI
composition roots import it. The architecture check enforces both rules.

Existing timing helpers, such as `measured_batch`, record the metric beside the
log record. Each measurement therefore has one owner and one clock.

### Instruments

Names follow OpenTelemetry [naming guidance][otel-naming]. Durations are in
seconds. The _Limit_ column is the largest number of label combinations.

| Instrument                            | Type            | Labels                                 | Limit | Answers                 |
| ------------------------------------- | --------------- | -------------------------------------- | ----- | ----------------------- |
| `ishiban.lookup.reads`                | Counter         | `reader` (4), `result` (5)             | 20    | Q6, refused reads       |
| `ishiban.lookup.evictions`            | Counter         | `reader` (4), `reason` (2)             | 8     | Q6                      |
| `ishiban.lookup.load.duration`        | Histogram       | `reader` (4), `outcome` (6)            | 24    | Q5                      |
| `ishiban.lookup.pending`              | Up-down counter | `reader` (4)                           | 4     | Q7                      |
| `ishiban.subprocess.duration`         | Histogram       | `command` (5), `outcome` (6)           | 30    | Q5                      |
| `ishiban.github.batch.duration`       | Histogram       | `outcome` (10)                         | 10    | Q5, GitHub refusals     |
| `ishiban.github.token_retries`        | Counter         | `outcome` (9)                          | 9     | GitHub sign-in problems |
| `ishiban.metrics.export.failures`     | Counter         | None                                   | 1     | Gaps in this data       |
| `ishiban.collector.pass.duration`     | Histogram       | `pass` (4), `outcome` (4)              | 16    | Slow collection         |
| `ishiban.collector.last_success.time` | Gauge           | `pass` (4)                             | 4     | Freshness               |
| `ishiban.journal.events`              | Counter         | `result` (2)                           | 2     | Journal activity        |
| `http.server.request.duration`        | Histogram       | Method, route template and status code | 100   | Slow API requests       |
| `ishiban.sse.connections`             | Up-down counter | None                                   | 1     | Q7                      |
| `ishiban.sse.resets`                  | Counter         | None                                   | 1     | Slow browser clients    |
| `ishiban.studio.reads`                | Counter         | `resource` (5), `result` (5)           | 25    | Studio cache value      |
| `ishiban.studio.refresh.duration`     | Histogram       | `resource` (5), `outcome` (10)         | 50    | Slow or failing sources |

_Table 1: Proposed instruments._

The first eight rows apply to both processes, the next three to `collect`, and
the last five to `serve`. The Studio rows depend on [pull request #108][pr-108].

Label values are:

- `reader`: `activity`, `session_show`, `agent_config` or `default_branch`.
- `command`: `activity`, `show`, `catalogue`, `status` or `background`. The
  long-lived observer stream is excluded, because its duration is its uptime.
- `outcome`: `ok`, `cancelled`, `error`, and those ADR 0011 categories that the
  owning boundary can produce. `cancelled` is a separate result and never
  counts as a failure.
- `pass`: `reconcile`, `enrichment`, `background` or `stale_active`.
- `resource`: the five Studio resource kinds, such as `github_issues_list`.
- Studio `result`: `cached`, `refreshed`, `revalidated`, `stale` or `deferred`.
  `deferred` means that a retry delay held back the read.

`http.server.request.duration` follows the
[HTTP semantic conventions][otel-http]. It uses the matched route template,
never the raw path or query, and maps unmatched paths to `other`. Unknown
methods become `_OTHER`. Streaming routes are excluded, because a request that
stays open for hours would distort the histogram.

Lookup and subprocess durations differ deliberately. A lookup load includes its
wait for a concurrency slot; a subprocess duration does not. A large gap
between them therefore points to queueing in Ishiban, not a slow command.

Ishiban's own histograms share these boundaries, in seconds: 0.05, 0.1, 0.25,
0.5, 1, 2.5, 5, 10, 20 and 45. The last two match existing deadlines.

### Cardinality budget

The limits in Table 1 allow 128 label combinations in `collect` and 283 in
`serve`, 411 in total. A store that expands histograms into buckets, such as
Prometheus, would hold about 4,300 series. Adding an instrument or label value
requires a change to this budget in the same commit.

Three layers enforce it:

1. Enumerations make an unknown label a type error.
2. Each instrument has a view that keeps only its declared label keys and sets
   its series limit. The software development kit (SDK) default is 2,000 per
   instrument, which is far too high here.
3. A test records every permitted combination and checks that none reaches the
   SDK's overflow series. An overflow in use is a defect.

### Export

OTLP over HTTP is the only export format. The exporter is a small
implementation of the SDK's public `MetricExporter` interface. It encodes with
OpenTelemetry's own encoder and posts with `httpx2`, which Ishiban already uses.

The stock OTLP HTTP exporter is unsuitable for these reasons, each checked
against version 1.46.2:

- It merges headers from `OTEL_EXPORTER_OTLP_HEADERS`, even when configured in
  code. Credentials meant for another program could be sent to Ishiban's
  receiver.
- On failure, it logs the endpoint and the exception text, which ADR 0011
  forbids.
- It adds `requests` and its dependencies as a second HTTP client.

The exporter:

- accepts only an `http` URL whose host is a literal loopback address, such as
  `http://127.0.0.1:4318/v1/metrics`. It refuses host names, including
  `localhost`, because they can resolve elsewhere;
- ignores proxy settings and refuses redirects;
- sends no credentials;
- allows 5 seconds for each export and does not retry within an interval.
  Totals are cumulative, so the next success includes what was missed; and
- logs one fixed warning when exports start to fail and one message when they
  recover, not one for each attempt.

Resource attributes are built directly, not with `Resource.create`, which copies
`OTEL_RESOURCE_ATTRIBUTES` and could add a host name. The only attributes are
`service.name`, set to `ishiban-collect` or `ishiban-serve`, and
`service.version`. Exemplars are switched off explicitly.

### Configuration

| Setting                                            | Default     | Meaning                                 |
| -------------------------------------------------- | ----------- | --------------------------------------- |
| `--metrics-endpoint` or `ISHIBAN_METRICS_ENDPOINT` | Unset (off) | Loopback OTLP address                   |
| `--metrics-interval` or `ISHIBAN_METRICS_INTERVAL` | 60 seconds  | Export interval, from 10 to 300 seconds |

_Table 2: Proposed settings for both commands._

An invalid endpoint, or enabling metrics without the optional packages, stops
the command at startup with a clear message. The SDK also honours
`OTEL_SDK_DISABLED=true` as an off switch.

### Runtime behaviour

- Recording only updates memory. In a rough local check on Python 3.14, it took
  about 5 microseconds with the SDK and 0.1 with the no-op instrument. Phase 2
  must confirm this in a benchmark.
- Export runs on the SDK's own thread. It never uses the event loop or SQLite.
- Gauges are set when their value changes. Observable callbacks are not used,
  because they would run on the export thread and read state owned by the event
  loop.
- Shutdown makes one final export and stops within 5 seconds, after collection
  has stopped and the journal is closed.
- A recording or export error never changes the result of a read.

### Dependencies

`opentelemetry-sdk` and `opentelemetry-exporter-otlp-proto-common` form an
optional extra, `ishiban[metrics]`. They bring in `protobuf`, the OpenTelemetry
API, protocol and semantic-convention packages, and `typing-extensions`. The
base installation gains nothing. Releases declare support for Python 3.14.

### Dashboard and retention

The repository would include:

- a local Compose example with an OpenTelemetry Collector, a metrics store and
  Grafana, all published on loopback only;
- one dashboard with rows for freshness, latency by source, cache value,
  refused reads and Studio; and
- a short operator guide that explains how to read each panel.

The example keeps data for 15 days. Ishiban itself stores no metrics. An
operator who forwards data from their own collector to another host makes that
decision outside Ishiban, and the guide must say so.

## Requirements

### Functional requirements

- With no endpoint set, Ishiban starts no metrics thread, imports no
  OpenTelemetry package and makes no metrics connection.
- With an endpoint set, each instrument in Table 1 reports the event it names,
  exactly once, at the boundary that owns it.
- An unavailable receiver has no effect beyond the fixed warnings and the
  failure count.

### Technical requirements

- Names, keys and values come only from `ishiban/metrics.py`.
- Tests use the SDK's in-memory reader and cover success, each failure category,
  cancellation, shared reads and reads refused at capacity.
- Property tests confirm that arbitrary identities, paths and error text never
  reach an exported payload.
- A test sets hostile `OTEL_*` and proxy variables and confirms that they change
  neither the payload nor the destination.
- A process test confirms the shutdown limit when the receiver accepts a
  connection but never replies.
- The developer guide's diagnostic register lists each instrument.

## Compatibility and migration

Existing warnings, health records, HTTP responses and stored data do not
change. Each phase is a separate pull request that can ship alone:

1. **Decide.** Record the accepted choices in an ADR that amends ADR 0011's
   deferral of metrics and its Q5 to Q7 answers.
2. **Establish the boundary.** Add the no-op default, settings, exporter and
   limits, with the lookup and GitHub instruments.
3. **Cover both processes.** Add subprocess, collector, journal, HTTP and event
   stream instruments.
4. **Cover Studio.** Add its two instruments after pull request #108 merges.
5. **Make it useful.** Add the dashboard, Compose example and operator guide.

After phase 3, compare the older in-process counts with the new metrics. Remove
only those that no test or operator still needs. To roll back at any phase,
unset the endpoint.

## Alternatives considered

### Option A: OpenTelemetry pushed to a local collector (proposed)

Both processes use one standard format, and neither needs a new listener. The
operator must run a receiver, and the project maintains a small exporter.

### Option B: Prometheus endpoint

`serve` could add a `/metrics` route. `collect` has no HTTP server, so it would
need a listener, a port and a security review, or would have to pass counts
through the database. This is simpler for `serve` alone, but `collect` does
most of the work worth measuring.

### Option C: More in-process counters and log records

This needs no dependency, but provides no history, percentiles or graphs. It is
the present approach, and its limits prompted this RFC.

### Option D: OpenTelemetry automatic instrumentation

This gives broad coverage with little code. However, third-party packages would
then choose the names and attributes, which could include URLs. Ishiban's label
rules would have to follow every upgrade.

| Topic                       | Option A      | Option B           | Option C | Option D      |
| --------------------------- | ------------- | ------------------ | -------- | ------------- |
| Covers `collect`            | Yes           | Needs new listener | Yes      | Partly        |
| History and percentiles     | Yes           | Yes                | No       | Yes           |
| Ishiban controls all labels | Yes           | Yes                | Yes      | No            |
| Base dependencies added     | None          | None, if optional  | None     | Several       |
| Operator must run           | OTLP receiver | Prometheus scraper | Nothing  | OTLP receiver |

_Table 3: Comparison of options._

## Known risks

- Metrics show when, and how heavily, the operator is working, even without
  identities. This is why export is opt-in and limited to loopback.
- Any program that can listen on the chosen loopback port can receive the data.
- OpenTelemetry releases often. The packages need a tested version range, and
  the exporter must stay on public interfaces.
- A percentile from a histogram is an estimate between two boundaries.

## Open questions

1. Is a local dashboard useful enough to justify running a receiver? If not,
   Option C remains the honest choice.
2. Should two copies of one command on a host be supported? They would share a
   `service.name` and their series would collide. A random
   `service.instance.id` for each start fixes that, but creates new series at
   every restart. This RFC recommends leaving it out while Ishiban remains a
   single-workspace application.
3. Should the remaining GitHub request quota be a gauge? Each installation has
   its own quota and an installation label is forbidden, so only the lowest
   value could be reported. This RFC leaves it out.
4. Is 15 days the right retention period for the example?

## Recommendation

Adopt Option A. It answers the deferred questions for both processes, keeps
control of every label inside Ishiban, and leaves the default installation
unchanged. Start with phases 1 and 2, then use the lookup and GitHub data to
confirm that the remaining instruments are worth adding.

[adr-0011]: ../adrs/adr-0011-bounded-observability-for-lookups-and-recency.md
[issue-113]: https://github.com/leynos/ishiban/issues/113
[otel-http]: https://opentelemetry.io/docs/specs/semconv/http/http-metrics/
[otel-metrics]: https://opentelemetry.io/docs/concepts/signals/metrics/
[otel-naming]: https://opentelemetry.io/docs/specs/semconv/general/naming/
[pr-108]: https://github.com/leynos/ishiban/pull/108
