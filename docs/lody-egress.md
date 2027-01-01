# Lody egress

This guide explains how to measure the traffic that Ishiban's Lody commands
cause, gives a baseline and states what the figures cannot show. Use it to
judge any change to polling, caching or admission.

Two records exist. Keep them separate:

- **Command counts** are always on. `GET /api/v1/lody-usage` and the
  `lody_usage` MCP tool report starts, results, deferrals and cache reuse for
  each operation.
- **Transferred bytes** are measured only on request, with
  `tools/measure_lody_egress.py`. Lody's output does not report traffic, so the
  live endpoint returns `transferredBytes: null`.

## What the tool measures

The tool starts one workload and loads a small probe into every Node process
that it creates. The probe reads the counters of each TCP socket.

| Property    | Value                                                         |
| ----------- | ------------------------------------------------------------- |
| Unit        | TCP payload bytes, including TLS records and handshakes       |
| Direction   | `received` is from the provider to this host; `sent` is to it |
| Scope       | Only processes that the workload started                      |
| Window      | From process start until exit, including any time to stop     |
| Attribution | Operation name and destination class                          |
| Destination | `streams`, `lody`, `loopback`, `local` or `other`             |
| Excluded    | IP and TCP headers, retransmissions, DNS and the Lody daemon  |

The report holds no hosts, arguments, identifiers, credentials, transcripts or
command output. Tests cover this. It does repeat `--label`, so choose a value
that is safe to publish.

A known transfer through a counting relay matched exactly: 503,789 bytes
received and 1,886 sent, in two runs.

## Measuring a workload

1. Note the Lody version, the Ishiban commit and whether another collector is
   running for the workspace.
