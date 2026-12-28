# Inspect Lody sessions without changing them

## Purpose and context

Operators need to inspect one real session without leaving Ishiban. Open
**Sessions**, search by repository, branch or title, and select a session to
see its visible messages alongside board evidence. Demo supplies a synthetic
conversation without contacting Lody.

## Conformance basis

Build on the Roadmap → Prompt branch. Follow
[Studio sources §2.4](../studio-remote-cache-design.md) and
[ADR 009](../adrs/adr-0009-enrichment-command-query-boundary.md). The board
snapshot is the existing list of current sessions. Its last event identifier is
a revision used to reject results for superseded observations.

## Constraints

Use the public read-only history command only for an explicitly selected
session in the active workspace. Never scrape transcripts, dispatch work, write
the journal, or persist message bodies in browser storage. Keep metadata and
workflow classification independent of message text.

## Tolerances (exception triggers)

Keep this layer under 25 files and 1400 added lines. Reject history over 4 MiB,
250 entries or 30 seconds, and limit simultaneous reads to two. If a provider
supplies no tool records, omit them under GAP-002. Continue unattended with the
metadata view if history is unavailable.

## Risks

Workspace changes and rapid selection can race slow reads. Bind requests to the
workspace, session and revision. Recheck the session after the command and
decode responses in the browser. Display provider text literally.

## Plan of work and recovery

Start with a failing Falcon test under `tests/` and a Bun navigation test. Wire
a GET resource in `ishiban/api.py` using the existing bounded Lody process
adapter and store projection. Add a page in `src/ui/`, using the shared
cancellable read hook and snapshot decoder. Update the release manifest and
users' guide. Revert this layer to remove the route and page.

## Verification plan

Use cmd-mox to assert exact arguments and foreign response rejection. Compare
journal snapshots before and after reads. Exercise selection, search and
message rendering in Demo. Run `make fmt`, `make check-fmt`, `make lint`,
`make build-web`, `make typecheck`, `make test`, `make audit`,
`make markdownlint`, and `make nixie` from the repository root, expecting zero
exits. Open `/studio/sessions` to verify the empty selection and search.

## Progress

- [x] 2026-12-12 01:28 UTC. Checked CLI help and the projection contract.
- [x] 2026-12-12 01:38 UTC. Verified the read boundary and page.
- [x] 2026-12-12. Bounded the history cache, expired it on a timer and joined
  retained turns by exact ID.
- [x] 2026-12-13. Reported ambiguous turn IDs, kept long ones and added
  Hypothesis tests for the read boundary.
- [x] 2026-12-14. Shared one header across every page.
- [x] 2026-12-20. Put the wait for a slot inside the read deadline and limited
  durations to integers that JavaScript can represent.
- [x] 2026-12-22. Routed each read through the session's registered owner.
- [x] 2026-12-23. Accepted replies without a total, reported storage failures
  as unavailable and added diagnostics, after review of pull request 112.
- [x] 2026-12-26. Served cached conversations without a provider slot, moved the
  turn and notice rules into `history-rules.ts`, and documented the duplication
  allowances.
- [x] 2026-12-28. Checked the selected revision after the generation lookup,
  isolated turn attribution from storage and tested permit isolation.

## Surprises & discoveries

The installed CLI offers visible history and no structured tool records.

Lody 0.122.0 reports `total` only for a session on the same machine. The first
version required it, so history for sessions on other machines failed.

## Decision log

Keep message evidence separate from the collector. Require explicit selection
to avoid reading private conversation text on navigation alone.

- 2026-12-13. Accept 1,583 added lines against the 1,400-line tolerance. The
  [design document](../studio-remote-cache-design.md) gives the reason under
  "Session viewer implementation boundary".
- 2026-12-13. Show no turn outcome for an ID that is ambiguous, unchecked or
  part of a lookup that exceeded its limits. A missing outcome is safer than
  one attached to the wrong message.
- 2026-12-22. Read history only through the session's registered owner. Never
  fall back to the default Lody reader, which could return another session with
  the same upstream ID.
- 2026-12-23. Keep `total` optional and use `hasMore` to report omitted
  messages. Never estimate a count.
- 2026-12-23. Separate the `forget` command from the `read` query, so a refresh
  is explicit.
- 2026-12-24. Move the tooltip facts out of `board-model.ts` into
  `task-tooltip-facts.ts`, because the board model had reached the 400-line
  limit. Record in the Skylos configuration the entry points that only the
  developers' guide had kept in use, because Skylos skips a document over
  300,000 bytes and the guide is now larger.
- 2026-12-26. Look for a cached reply before waiting for a slot, then check the
  selection and the cache again once a slot is held. The second check costs up
  to three short journal reads and prevents a provider read that is no longer
  needed.
- 2026-12-28. Retain the owner checks, bounded history cache and turn
  attribution with their tests in this layer despite both size overruns.
  Splitting off the checks would leave a viewer that could show another
  provider's messages or attach evidence to the wrong turn. Of the 6,168 lines
  added at `edcff731`, 3,225 were tests and 584 were documentation. This
  exception covers the delivered scope and its review corrections. The provider
  limits and explicit selection requirement still apply.

## Outcomes & retrospective

The missing route and navigation failed first. The first version passed 1112
Python tests and 274 Bun tests. After the review repairs of 2026-12-23,
`make test` passed 2296 Python tests and 568 Bun tests, and the
[hosted CI run](https://github.com/leynos/ishiban/actions/runs/51295351365) for
`d0ab1f86` reports the same counts. The earlier counts were recorded by the
author and have no linked run. A simulated revision change during a read
returned 409.

The [hosted lint and test job][viewer-tests] passed at `48ef583e` after the
cache and presentation changes. The diff against `1c7089b0` then spanned 89
files and 5,972 added lines, exceeding both original tolerances. The December
13 exception covered the earlier line count only. The subsequent confirmation
regression test reproduced a stale reply when the journal advanced during the
generation lookup. The final revision check rejects that reply.

At `edcff731` against `83ea9f76`, the comparison covered 90 files.
[CI](https://github.com/leynos/ishiban/actions/runs/52275670119) and
[Act validation](https://github.com/leynos/ishiban/actions/runs/52275670127)
passed. The local Python suite passed 2,646 tests and skipped 45. The isolation
test failed when history used the shared semaphore and passed with its own two
permits.

A manual Chromium check, recorded on 2026-12-12, showed two illustrative
messages without horizontal overflow at 390 pixels. It has not been repeated
since, and no screenshot was kept. The eight-entry worker cache deliberately
leaves persistent offline history for future work.

## Revision note

Recorded test evidence and the persistence boundary after implementation.

2026-12-23: Recorded the milestones completed since 2026-12-12, the exception
to the line tolerance, the owner-routing and turn-evidence decisions, and the
repairs from review. Corrected the module that mounts the route.

2026-12-24. Moved tooltip facts to `task-tooltip-facts.ts` and declared the
Skylos entry points explicitly when the developers' guide exceeded its
300,000-byte scan limit.

2026-12-26. Checked the cache before waiting for a provider slot and moved the
browser's presentation rules to `history-rules.ts`.

2026-12-28. Moved retained-turn attribution and limits to `history_facts.py`,
checked the revision after resolving the connection and verified that history
leaves all four shared permits available.

[viewer-tests]: https://github.com/leynos/ishiban/actions/runs/52121881040/job/161168405456
