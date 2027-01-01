# Preparing for Ishiban 0.2.0

This guide covers the pre-release ownership change from 0.1.0. It does not
announce a release or establish a supported downgrade path. This build applies
`0004_session_bindings`, `0005_source_replay` and `0006_source_health` before
advancing the journal schema head to `0007_settled_sessions`.

## Upgrade one workspace

- Close every Ishiban board tab before stopping the old build. An open tab can
  reconnect with an earlier browser bundle and misread the primary generation
  or miss update cues.
- Stop both `ishiban collect` and `ishiban serve`. Keep the state directory
  intact. Use the same absolute directory and workspace throughout.
- Configure the GitHub App before starting the new collector, or plan to pass
  `--no-github`. See [GitHub App access](#github-app-access).
- Install the new build. Start `ishiban collect` first. It migrates the
  database and records ownership for existing sessions and referenced parents
  without changing their public IDs.
- When collection starts successfully, start `ishiban serve` from the same
  build. It checks the schema. It cannot upgrade an older database.
- Open the board from the new server. If the browser restores a tab, reload it
  with the cache bypassed. Check that the primary generation agrees with the
  source health row after the first live update.
- Check a previously known session and its family on the board. An
  unavailable owner can leave activity, agent or recency data unavailable. The
  application keeps the recorded session with its original owner.

## GitHub App access

Pull-request lookups no longer use the `gh` command or its login. Ishiban reads
GitHub over HTTPS as the `ishiban-observatory` GitHub App.

`ishiban collect` looks up pull requests by default. At startup it checks the
`[github_app]` settings and requires a readable private key with `0600`
permissions. It exits with an explanation if either is missing or invalid.
Choose one remedy:

- Follow
  [Configure GitHub App access](users-guide.md#configure-github-app-access) to
  add the settings and the key.
- Pass `--no-github` to collect without GitHub lookups.

`ishiban serve` starts without App settings. Until they are added, the
inspector cannot look up pull-request titles.

## Board and inspector changes

Use **Provider** to filter the current view. Collection continues for every
source. Each source reports `online`, `connecting` or `offline`. **Connection**
shows whether the browser is connected to Ishiban. A provider can be offline
while the browser stays connected.

**Copy session ID** copies the public Ishiban identifier. Use it with
`lody session show <id>` only for the original Lody provider. A peer's public
identifier can differ from its upstream identifier.

Send `workspaceId` and `lastEventId` together for inspector reads and title
refreshes. Older clients can omit both. An incomplete or malformed pair returns
HTTP 400. A changed workspace or revision returns HTTP 409. Reload the board
and check the selection before retrying.

The board can now show a pull request that Lody did not list, which can move a
task out of Planning. The inspector says which branch it was inferred from. See
[pull requests inferred from a branch](users-guide.md#pull-requests-inferred-from-a-branch).

## Issue-to-Prompt Studio

Version 0.2.0 adds a page at `/studio/issues` that turns a linked GitHub issue
into an editable prompt and a Lody command. Studio copies text only. It never
starts a session or changes an issue. Follow
[Draft a prompt from GitHub issues](users-guide.md#draft-a-prompt-from-github-issues)
to use it.

Studio needs no migration. `ishiban serve` creates a disposable cache in
`$XDG_CACHE_HOME/ishiban` or `~/.cache/ishiban`. Pass
`--cache-directory <path>` to choose another directory. The cache can contain
private issue text, and removing it does not affect the journal or annotations.
Repository and issue reads need the GitHub App settings described in
[GitHub App access](#github-app-access).

## Switch between demo and live data

Open `/?demo=1` to start with synthetic data. The browser skips the live
snapshot and event stream. Switching to **Demo data** cancels pending inspector
lookups. A save already sent from the live board can still finish. Select
**Live** to load a fresh snapshot and start a new subscription. See
[Read the board](users-guide.md#read-the-board).

Only the live board saves density and presentation in a signed cookie. Demo
edits stay in that view. They disappear on reload and do not appear in a new
window. See
[Saved interface state](users-guide.md#saved-interface-state-and-unknown-activity).

## What migration 0005 preserves

Ishiban records existing events and skipped snapshots under the original
`lody-default` source. Existing event IDs and replay cursors remain valid. Each
additional source tracks its own progress, so two sources can report the same
stream and sequence without losing either observation. Clients continue to
resume from one workspace cursor.

## Respond to a conflict

If collection reports `operation=session_binding.reserve` with
`category=identity_conflict`, stop collection. Preserve the state directory.
Report the build, operation and category to the maintainer. Compare the
configured owner with the previous installation before restarting. Never delete
the journal or edit bindings to make an identifier available.

## Roadmap prompts

**Roadmap → Prompt** is a new page at `/studio/roadmap`. It turns a task or a
whole structured step from a linked roadmap into a prompt to copy. A task also
provides a command to copy. Neither action starts a session. Existing boards
and saved preferences are unaffected.

For a whole step, select its heading and choose **Draft full step prompt** in
the inspector. The preview includes completed and filtered tasks in source
order. If a saved template expects a single task, choose **Step overview**. The
Markdown outline still supports single-task prompts.

The page needs two things that earlier versions did not use:

- The GitHub App installation needs read access to repository contents. Without
  it, the page reports that the roadmap is unavailable.
- The structured view needs a `mapsplice` executable with version 2, 3 or 4 JSON
  export. Put the same one on the paths of `ishiban collect` and
  `ishiban serve`. Without one, the page shows a simpler numbered outline of
  the same Markdown.

Saved templates and project settings are Markdown files under
`~/.config/ishiban`, or the directory given by `--config-directory`. Back them
up with the rest of that directory. They can contain private instructions. The
cache of downloaded roadmaps is disposable and is rebuilt after the upgrade.

An empty **Reference documents** list now starts with the regular `.md`,
`.json` and `.html` files directly under `docs/` on the default branch. It skips
`contents.md`, `roadmap.md` and `*-roadmap.md`. A saved empty list no longer
means that every later draft has no documents: the next draft discovers files
again. Clear the list in a draft to omit them from that draft. Saved lists,
inherited template references and explicit template choices are kept. See
[Turn a roadmap task into a prompt](users-guide.md#turn-a-roadmap-task-into-a-prompt).

## Roadmap collection and navigation

`ishiban collect` now checks the roadmaps of accessible linked repositories in
the background. The page reads the copies that it publishes, so opening the
page no longer requests every linked roadmap. Give `collect` and `serve` the
same `--cache-directory`, or let both use the default. `--no-github` also turns
off this collection. The page then checks a roadmap when it is opened.

The page has these new controls:

- Back and Forward retrace project and task selections, and the address can be
  shared.
- The page reopens the last project in each workspace, and remembers the view,
  the filters and the dependency revisions.
- Each task has a menu. It opens the source line, copies the task, opens the
  linked Lody session or opens the task's execution plan.

See
[Compare projects and inspect progress](users-guide.md#compare-projects-and-inspect-progress).

## Roadmap tables and notes

- The page reads Mapsplice `format_version` 2, 3 and 4. Version 3 adds tables.
  Version 4 adds external prerequisites. Versions 2 and 3 still work, without
  the later features.
- Notes written after a step's last task or a phase's last step now appear in
  the ledger. Search includes those notes, table headers and cells. Under
  **All**, a matching step keeps its phase visible even when the step contains
  only notes. Readiness filters hide sections without tasks.
- The view named **Canonical JSON (v2)** is now **Canonical JSON**. The footer
  names the export's `format_version`.

See
[Compare projects and inspect progress](users-guide.md#compare-projects-and-inspect-progress).

## Unlock potential on the roadmap

**Unlock potential** is a new overlay on the roadmap ledger and dependency
graph. It is off until the operator turns it on. This browser remembers the
overlay and the selected outlook. Neither choice reaches the server or another
browser.

- Run `ishiban collect` first. Scores for other projects use the roadmaps in the
  collector cache.
- Requirements on other projects need a Mapsplice `format_version` 4 export.
  Versions 2 and 3 score local requirements only.

See
[Find work that unlocks other tasks](users-guide.md#find-work-that-unlocks-other-tasks).

## Event log

**Event log** is a new page at `/log`. It needs no migration and leaves the
journal unaffected.

- The shared header now links to it as **Event log**.
- `/log` no longer opens the board. Bookmarks to the board must use `/`.
- Run `ishiban collect` after the upgrade. It builds the index in the
  background, with or without GitHub.
- The first run indexes the existing journal in batches. Results on `/log` can
  be partial until indexing catches up.
- The index is `observatory.sqlite3.log.sqlite3` in the state directory,
  separate from the journal.

See [Search the event log](users-guide.md#search-the-event-log).

## Checks on quiet sessions

`ishiban collect` no longer sweeps many sessions at once to repair unknown or
out-of-date states. All attached providers share a limit of one read every ten
seconds and pause together after a rate limit. No configuration is needed.

- After a missed update, a label such as **Awaiting background** can stay on
  the board for ten minutes or more. Live updates are not delayed.
- After a reconnect, a session that finished in the meantime can look active
  for a minute or more. These sessions are now checked one at a time.
- Archived sessions are never checked. If one was archived while it looked
  active, that state is no longer repaired.
- An idle session is no longer checked a day after its last message, unless it
  still shows native background work or has just finished a turn.
- Expect some sessions previously shown as **Unknown** to appear idle. When a
  synced, persisted observation reports `unknown` with a completed last turn
  and no active turns, the board shows idle. The journal keeps Lody's answer.
- Wait for a change before expecting another check of a settled `unknown`
  session. Restarting the collector keeps that answer.
- Allow two minutes for the first retry when an activity read fails or exceeds
  its 45-second limit. Time in the queue can extend the wait.
- Review alerts that matched the former sweep wording. Each poll now writes
  an `operation=quiet_poll` record at INFO level. Each failed native check logs
  `Native background probe unavailable`. A rate limit records
  `operation=quiet_poll_pause category=rate_limited`.

See [Checks on quiet sessions](users-guide.md#checks-on-quiet-sessions).

## One collector for each workspace

Only one collector for each user and computer can now observe a workspace. A
second one stops with a message that names the first, even with its own
`--state-directory`. Stop scripts that start a second collector for the same
workspace, and serve the first collector's state directory instead. Collectors
with a different `XDG_STATE_HOME` cannot see each other. See
[one collector for each workspace](users-guide.md#one-collector-for-each-workspace).

## Hourly limit on optional checks

The collector now stops starting optional Lody checks once it has charged them
10,000 kB in an hour. A charge is what the check received, or a typical amount
where that could not be measured. The last check to start can pass that amount.
Old facts about quiet sessions can therefore stay on the board for longer.
Change the limit with `--optional-lody-kilobytes`. See
[the hourly limit on optional checks](users-guide.md#the-hourly-limit-on-optional-checks).

## Shared header and Sessions page

Every page now has the same shared header. It carries the **Ishiban** brand,
the **Demo data** and **Live** controls, and the page links.

- The brand link is no longer in a bar above the board. The brand is now in the
  shared header.
- The `Workspace / …` line moved from that bar to the right of the board
  heading.
- **Sessions** is a new page at `/studio/sessions`. A bookmark to the board
  still opens the board. Choose **Sessions** in the shared header to reach the
  new page.

The **Sessions** page reads messages only for a selected session. Opening the
page reads none, and Ishiban does not store messages on disk. See
[Inspect a Lody session](users-guide.md#inspect-a-lody-session).

## Connect a local agent

The server now offers
[Model Context Protocol (MCP)](users-guide.md#connect-a-local-agent-with-mcp)
over Streamable HTTP at `http://127.0.0.1:8765/mcp`. Register that URL with a
trusted local client. Keep the server on loopback because the endpoint accepts
unauthenticated reads and local edits.

Existing `roadmap_portfolio` calls still request a complete ranking. For larger
results, opt into
[portfolio pages](users-guide.md#connect-a-local-agent-with-mcp) with
`pageSize` between 1 and 128. Repeat the same arguments with `cursor` set to
`nextCursor` until it is null. Cursors expire five minutes after the ranking is
stored. Restart the ranking after expiry, eviction or a server restart. The
[resource limits](mcp-capabilities.md) still apply to the complete graph.

## Keep the upgraded state

Treat migration as one-way. Reverse 0007 first in development, which forgets
only the final answers of the quiet-session queue. Then reverse 0006. This
drops live source status while preserving replay ownership. The downgrade for
0005 requires an online ownership check and refuses if a secondary source has a
recorded generation, event or skipped snapshot. Reverse 0005 before attempting
the 0004 downgrade. That downgrade can drop the bindings table only when the
older schema can reconstruct every binding, including owners that are no longer
available. If the check refuses, keep the newer database and build. Earlier
downgrades can destroy journal data. See the
[users' guide](users-guide.md#release-status-and-upgrades) for support limits.