2. Read `cooldown` in the shared budget file, whose location is in the
   [developers' guide](developers-guide.md). A time in the future means that
   live reads are deferred, which changes the workload.
3. Run one workload at a time from the repository root:

   ```shell
   .venv/bin/python tools/measure_lody_egress.py \
     --label observer --seconds 45 -- \
     lody session observe --workspace WORKSPACE --all --jsonl --follow
   ```

4. Leave at least 10 seconds between workloads, as the shared budget would.
5. Compare the same workload before and after a change, at least twice each.
   Report the range. One pair of runs proves little.

To measure Ishiban itself, give `ishiban collect` or `ishiban serve` and a
temporary state directory. For `serve`, make the browser or API requests while
it runs. These workloads use the real budget, so they can defer live reads.

## Baseline

Taken on 31 December 2026 with Lody 0.126.0, on one workspace with about 3,300
sessions. The Ishiban commit was `b90fdebb1` unless a row says otherwise. Each
row is one run. Lody kept its usual local cache throughout.

| Workload                               | Seconds | Streams received | Streams sent | Lody received |
| -------------------------------------- | ------- | ---------------- | ------------ | ------------- |
| Observer only, first attachment        | 45      | 29,758,421       | 88,828       | 16,301        |
| Observer only, attached again          | 45      | 14,549,897       | 121,820      | 16,295        |
| `session list`, online                 | 8       | 30,777           | 14,339       | 16,308        |
| `session list`, offline                | 2       | 0                | 0            | 5,168         |
| `session status`                       | 17      | 406,573          | 35,173       | 22,344        |
| `session show`                         | 16      | 88,249           | 25,787       | 22,320        |
| `session history`, explicitly selected | 11      | 60,180           | 22,296       | 17,832        |
| `machine list`                         | 12      | 245,992          | 27,500       | 21,885        |
| `agent-config list`                    | 10      | 40,433           | 19,451       | 21,889        |
| `agent-role list`                      | 9       | 38,714           | 17,699       | 21,334        |
| `project list`                         | 11      | 46,083           | 21,145       | 30,725        |
| `ishiban collect`, empty journal       | 60      | 71,722           | 25,583       | 32,604        |
| `ishiban collect`, existing journal    | 60      | 5,656,464        | 82,136       | 16,306        |
| Studio choices, `b90fdebb1`            | 75      | unknown          | unknown      | unknown       |
| Studio choices, with #209              | 75      | 146,494          | 65,698       | 81,445        |

Studio at `b90fdebb1` returned errors and never completed a refresh. Its first
command was cancelled when the budget deferred the other four, so the probe had
nothing to report. With #209, four of the five components finished in the
window.

One longer observer run shows that the 45-second rows are not complete
attachments:

| Seconds since start | Streams received | Connections |
| ------------------- | ---------------- | ----------- |
| 30                  | 1,127,235        | 14          |
| 60                  | 12,686,248       | 22          |
| 90                  | 29,786,743       | 32          |
| 120                 | 42,389,481       | 36          |
| 150                 | 62,192,932       | 50          |
| 180                 | 74,416,148       | 56          |
| 240                 | 87,159,698       | 71          |

The total was still rising when the run ended, so the cost of a complete
attachment and of a quiet, attached observer are both unknown.

## What the baseline shows

- Attaching the observer costs far more than any other operation. In 240
  seconds it received as much as about 1,850 online session lists. A second
  observer or an avoidable restart is the most expensive thing to prevent.
- The 45-second rows vary by a factor of two. They cannot show whether a second
  attachment is cheaper than the first.
- A session list prints about 4.8 MB but transfers about 47 kB. Output size is
  not a measure of traffic.
- A read costs between about 0.05 and 0.5 MB. The same `machine list` received
  245,992 bytes in one run and 49,248 in another, so a fixed cost for each
  operation is only an estimate.

These runs do not explain earlier quota exhaustion. They show what these
commands moved in these windows, and nothing about other clients or past use.

## How the optional allowance uses these figures

The collector charges each optional start an estimate in kilobytes received.
When the command ends, it replaces the estimate with the kernel's own count.
The estimate remains only if the measurement fails, or outside Linux:

| Operation         | Estimate | Basis                                     |
| ----------------- | -------- | ----------------------------------------- |
| `session.observe` | 170      | Average of 126 checks, 169 kB             |
| `session.status`  | 85       | Average of 112 checks, 81 kB              |
| `session.show`    | 115      | One run, 88,249 + 22,320 bytes            |
| `session.history` | 80       | One run, 60,180 + 17,832 bytes            |
| `schedule.list`   | 50       | Two runs, 49 kB each                      |
| `automation.list` | 10       | Two runs, 9 kB each                       |
| Others            | 100      | Not measured; near other small list reads |

The estimates describe checks of sessions that Lody has already stored. Some
other checks are far larger. One `session observe` received 20,525,011 bytes
and printed 495. Neither the size of the answer nor the time taken shows this,
so only a measurement can.

### How accurate the measurement is

The collector does not load the probe, because a fault inside Lody could break
the command. It reads the kernel's counters from outside, and the probe served
as the reference. In eight live checks, every charge was within one kilobyte of
the probe, which is the rounding:

| Check             | Probe, bytes | Charged, kB |
| ----------------- | ------------ | ----------- |
| `session observe` | 7,476,421    | 7,477       |
| `session observe` | 1,434,330    | 1,435       |
| `session observe` | 1,150,044    | 1,151       |
| `session observe` | 380,813      | 381         |
| `session observe` | 72,860       | 73          |
| `session status`  | 84,361       | 85          |
| `session status`  | 72,978       | 73          |
| `session status`  | 66,996       | 68          |

A connection that opens and closes between two looks, 100 milliseconds apart,
would be missed. None was in these runs. Loopback traffic is left out.

### What the limit does

The default is 10,000 kB in any hour, or about 118 typical status checks.
Ten-second spacing alone permits 360. One start may pass the limit, because its
size is unknown until it ends. Later checks then wait.

Four live runs took 65 minutes each, with a silent stand-in for the observer.
Run 2 used an earlier version, 25,000 kB of fixed charges. Run 4 used this
limit:

| Received          | Without, run 1 | Earlier, run 2 | Without, run 3 | With, run 4 |
| ----------------- | -------------- | -------------- | -------------- | ----------- |
| `session observe` | 106.7 MB       | 12.8 MB        | 8.4 MB         | 8.7 MB      |
| `session status`  | 7.1 MB         | 3.7 MB         | 5.3 MB         | 1.9 MB      |
| Lists             | 0.15 MB        | 0.10 MB        | 0.15 MB        | 0.10 MB     |

Run 1 probably filled Lody's local store, so it is not comparable. In run 4 the
limit was reached after 37 minutes, and no check started in the next 26. Run 3
started 40 checks in the same period. Run 4 received 10.7 MB in total and run 3
13.9 MB. Checks vary so much in size that one run of each does not establish
how much the limit saves. It caps an hour, and does not make any check smaller.

That version of the limit also delayed the automation and schedule lists. In
run 3 each started once, after 51 and 57 minutes. In run 4 both were next in
turn when the run ended, and neither had started. Both lists now take the next
slot when they are due, and a used-up limit does not hold them back.

Raise the limit if quiet sessions stay out of date for too long and the
provider's quota allows it. Lower it after refusals that continue when the
observer is attached and nothing else is running.

## What remains unknown

| Question                                | Status                                                    |
| --------------------------------------- | --------------------------------------------------------- |
| A complete attachment, and quiet uptime | Unknown. Traffic had not settled after 240 seconds        |
| Billable bytes                          | Unknown. The provider's own accounting is not available   |
| Bytes from the Lody daemon and apps     | Not counted. They share the account but not the workload  |
| Useful and duplicate payload            | Unknown. TLS totals cannot separate them                  |
| Room opens, retries and catch-up        | Unknown. The observer does them inside one process        |
| A machine with no Lody cache            | Not measured. It needs a separate sign-in                 |
| A workspace with heavy agent activity   | Not controlled. Activity during the runs was not recorded |
| Traffic of a child that was killed      | Can miss the last 250 milliseconds                        |

Better answers need changes in Lody. Its code already defines a synchronization
trace with received, useful and duplicate byte counts for each room, but this
version wrote no such log. The useful requests are:

- totals of received, useful and duplicate bytes on `session observe` as a
  periodic diagnostic;
- the same totals in the JSON envelope of each one-shot command; and
- a count of room opens, retries and refusals inside the observer.

Until then, treat command counts as a guide to frequency and this baseline as a
guide to relative cost.
