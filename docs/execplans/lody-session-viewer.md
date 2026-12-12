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
a GET resource in `ishiban/api_routes.py` using the existing bounded Lody
process adapter and store projection. Add a page in `src/ui/`, using the shared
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

## Surprises & discoveries

The installed CLI offers visible history and no structured tool records.

## Decision log

Keep message evidence separate from the collector. Require explicit selection
to avoid reading private conversation text on navigation alone.

## Outcomes & retrospective

The missing route and navigation failed first. The completed branch passed 1112
Python tests and 274 Bun tests. A simulated revision change during a read
returned 409. Chromium showed two illustrative messages without horizontal
overflow at 390 pixels. The eight-entry worker cache deliberately leaves
persistent offline history for future work.

## Revision note

Recorded test evidence and the persistence boundary after implementation.
