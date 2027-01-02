# Architectural decision record (ADR) 0020: Index session events in the collector

## Status

Accepted on 2026-12-19.

## Context

The board needs current evidence without reading a workspace's history. The
event log needs searchable observations even when Lody is offline. The version
one observer does not report every user action or replay earlier turns.

## Decision

Run one indexer alongside collection, including during polling and reconnects.
`cli.collect_workspace` starts it with the open store, whether or not GitHub is
enabled, and reaps it before the store closes. Fold committed journal rows in
batches of 256. Commit the session evidence, event rows, full-text documents
and workspace checkpoint together in `observatory.sqlite3.log.sqlite3` beside
the journal. Resume immediately while behind, check again after one second when
current, and retry storage failures after ten seconds. A page reads only
committed index data. Initial backfill can therefore show partial results. The
journal remains authoritative.

Order observations by journal ID and a within-row ordinal. Read turn facts from
the row's projection, which has the same form for every source, and not from
its payload, which can hold opaque evidence. Retain a failed finish and its
error separately. First observation stands for creation, and a transition to
archived records an archive. A started turn supplies evidence of a send. A
change of known latest user message during the same running turn suggests
steering. These are observations, not a command audit. An unmatched finish
supplies no evidence of a send. Never fetch transcripts for the log.

Capture the configuration and user message identifiers privately from the
existing catalogue. Use the event's repository and configuration when known,
falling back to the session's latest indexed metadata for missing labels. Older
journal rows lack the new identifiers. Session titles, event kinds,
identifiers, known labels and bounded details form the searchable document.

Use the
[sqlitefts tokenizer adapter](https://github.com/hideaki-t/sqlite-fts-python)
to prepare Unicode terms for SQLite full-text search (FTS5) and literal
queries. Native callback registration crashed the development interpreter in an
isolated test. Pre-tokenization avoids passing a raw connection pointer across
the asynchronous driver boundary. TanStack Virtual windows the React list.
Effect validates each page before display.

## Consequences

The index consumes additional local disk space. Stop both processes before
removing a damaged index and its SQLite companion files. Restart collection to
rebuild from the journal. No board or browser request performs recovery. An
index failure is logged and retried, and never stops observation.

## Addendum 2026-12-24

Review found that a page request before the first index created the sidecar and
set its journal mode. The API now opens the sidecar read-only, so a request
cannot create or change it. `LogWriter` owns the collector's writes and
`LogReader` owns the API's reads, each with its own engine. The domain module
holds log entries and pages in its own terms. Only `event_log_api.py` names the
JSON fields, which are unchanged.

A damaged index now answers like a missing one, with HTTP 503. The domain
reports each change as facts, and `log_wording.py` words them. An entry that
inherits its session's repository or configuration keeps its search document in
step when that label changes. The decision above otherwise stands.

## Addendum 2026-12-25

SQLite splits each prepared document again. Its default categories dropped 21
letters that the Python tokenizer keeps, so a term made only of them was never
found. The table now ends a token only at a separator. The index records its
schema version, and the collector rebuilds one with another version from the
journal. The API logs when reads become unavailable and when they recover, once
each. An in-memory journal, which only tests use, shares one named in-memory
index between the writer and the reader.

## Addendum 2027-01-01

Each batch waited for a full disk synchronization. On a busy disk one commit
took from 5 milliseconds to 8.6 seconds, so a journal of 507,728 rows needed
about 50 minutes to index. The index works from the oldest row, so recent
events were missing all that time and the page did not say so.

The index can always be rebuilt, so its connection now uses SQLite's `NORMAL`
synchronization, which waits only at a checkpoint. A power cut can undo the
last batches, but each batch and its progress remain together, so the collector
repeats them. The journal keeps `FULL`. A batch holds 1,024 rows instead of
256. On the same busy disk the rate rose from about 170 to between 2,900 and
     4,400 rows a second.

A page also reports `isIndexing` while more than one batch is waiting. It
compares the checkpoint with the journal itself, so it is correct even when no
collector is running.
[Issue #196](https://github.com/leynos/ishiban/issues/196) holds the evidence.
