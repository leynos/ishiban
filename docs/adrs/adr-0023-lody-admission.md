# Architectural decision record (ADR) 0023: Share the Lody read budget

## Status

Proposed on 2026-12-29. This changes the autonomous recency schedule in
[ADR 0015](adr-0015-collector-enrichment-and-sse.md).

## Context

The quiet poll queue in [#188](https://github.com/leynos/ishiban/pull/188)
paces targeted reads. Catalogue refreshes, schedule pages and history metadata
can still start outside that queue. At 64 candidates per minute, recency alone
could request 3,840 starts an hour before allowing for runtime. Journal writes
count successful changes. They cannot measure attempts or transferred bytes.
The stopped preview's six stale candidates were archived. That sample cannot
establish what consumed the quota.

[Lody 0.126.0](https://github.com/LodyAI/Lody/blob/c7f03e65c78f2a1f51e5a0eac622f34f4af6a764/apps/cli/src/commands/session.ts#L7109-L7116)
isolates room retries. Its JSON Lines command redirects console logging to
standard error. A room warning can arrive without any observation event. A
session show can synchronize documents and read history even when Ishiban needs
only the last timestamp. Local output caps protect memory only.

## Decision

Keep the existing priority queue. Apply a second, durable check immediately
before each online Lody command in the collector and server. The CLI binds a
shared local directory per user and workspace selector under the default XDG
state root, alongside the default journal directory. Use one stable selector
and state root on one host. An advisory file lock serializes decisions and an
atomic replacement publishes them. No lock spans a child process. A missing
file starts a budget. An unreadable file defers work. An abandoned start
reserves 90 seconds, longer than the longest bounded read. The observer
releases its start reservation on output and keeps following.

- Leave at least ten seconds between starts and after a bounded completion.
  No unused slots accumulate. Interactive demand also sets aside the next 30
  seconds for interactive work. A deferred caller receives unavailable.
- A workspace 429 or rate_limited error starts a five-minute minimum,
  doubling per strike with zero to 25% additional jitter and a two-hour cap.
  Valid longer Retry-After and reset hints win, including HTTP dates. Persist
  wall-clock deadlines across process restarts. After expiry, admit one probe.
  Space recovery reads by at least a minute. Five consecutive positive
  responses remove one strike. Observer uptime earns no credit.
- For a session warning, match only the bounded anchored retry action from
  the owned observer. Ignore arbitrary error detail. Block that room for at
  least five minutes and respect the rounded delay plus one second. Pause
  optional work for five minutes. Keep healthy rooms attached. A future typed
  upstream diagnostic should replace the compatibility parser.
- Timeouts, incomplete reads and ordinary negative responses defer the same
  operation and member for 60 seconds, doubling with the same jitter to one
  hour. No immediate retry loop runs. A recognized authentication or permission
  refusal disables new starts pending operator intervention. Limit the file to
  two MiB and 8,192 negative keys. Retain recent failures for at least a day
  beyond expiry when pruning. Exhaustion fails closed.
- Keep the observer and its metadata as the continuous source. Verify a
  complete online catalogue at most hourly after success. Between checks, allow
  one local-only scan every five minutes. Treat the cache as complete when it
  still has every session of the last verified catalogue, whatever else has
  changed. On a busy host an exact match almost never holds, which left
  catalogue facts an hour old. The cache is never older than the last online
  read, because that read updates it. Absence from a list never removes a
  session, so the check only detects a damaged or partial cache. Report a cache
  that lacks a verified session as unavailable and preserve earlier
  associations. The budget file keeps a short digest of each verified session
  ID. Offline reads during an observer refusal retain the existing partial-page
  rules.
- Retain automation and schedule results independently. A successful
  automation read waits 15 minutes. Only a typed schedule page with a valid
  continuation earns the ten-minute wait. The schedule adapter supplies
  `JsonReadOptions.validate_success` for that check. Admission classifies
  refusals first, then checks the page before it records freshness. Admit one
  page per scan step, preserving the catalogue-bound checkpoint and the
  existing complete-scan verification. A change of catalogue discards partial
  matches even when admission defers the next page. Reconnect can lose page
  progress but cannot reset the admission deadline.
- Charge each optional collector start an estimated number of kilobytes, then
  correct the charge to what the kernel counted for that command. Lody reports
  no traffic, and the size of its answer does not reflect it. Do not load code
  into Lody to measure it, because a fault there could break the command. Admit
  a start only while the last hour's total is below a limit. Each charge
  expires by itself, so the window has no boundary to burst at. The observer,
  the catalogue and interactive requests are exempt. One start may pass the
  limit, because a costly operation must not wait forever. When optional work
  is refused only by this limit, the operation that has waited longest starts
  first, and a quiet session keeps its place in the queue. Charge nothing for
  deferred or cached work, but keep the charge for a cancelled command, which
  can have moved data. If the clock moves back, date later charges at the new
  time. If it moves forward, charges expire early, while the spacing and
  cooldowns still apply. [Lody egress](../lody-egress.md) justifies the figures.
- Let the automation and schedule lists take the next slot when they are due.
  Each refresh asks for them once, and a refused request used to be forgotten
  while quiet-session checks took nearly every slot. A list that only the
  spacing or a running command delays claims the next slot for five seconds and
  renews that claim while it waits. Optional checks give way and keep their
  place. Interactive work, the observer and the catalogue do not give way. The
  two lists run in turn and share one wait of 40 seconds, because they precede
  the catalogue's publication. They do not wait for a cooldown, a failure delay
  or interactive demand. The hourly limit charges them but refuses them only at
  zero. Their own ten- and fifteen-minute intervals bound the excess. Give this
  priority to no larger or more frequent operation, which could starve the
  others.
- A deferred caller learns the earliest useful retry time. Studio's catalogue
  refresh waits for that time and keeps validated parts, because five starts
  can never be admitted together. See the
  [Studio cache design](../studio-remote-cache-design.md).
- The CLI collector has no visible-family witness. Start zero autonomous
  recency reads. Preserve explicit owner-routed reads, revision fences and
  cached results. A turn can change history without advancing catalogue message
  time. Keep the execution watermark. Metadata-only changes retain valid
  evidence, as tested in the collector unknown-fence suite.

## Consequences

Admission spaces observer starts but does not limit how many stay attached. A
separate [ownership lock](../developers-guide.md#observer-ownership) allows one
collector for each user, host, state root and canonical workspace.

The budget file contains admission counts by command class, room warning and
workspace refusal counts, deadlines, expiry times and opaque lookup keys. These
are proxies. A reservation can precede a failed launch. The CLI exposes no
trusted room-open, catch-up or network byte counters here. A separate tool can
[measure socket traffic](../lody-egress.md) for a chosen workload. Billable
Streams egress remains unmeasured. Internal Lody retries and work inside a
single command remain under Lody's control. Independent hosts and aliases do
not share the local file. Clock corrections can change real waiting time.

Family selection can remain provisional. In a busy workspace, low-priority
checks can be deferred indefinitely. Cached metadata can lag live changes.
Owner, removal and execution checks still apply. No refusal causes a switch of
provider, credentials or transport.
