# Architectural decision record (ADR) 0017: Collect linked roadmaps in advance

## Status

Accepted on 2026-12-15. The collector exports linked roadmaps in the background
and shares them with the API through the Studio cache. The API still checks
access on each read, and reads a roadmap itself when no recent copy exists.

## Date

2026-12-15.

## Context and problem statement

A workspace can link many repositories. Opening Roadmap → Prompt used to start
the first default-branch check and Mapsplice export for each repository. The
server's private copy could hide a document replaced by another process. The
local service runs on loopback and has no public webhook receiver.

## Decision

Run one serial roadmap task alongside the observation loop. The collector
discovers linked repositories through the Studio catalogue and admits those
with confirmed GitHub App access. It revalidates each new repository
immediately and checks repository events after a five-minute pause between
passes. Conditional reads reuse the last acknowledged entity tag. A new push
prompts a default-branch check. An event is a hint, so a feature branch or a
stale event cannot select the revision to export. The worker uses one bounded
events page and checks the head again after fifteen minutes even if events are
unavailable. A restart resets the in-memory checkpoints.

If a check finds that the cache file is damaged, the worker rebuilds it. The
new file has no access evidence and no documents, so the worker discovers the
repositories again before it publishes them. Discovery can also find the damage
and rebuild the file itself, and the worker then forgets its checkpoints in the
same way. It makes this second attempt once in a pass. If the new file is
damaged too, the next pass publishes every roadmap again. A lock does not
discard the cache.

Discovery returns typed evidence rather than the API's response. It separates
confirmed access, confirmed refusals and names that no current read vouches
for. It also reports whether the whole result is authoritative, degraded or
unavailable. Only a successful membership read that omits a repository, or a
current refusal from GitHub, drops its checkpoint. During an outage the worker
skips unverified repositories and keeps their validators, pushes and deadlines,
so recovery does not export every document again. HTTP status mapping stays in
the API.

`cli.collect_workspace` starts the worker once, after it has saved the
workspace identity and opened the store. The worker surrounds the supervisor
run, so an observer reconnect neither restarts nor duplicates it. It is reaped
before the store and the GitHub client close. It borrows the client that serves
the collector's pull-request lookups, and never closes it. `--no-github`
disables both those lookups and roadmap collection.

The application owns two policies. Collection decides when a repository needs a
check. Resolution decides whether to reuse, render or retire a document. Both
depend on ports that accept domain values. The collector supplies time,
installation transport, serial scheduling and cancellation. GitHub supplies the
verified head and blobs, Mapsplice renders Markdown, and SQLite stores the
publication separately from the observation journal.

The API verifies workspace access on each read. For fifteen minutes it can use
a shared publication made by the same exporter, including a confirmed absence.
An explicit refresh, a cache miss or a changed binary still permits a
synchronous check. This preserves standalone server operation while the
collector is stopped or a first pass is incomplete.

## Consequences

The collector and server need the same cache directory and compatible exporter
binaries. The additional REST reads are bounded to one page per repository per
event pass. Neither process opens a new listener. A missed push can delay a
change until the next periodic check. A page already open keeps its draft until
the next read. Checks overlap across processes, so the cache rejects older
checks that finish after a newer publication. A check whose export fails
temporarily deletes the previous publication, so the next page read makes its
own check instead of showing the older document. The shared publication can
contain private Markdown. A GitHub App change or lost access therefore deletes
the private rows of every revision.
