# RFC 0001: Prometheus metrics

## Preamble

- **RFC number:** 0001
- **Status:** Proposed
- **Created:** 2026-12-23
- **Revised:** 2026-12-24, after a survey of related projects

## Summary

Ishiban can say that a read failed, but not how long reads take, how often a
cache helps, or how close it runs to its limits. This RFC proposes a small,
opt-in set of [Prometheus][prometheus] metrics to answer those questions.

Metrics are off by default. When enabled, `ishiban collect` and `ishiban serve`
each serve `GET /metrics` on their own loopback address, and a Prometheus
server reads them. Every label comes from a fixed list, and no identity, path
or payload is recorded.

The first draft proposed pushing OpenTelemetry metrics. A
[survey](#survey-of-related-projects) found that the related projects already
converge on Prometheus, so this revision follows them.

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

Ishiban is also expected to show host monitoring in a pane of its own, perhaps
for several hosts. Its own metrics should therefore use the format, names and
labels that the pane will read from other services.

## Survey of related projects

The survey covered the default branches of 270 local checkouts, plus a search
of the same owner's repositories on GitHub, on 2026-12-24. It looked for
metrics libraries, exporters and recorded decisions. Third-party projects were
excluded.

| Project                      | Metrics format       | How it is read                                  | State       |
| ---------------------------- | -------------------- | ----------------------------------------------- | ----------- |
| [comenq][comenq]             | Prometheus           | Own listener on loopback                        | Implemented |
| [fingermouse][fingermouse]   | Prometheus           | Own listener, opt-in address                    | Implemented |
| [episodic][episodic]         | Prometheus           | Separate application for a private listener     | Implemented |
| [wildside][wildside]         | Prometheus           | Route on the main server, guarded at the edge   | Implemented |
| [rust-cleanup][rust-cleanup] | StatsD to Prometheus | `statsd_exporter`, because each run is one-shot | Implemented |
| [buildlimits][buildlimits]   | Journal fields       | Local report command                            | Implemented |
| [lading][lading]             | One log line         | Log output, because each run is one-shot        | Implemented |
| [vtcode][vtcode]             | OpenTelemetry        | OTLP push                                       | Proposed    |

_Table 1: How related projects publish metrics._

Libraries that use the Rust `metrics` facade, such as `wireframe`, leave the
choice of exporter to the application. Its operator example uses Prometheus.
[Cuprum][cuprum], which Ishiban already uses, ships a metrics adapter with
Prometheus-style names.

No surveyed project implements metrics export over the OpenTelemetry Protocol
(OTLP). Two considered it and declined: rust-cleanup because of its
dependencies and the extra collector, and buildlimits, for traces, because
there was no collector to receive them. episodic uses OpenTelemetry for traces
but Prometheus for metrics.

The implemented Prometheus services are not uniform. For example, fingermouse
separates name parts with dots, and two wildside metrics have no application
prefix. This RFC adopts the most common choices:

- a long-running process serves `/metrics` itself, usually from a listener
  separate from its other traffic;
- names are `<application>_<thing>_<unit>`, with `_total` for counters and
  seconds for durations;
- results usually go in an `outcome` label with a fixed set of values; and
- labels have few values and exclude paths, request content and credentials.

## Current state

- `ishiban/diagnostics.py` owns fixed-label, saturating read-outcome counts for
  each process.
- `ishiban/github_app_diagnostics.py` times each GitHub batch and logs a fixed
  outcome.
- `ishiban/github_app_http.py` reads `x-ratelimit-remaining` and
  `x-ratelimit-reset` from each response. The reset value stays as text, and
  the remaining count is used only when GitHub refuses a request.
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
  - Match the metrics conventions of the related projects.
  - Keep every label fixed, private data out, and memory bounded.
  - Cost almost nothing when disabled, and never slow or fail a read when
    enabled.
- Non-goals:
  - Add traces, spans or log export.
  - Run, configure or store data for a Prometheus server.
  - Replace the warnings in ADR 0011 or the collector health record.
  - Identify which session, repository or pull request was slow.
  - Record browser metrics.
  - Design the host monitoring pane. [A later section](#host-monitoring-pane)
    records only what this proposal must not prevent.

## Proposed design

### Overview

Each process owns one metrics registry and one small HTTP listener.

For screen readers: the following diagram shows `collect` and `serve` each
recording into a registry with its own loopback listener. A Prometheus server
on the same host reads both. A later monitoring pane in `serve` would query
Prometheus.

```mermaid
flowchart LR
    subgraph host["One host"]
        subgraph collect["ishiban collect"]
            CP["Collector passes"] --> CM["Registry and /metrics"]
        end
        subgraph serve["ishiban serve"]
            SR["Reads, HTTP and Studio"] --> SM["Registry and /metrics"]
            PANE["Monitoring pane (later)"]
        end
        OTHER["Other services"]
        PROM["Prometheus"]
        PROM -->|"reads"| CM
        PROM -->|"reads"| SM
        PROM -->|"reads"| OTHER
        PANE -.->|"queries"| PROM
    end
```

_Figure 1: Prometheus reads each process; the pane would query Prometheus._

### Metrics boundary

A new module, `ishiban/metrics.py`, is the only place that names metrics and
labels. Callers use typed methods and enumerations, never free-form strings:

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

Domain and policy modules do not import a metrics library. Adapters receive the
narrow protocol that they need, and the default implementation does nothing.
`ishiban/metrics_prometheus.py` builds the real implementation, and only the
CLI composition roots import it. The architecture check enforces both rules.

Existing timing helpers, such as `measured_batch`, record the metric beside the
log record. Each measurement therefore has one owner and one clock.

### Metrics

The _Limit_ column is the largest number of series, including the extra series
that a histogram or summary needs.

| Metric                                             | Type      | Labels                         | Limit | Answers                 |
| -------------------------------------------------- | --------- | ------------------------------ | ----- | ----------------------- |
| `ishiban_lookup_reads_total`                       | Counter   | `reader` (4), `result` (5)     | 20    | Q6, refused reads       |
| `ishiban_lookup_evictions_total`                   | Counter   | `reader` (4), `reason` (2)     | 8     | Q6                      |
| `ishiban_lookup_loads_total`                       | Counter   | `reader` (4), `outcome` (6)    | 24    | Failing sources         |
| `ishiban_lookup_load_duration_seconds`             | Histogram | `reader` (4)                   | 36    | Q5                      |
| `ishiban_lookup_pending`                           | Gauge     | `reader` (4)                   | 4     | Q7                      |
| `ishiban_commands_total`                           | Counter   | `command` (5), `outcome` (6)   | 30    | Failing commands        |
| `ishiban_command_duration_seconds`                 | Summary   | `command` (5)                  | 10    | Q5                      |
| `ishiban_github_batches_total`                     | Counter   | `outcome` (10)                 | 10    | GitHub refusals         |
| `ishiban_github_batch_duration_seconds`            | Histogram | None                           | 9     | Q5                      |
| `ishiban_github_token_retries_total`               | Counter   | `outcome` (9)                  | 9     | GitHub sign-in problems |
| `ishiban_github_quota_remaining`                   | Gauge     | `resource` (1)                 | 1     | Quota headroom          |
| `ishiban_github_quota_reset_timestamp_seconds`     | Gauge     | `resource` (1)                 | 1     | Quota headroom          |
| `ishiban_collector_passes_total`                   | Counter   | `pass` (4), `outcome` (4)      | 16    | Failing collection      |
| `ishiban_collector_pass_duration_seconds`          | Summary   | `pass` (4)                     | 8     | Slow collection         |
| `ishiban_collector_last_success_timestamp_seconds` | Gauge     | `pass` (4)                     | 4     | Freshness               |
| `ishiban_journal_events_total`                     | Counter   | `result` (2)                   | 2     | Journal activity        |
| `ishiban_http_requests_total`                      | Counter   | `area` (5), `status` (4)       | 20    | Failing API requests    |
| `ishiban_http_request_duration_seconds`            | Histogram | `area` (5)                     | 45    | Slow API requests       |
| `ishiban_sse_connections`                          | Gauge     | None                           | 1     | Q7                      |
| `ishiban_sse_resets_total`                         | Counter   | None                           | 1     | Slow browser clients    |
| `ishiban_studio_reads_total`                       | Counter   | `resource` (5), `result` (5)   | 25    | Studio cache value      |
| `ishiban_studio_refreshes_total`                   | Counter   | `resource` (5), `outcome` (10) | 50    | Failing sources         |
| `ishiban_studio_refresh_duration_seconds`          | Summary   | `resource` (5)                 | 10    | Slow sources            |

_Table 2: Proposed metrics._

The first twelve rows apply to both processes, the next four to `collect`, and
the last seven to `serve`. The Studio rows depend on
[pull request #108][pr-108].

Label values are:

- `reader`: `activity`, `session_show`, `agent_config` or `default_branch`.
- `command`: `activity`, `show`, `catalogue`, `status` or `background`. The
  long-lived observer stream is excluded, because its duration is its uptime.
- `outcome`: `ok`, `cancelled`, `error`, and those ADR 0011 categories that the
  owning boundary can produce. `cancelled` is a separate result and never
  counts as a failure.
- `pass`: `reconcile`, `enrichment`, `background` or `stale_active`.
- `area`: `board`, `session`, `roadmap`, `studio` or `other`. It comes from the
  matched route, never the requested path. Streaming routes are excluded.
- `status`: `2xx`, `3xx`, `4xx` or `5xx`.
- `resource`: on the Studio metrics, the five Studio resource kinds, such as
  `github_issues_list`. On the quota gauges, the GitHub quota resource, which is
  `graphql` at present.
- Studio `result`: `cached`, `refreshed`, `revalidated`, `stale` or `deferred`.
  `deferred` means that a retry delay held back the read.

Durations carry no `outcome` label, because each value would multiply a
histogram's series by nine. The counters report outcomes instead. Summaries
give only an average, which is enough where the volume is low.

Lookup and command durations differ deliberately. A lookup load includes its
wait for a concurrency slot; a command duration does not. A large gap between
them therefore points to queueing in Ishiban, not a slow command.

Histograms share six boundaries, in seconds: 0.1, 0.5, 1, 5, 20 and 45. The
last two match existing deadlines.

### GitHub quota

Two gauges show the GitHub request quota that remains. They use only the
response headers that the GitHub transport already receives, so Ishiban makes
no request of its own to learn the quota.

- `ishiban_github_quota_remaining` is the lowest remaining count across the
  installations that this process has heard from in their current windows.
- `ishiban_github_quota_reset_timestamp_seconds` is the Unix time at which the
  window of that same installation resets.

Each installation has its own quota, so the transport keeps one reading for
each installation. A reading holds the remaining count, the reset time and the
installation that sent them. The implementation selects the reading with the
lowest remaining count in one step and takes both gauge values from it, so the
reset time always belongs to the installation whose count is reported. A tie
goes to the earlier reset time.

A reading stops counting once its window has reset. It is replaced only when
that installation sends a newer response. When no reading counts, both series
are absent together. An absent series means that Ishiban has no information. It
must not be zero, because zero would mean that the quota is exhausted.

A window can reset without any event, so the value is judged when Prometheus
reads it, not when the response arrives. This is the one gauge that does not
follow the rule that gauges are set when their value changes. The stored
reading is immutable and replaced as a whole, so the render thread reads it
without waiting on the event loop.

The `resource` label is a closed set. At this base it has one value, `graphql`.
Every production GitHub call is a GraphQL batch. `collect` passes
`read_pr_batch` to its collector in `ishiban/cli.py`, and `serve` reaches it
through `ishiban/github_app_lookup.py`. REST calls exist only in `get_rest`,
which no production code calls, so `core` is not in the set. A later REST
caller must add its resource to this set, and to the budget, in the same commit.

The current code does not supply everything that this design needs, so the
implementation must capture three things:

- The reset header is kept as text. The implementation parses it as a whole
  Unix time, and a value that is not a whole number gives no reading.
- The header snapshot has no installation identity. The call site that resolves
  the installation stores that identity with each reading.
- The response does not name the resource. The GraphQL call site supplies the
  fixed `graphql` label.

The gauges have three limits:

- They cannot say which installation is low. Ishiban must not add an
  installation, owner or repository label to find out.
- `collect` and `serve` share one quota, but each reports only what it last
  saw, so the two values may differ. A reader should take the minimum of the
  two.
- They show headroom, not refusals. To count refusals, use
  `ishiban_github_batches_total` with `outcome="rate_limited"`, and the existing
  `rate_limited` log event.

### Series budget

Table 2 allows 192 series in `collect` and 314 in `serve`, 506 in total. The
twelve shared rows contribute 162 series to each process, `collect` adds 30 and
`serve` adds 152. A local Prometheus server is likely to have a budget for the
whole host, so Ishiban must stay a small part of it. The first draft of this
RFC would have needed about 4,300 series in Prometheus. Adding a metric or
label value requires a change to this budget in the same commit.

Two layers enforce it:

1. Enumerations make an unknown label a type error.
2. A test records every permitted combination, renders the registry and compares
   the number of series with Table 2.

The registry holds only these metrics. The library's default process, platform
and garbage-collection metrics are not registered, and its `_created` series,
which would add one series for every counter and histogram, are switched off.

### Listener

Both processes serve metrics from a listener of their own. `serve` does not add
a route to its main application. If the board is ever published through a
proxy, a shared route would be published with it; wildside needed a separate
guard for exactly that reason.

The [official Python client][client] renders the text. Its bundled server is
unsuitable as it stands. In version 0.27.0, it listens on every interface
unless told otherwise, answers on any path, and accepts any `Host` header. The
last point would let a hostile web page read the metrics through DNS rebinding.
Ishiban's listener therefore:

- accepts only a literal loopback address, such as `127.0.0.1:9110`. It refuses
  host names, including `localhost`, because they can resolve elsewhere;
- answers only `GET` and `HEAD` on `/metrics`, and returns 404 for other paths;
- refuses a request whose `Host` header is not its own address;
- limits the number of connections and how long each may take; and
- logs one fixed warning if it fails, without exception text.

### Configuration

| Setting                                        | Default     | Meaning                                       |
| ---------------------------------------------- | ----------- | --------------------------------------------- |
| `--metrics-listen` or `ISHIBAN_METRICS_LISTEN` | Unset (off) | Loopback address and port to serve `/metrics` |

_Table 3: Proposed setting for both commands._

The name matches fingermouse. Each command needs its own port. An invalid
address, a port already in use, or a missing optional package stops the command
at startup with a clear message.

### Hosts and copies

Ishiban adds no label for the host, the process or its version. Prometheus
already labels every target with `job` and `instance`, and its operator can add
a `host` label. The same metrics therefore work unchanged on one host or many,
and two copies of a command on one host stay distinct because their ports
differ.

A loopback listener cannot be read from another host. With several hosts, a
Prometheus server or agent on each one would read the local services and
forward or expose the results. That transport is the monitoring system's
decision and its security boundary, not Ishiban's.

### Runtime behaviour

- Recording only updates memory. In a rough local check on Python 3.14, a
  counter took about 0.5 microseconds and a histogram about 1.1. Phase 2 must
  confirm this in a benchmark.
- Rendering happens only when Prometheus asks. It reads values already in
  memory, and never uses SQLite, a subprocess or the network.
- Gauges are set when their value changes. Callbacks are not used, because they
  could read state owned by the event loop from another thread.
- Shutdown closes the listener within 5 seconds.
- A recording or rendering error never changes the result of a read.

### Dependencies

`prometheus-client` forms an optional extra, `ishiban[metrics]`. It has no
required dependencies and declares support for Python 3.14. The base
installation gains nothing.

### Retention and dashboards

Ishiban stores no metrics, and values reset when a process restarts. The
Prometheus operator chooses how long to keep them. Ishiban supplies one Grafana
dashboard file and a short operator guide with an example scrape configuration
and an explanation of each panel. It does not supply a monitoring stack.

## Host monitoring pane

A later proposal may add a pane to Ishiban that shows the health of one or more
hosts. Ishiban would then have two separate roles:

- As a **source**, it publishes the metrics in this RFC, like any other service.
- As a **viewer**, it would read Prometheus and any health checker through a
  read-only adapter, like any other client.

Keeping the roles apart has these consequences:

- The pane should show Ishiban's own metrics by asking Prometheus, not by
  reading its own registry. Every service then takes the same path.
- Collection, storage and alerts must not depend on Ishiban. If Ishiban stops,
  monitoring must continue and be able to report it.
- The adapter should offer a fixed set of queries, not a general query proxy.
- Host should be part of the pane's data model from the start, even with one
  host.

The pane needs its own RFC, because it would read data about the whole host and
possibly contact other hosts. Nothing here depends on it.

## Requirements

### Functional requirements

- With no address set, Ishiban opens no metrics listener and does not import the
  metrics library.
- With an address set, each metric in Table 2 reports the event it names,
  exactly once, at the boundary that owns it.
- A slow, broken or absent Prometheus server has no effect on Ishiban.

### Technical requirements

- Names, keys and values come only from `ishiban/metrics.py`.
- Tests render the registry and cover success, each failure category,
  cancellation, shared reads and reads refused at capacity.
- Quota tests cover the lowest of several installations, a tie, a reading whose
  window has reset, a newer response that replaces a reading, a reset header
  that is not a whole number, and a response without headers. Both quota gauges
  must be absent together.
- Property tests confirm that arbitrary identities, paths and error text never
  reach the rendered text.
- Listener tests cover a foreign `Host` header, an unknown path, another method,
  a client that never finishes its request, and an address that is not loopback.
- A process test confirms the shutdown limit while a client holds a connection.
- The developer guide's diagnostic register lists each metric.

## Compatibility and migration

Existing warnings, health records, HTTP responses and stored data do not
change. Each phase is a separate pull request that can ship alone:

1. **Decide.** Record the accepted choices in an ADR that amends ADR 0011's
   deferral of metrics and its Q5 to Q7 answers.
2. **Establish the boundary.** Add the no-op default, setting, listener and
   limits, with the lookup and GitHub metrics, including the quota gauges.
3. **Cover both processes.** Add command, collector, journal, HTTP and event
   stream metrics.
4. **Cover Studio.** Add its three metrics after pull request #108 merges.
5. **Make it useful.** Add the dashboard and operator guide.

After phase 3, compare the older in-process counts with the new metrics. Remove
only those that no test or operator still needs. To roll back at any phase,
unset the address.

## Alternatives considered

### Option A: Prometheus listener in each process (proposed)

This matches the related projects, needs one small dependency and gives the
pane one format to read. Its cost is a new loopback listener in each process.

### Option B: OpenTelemetry pushed to a collector

This was the first draft. It needs no listener and suits traces well. However,
no related project publishes metrics this way, so the operator would have to
run a collector for Ishiban alone. It also needs more dependencies and an
exporter of our own. If traces are proposed later, OpenTelemetry remains the
likely choice, as it is in episodic.

### Option C: StatsD through an exporter

rust-cleanup uses this because its runs are too short to be read. Ishiban's
processes are long-lived, so an extra service would add nothing.

### Option D: More in-process counters and log records

This needs no dependency, but provides no history, percentiles or graphs. It is
the present approach, and its limits prompted this RFC.

| Topic                    | Option A | Option B       | Option C          | Option D |
| ------------------------ | -------- | -------------- | ----------------- | -------- |
| Matches related projects | Yes      | No             | For one-shot runs | Partly   |
| Covers `collect`         | Yes      | Yes            | Yes               | Yes      |
| History and percentiles  | Yes      | Yes            | Yes               | No       |
| New listener in Ishiban  | Yes      | No             | No                | No       |
| Extra service            | None     | OTLP collector | `statsd_exporter` | None     |
| Optional packages        | One      | Several        | None              | None     |

_Table 4: Comparison of options. All but Option D also need a metrics store._

## Known risks

- Metrics show when, and how heavily, the operator is working, even without
  identities. This is why the listener is opt-in and limited to loopback.
- Any program on the host can read a loopback listener.
- Values since the last read are lost when a process stops.
- A percentile from a histogram is an estimate between two boundaries.
- A shared Prometheus server may have too little room for 506 more series. Its
  operator should agree the figure before phase 3.

## Recommendation

Adopt Option A. It answers the deferred questions for both processes, follows
the convention that the related projects already share, and prepares for a
monitoring pane without depending on one. Start with phases 1 and 2, then use
the lookup and GitHub data to confirm that the remaining metrics are worth
adding.

[adr-0011]: ../adrs/adr-0011-bounded-observability-for-lookups-and-recency.md
[buildlimits]: https://github.com/leynos/buildlimits
[client]: https://github.com/prometheus/client_python
[comenq]: https://github.com/leynos/comenq/blob/main/crates/comenqd/src/metrics.rs
[cuprum]: https://github.com/leynos/cuprum/blob/main/cuprum/adapters/metrics_adapter.py
[episodic]: https://github.com/leynos/episodic/blob/main/docs/developers-guide.md#structured-orchestration-metrics
[fingermouse]: https://github.com/leynos/fingermouse/blob/main/src/telemetry.rs
[issue-113]: https://github.com/leynos/ishiban/issues/113
[lading]: https://github.com/leynos/lading/blob/main/lading/utils/metrics.py
[pr-108]: https://github.com/leynos/ishiban/pull/108
[prometheus]: https://prometheus.io/docs/concepts/metric_types/
[rust-cleanup]: https://github.com/leynos/rust-cleanup/blob/main/docs/adr-003-statsd-metrics-export.md
[vtcode]: https://github.com/leynos/vtcode/blob/main/docs/rfcs/rfc-0002-diapason-observability.md
[wildside]: https://github.com/leynos/wildside/blob/main/docs/adrs/adr-0006-public-metrics-ingress-guard.md
