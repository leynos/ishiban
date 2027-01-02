# Ishiban users' guide

Ishiban is a local read-only proof of concept for observing one Lody Cloud
workspace. The interface combines observed session activity with independently
classified PR workflow stages. It never sends prompts, acknowledges messages,
answers permissions, cancels sessions, or modifies GitHub PRs. The proof of
concept is unreleased; read
[release status and upgrades](#release-status-and-upgrades) before choosing or
updating a build.

## Release status and upgrades

For the pre-release ownership change, follow the
[0.2.0 migration guide](ishiban-v0-2-0-migration-guide.md). Review the
[board and inspector changes](ishiban-v0-2-0-migration-guide.md#board-and-inspector-changes)
before using copied IDs or updating an inspector client. The guide also
introduces the
[Issue-to-Prompt Studio](ishiban-v0-2-0-migration-guide.md#issue-to-prompt-studio).

Ishiban is unreleased. The `0.1.0` value in `pyproject.toml` is package
metadata: no GitHub release, Git tag, or PyPI package is published, so no
distributed 0.1.0 artefact is established to install or upgrade. Start from a
source checkout as described in [run the observatory](#run-the-observatory).

The supplied [reference interface](../reference/ishiban-mockup.html) is a
static, read-only visual mockup. Open it directly in a browser; it makes no
live Lody connection and stores no state. Live use begins with a first run
rather than a migration. The collector creates the state directory, applies the
initial journal schema, and saves the workspace identity; the server reads that
identity and the same database. Run `collect` before `serve`, following
[run the observatory](#run-the-observatory).

The state directory (`$XDG_STATE_HOME/ishiban`, or `~/.local/state/ishiban` when
`XDG_STATE_HOME` is unset or invalid) holds the append-only journal and
projections in `observatory.sqlite3`, the workspace identity in
`workspace.json`, the signed-cookie key in `interface-state.key`, the
disposable activity sidecar (`observatory.sqlite3.activity.sqlite3`), and the
persistent task annotations database
(`observatory.sqlite3.annotations.sqlite3`). Both commands must resolve to the
same state directory. A relative `--state-directory` resolves against each
process's working directory, so pass one absolute path when the working
directories differ. `serve` loads the packaged browser bundle by default and
serves `--web-root PATH` only when that directory is supplied explicitly. See
[run the observatory](#run-the-observatory). There is no version-to-version
upgrade contract, no supported downgrade, and no journal backup or restore
procedure.

This pre-release build changes the journal schema head to
`0007_settled_sessions`. Stop both processes before upgrading. The first
`collect` startup applies the migration automatically and preserves existing
session IDs, event IDs and replay cursors. Start `serve` afterwards. It checks
the schema and cannot upgrade an older journal.

Treat the [upgrade](ishiban-v0-2-0-migration-guide.md) as one-way. Reverse 0007
and then 0006 first in development. This drops live source status while
preserving replay ownership. The downgrade for 0005 refuses if a secondary
source has a recorded generation, event or skipped snapshot. Reverse 0005
before attempting the 0004 downgrade, which drops only `session_bindings` and
refuses if the earlier schema cannot reconstruct every owner. Keep the newer
state if either check refuses. Earlier downgrades can destroy journal data.

A sweep summary with `category=foreign_owner` counts refused reads or writes in
`foreign_owner_count`. The collector leaves those sessions with their recorded
owners. The activity, agent and recency routes can return no live data for a
session whose owner is unavailable.

The conflict fields `workspace_tag`, `provider_tag`, `upstream_workspace_tag`
and `external_tag` let operators compare repeated reports without logging raw
identifiers. If two owners claim one public ID, the conflicting write stops with
`identity_conflict`. Stop collection and preserve the state directory. Report
the build, the operation and the error category to the maintainer. Do not
delete or replace the journal or edit ownership rows. The only supported
removal is the manual
[activity sidecar reset](#saved-interface-state-and-unknown-activity), which
leaves journal data in place.

The family-field and cursor-restart compatibility notes elsewhere in this guide
describe source builds. They are development notes, not release compatibility
contracts.

An installation with additional sources can return new work to the hosted
provider while retaining existing sessions. The
[provider coexistence runbook](provider-coexistence.md) explains how operators
can verify ownership and recover a source. The standard command observes one
provider. Ishiban does not create or move workloads.

## Run the observatory

Ishiban observes one Lody Cloud workspace. Install Python 3.14+ and
[uv](https://docs.astral.sh/uv/getting-started/installation/), authenticate the
installed `lody` CLI against the target workspace, and optionally configure the
`ishiban-observatory` GitHub App for read-only associated PR metadata (see
[configure GitHub App access](#configure-github-app-access)). GitHub access is
optional. An active PR with an unavailable title cannot establish a stage by
itself. Multiple confirmed active PRs can still establish Refine when one has a
known non-plan title and is open for review.

The 0.1.0 proof of concept is unreleased. No authorized release has completed,
so no wheel or tag is published yet; the command below is the supported form
once a release is authorized.

### Install a release build

A published wheel contains the prepared browser interface, the Alembic
migrations and the Python application. It needs no source checkout, Bun or
Node.js:

<!-- tested-example: install -->
```bash
uv tool install --python 3.14 ishiban
```

Start the collector in one terminal:

<!-- tested-example: collect-installed -->
```bash
ishiban collect --workspace leynos
```

After its workspace identity is saved, start Falcon in another terminal:

<!-- tested-example: serve-installed -->
```bash
ishiban serve
```

Open <http://127.0.0.1:8765/>.

### Develop from a source checkout

A source checkout builds the interface from the locked frontend dependencies.
The build writes the bundle into the package, and `serve` resolves it through
the installed package rather than the working directory. Install Bun 1.4.x and
Node.js 24 or 26 for the build:

<!-- tested-example: setup -->
```bash
uv sync --group dev
bun install --frozen-lockfile
bun run build
```

Start the collector in one terminal:

<!-- tested-example: collect -->
```bash
uv run ishiban collect --workspace leynos
```

After its workspace identity is saved, start Falcon in another terminal:

<!-- tested-example: serve -->
```bash
uv run ishiban serve
```

Use `uv run ishiban serve --web-root PATH` to serve an alternative built asset
directory during development. The packaged bundle remains the default; the
working directory never supplies assets implicitly. If the packaged bundle is
missing, `serve` reports both remedies: install a release wheel, or run
`bun run build` in a source checkout.

The state directory is shared, so `collect` may run from any working directory.
`uv run` discovers its project from the working directory, so select the
checkout explicitly when starting outside it, for example
`uv run --project /absolute/path/to/ishiban ishiban collect --workspace leynos`.
An installed `ishiban` console script needs no project selection.

Open <http://127.0.0.1:8765/>. The collector and API share one state directory
outside the checkout, so launching them from different directories still
selects the same journal. A relative `--state-directory` resolves against each
process's working directory, so pass one absolute path when the working
directories differ. `serve` resolves the browser bundle from the installed
package, not the working directory. Only one collector may own that directory.
The API uses one worker and binds to loopback. Press Ctrl+C in each terminal to
stop its process. Falcon bounds shutdown of open event streams to three
seconds. A later collector run reconciles fresh snapshots with the existing
journal instead of erasing previous observations.

`ishiban collect --no-github` (or `uv run ishiban collect --no-github`)
disables GitHub lookups. Catalogue associations remain visible. An active PR
without a known title cannot establish Ready, Building, or Refine by itself;
two confirmed active associations still establish Refine when one has a known
non-plan title and is open.

## Configure GitHub App access

Ishiban authenticates read-only GitHub GraphQL and REST requests directly over
HTTPS as installations of the private `ishiban-observatory` GitHub App rather
than invoking `gh`. Each installation uses its own GitHub App rate-limit pool,
which is isolated from the operator's personal GitHub user token.

Place the non-secret configuration in `$XDG_CONFIG_HOME/ishiban/config.toml`
(default `~/.config/ishiban/config.toml`) under a `[github_app]` table with
`app_id = 6169224` (and optional `private_key_path` or `api_base_url`), and
store the downloaded RSA private key beside it at
`~/.config/ishiban/github-app.pem` with owner-only permissions
(`chmod 600 ~/.config/ishiban/github-app.pem`). When `private_key_path` is
omitted, Ishiban reads `github-app.pem` beside `config.toml`; relative paths
resolve against the configuration directory.

Ishiban rejects private keys whose filesystem permissions are looser than
`0600`, never writes private key material, signed JWTs, or minted `ghs_*`
installation tokens to SQLite or logs, and refreshes short-lived installation
tokens in memory only. Pass `--config-directory <path>` to `ishiban collect` and
`ishiban serve` to select an alternative configuration directory, or use
`ISHIBAN_GITHUB_APP_ID`, `ISHIBAN_GITHUB_APP_PRIVATE_KEY_PATH`, and
`ISHIBAN_GITHUB_APP_API_BASE_URL` to override the file settings per process.
When GitHub lookups are enabled (the default), `ishiban collect` validates
`[github_app]` configuration and the `0600` private key at startup and exits
with a clear remediation message if either is missing or unreadable; pass
`--no-github` to run without GitHub lookups. `ishiban serve` continues to serve
the local board cleanly when GitHub App configuration is absent, or when no
configuration directory can be found.

### Pull requests inferred from a branch

Lody sometimes omits a task's pull request. When Lody lists none,
`ishiban collect` looks for the most recent pull request from the GitHub branch
that the task's Git worktree tracks. The board then uses it like any other pull
request, including for the workflow stage. The inspector marks it "inferred from
`owner/repository:branch`", and the task tooltip says "inferred from branch".
In the HTTP and MCP responses, `inferredFrom` on the pull request names the
branch.

- A pull request that Lody lists always replaces an inferred one.
- Open, closed and merged pull requests all count. The latest creation time
  wins, whatever was commented on since. Pull requests from a fork count when
  the task tracks the fork's branch.
- A task has no inferred pull request if its branch tracks nothing, tracks the
  repository's default branch, or tracks a branch outside GitHub. The local
  branch name alone is not enough.
- **Only tasks whose worktree is on the collector's computer qualify.** Lody
  does not report the tracked branch, so Ishiban reads it from Git below
  `~/.lody/repos`, or below `LODY_DATA_DIR` if that is set. For tasks that run
  on another computer, run the collector there.

The collector checks a branch again after 15 minutes, or after a day for an
archived task. If GitHub fails or limits requests, or the worktree is gone, the
last inferred pull request stays. It goes when GitHub confirms that there is
none, or when the task tracks another branch.

## Draft a prompt from GitHub issues

Choose **Issue → Prompt** or open `/studio/issues` on the local server. Select
**Demo data** before opening Studio to try it without connecting to GitHub or
Lody. **Observatory** returns to the board.

1. In live mode, choose a linked repository that the GitHub App can read.
   Studio lists up to 50 recently updated open issues. Search by number, title,
   label or body, or filter by label. Choose a title for a single issue or use
   the checkboxes to bundle related issues from that repository.
2. Review each **Issue brief**. Studio checks the latest 20 comments for a
   combined CodeRabbit plan. A matching comment from another author does not
   qualify. Studio falls back to the combined plan in the issue body. The badge
   indicates when one is available. Check for truncated bodies and stale data
   before relying on the draft. Studio also says when a listed issue has closed
   since the list was read.
3. The default **Codex / Issue-to-Prompt** recipe asks for implementation with
   `codegraph-mcp`, Rust and hexagonal architecture skills. Choose **Design**
   for design only, or **Implement** for delivery. **ExecPlan** adds a plan
   request independently; **Continue** resumes existing work and removes branch
   creation and tracking instructions. Choose an open **Base PR** to start from
   its head and target the dependent PR there with `$github-stacks`. Draft PRs
   appear too. Fork heads are unavailable because their branches cannot be
   named in the linked repository. The selector shows a page-limit notice when
   it may omit further PRs. For a stale or closed selection, choose **Refresh
   base PRs** to confirm the selection or clear it before copying. The work
   branch, base PR head and Lody parent session remain separate. A selected
   base conflicts with a parent session, which supplies its own work context.
   Other recipes remain available. Continue can produce a prompt without naming
   a branch. To copy a Lody command for that case, enter the existing starting
   ref in **Branch**, or select a base PR or parent session that supplies it.
   Studio never puts a suggested new-work branch into a continuation command.
   Edit **Composed prompt** directly. Skill changes update the opening sentence
   and preserve manual edits. **Reset template** replaces the draft with the
   current recipe and context. Studio keeps the draft and branch of each bundle
   when selecting other issues or repositories, refreshing, switching data
   sources, or visiting the Observatory. Copy work to keep before closing or
   reloading the page.
4. Use **Copy prompt** for the text alone. For a command, choose an agent role
   or configure the machine, agent and model directly. A role overrides those
   settings. **Machine** shows online status and each reported quota window.
   Select a machine to see configuration names and reset times where available.
   An exhausted provider may share a machine with other providers. An unknown
   quota means Lody supplied no usage data. Only a local project can use a
   worktree. Clearing **Branch** removes the branch from the generated prompt
   and command. For new work, the suggested branch has an issue number and a
   title slug of up to 70 ASCII characters. With a selected base PR, Lody's
   `--branch` starts from the verified base head. The recipient creates the
   work branch named in the prompt. With **Continue**, an explicit existing
   branch takes precedence over the base head for the command. The base PR
   remains the stacking target. Studio keeps a manual draft intact and warns if
   it still names a different branch or omits the selected base. **Parent
   session** lists only sessions whose Lody identity is known in this
   workspace, so another provider's sessions never appear. Child sessions never
   appear, because Lody rejects nested children. A chosen parent replaces the
   work context. The command then passes `--parent` and omits `--repo`,
   `--local-project`, `--worktree` and `--branch`, because the new session
   reuses the parent's repository, project and branch. **Project**, **Local
   worktree** and **Branch** are disabled while a parent is chosen, and their
   earlier choices return when the parent is cleared. The generated prompt also
   drops its `Branch:` line, and Studio warns when a manual draft still has
   one. Machine, agent and model settings are still sent, so Lody rejects a
   machine that differs from the parent's. If a chosen parent disappears,
   choose it again. Review the branch, parent session and complete command
   before using **Copy CLI command**.

Studio never starts a session or changes an issue. Running a copied command
creates a Lody session. The command reads the prompt from standard input
(`--prompt-file -`) and requests a JSON result (`--json`). Review all issue and
comment text first.

**Refresh data** requests new reads. A provider retry delay still applies. When
a read fails, Studio can display a stale result with a diagnostic category. The
cache can contain private Markdown. Use a dedicated directory with the same
`--cache-directory PATH` on `ishiban collect` and `ishiban serve`. The default
is `$XDG_CACHE_HOME/ishiban` or `~/.cache/ishiban`. To reset it, stop both
processes, remove `remote-cache.sqlite3` and its `-wal` and `-shm` companions
from that directory, then restart. The journal and task annotations remain
intact.

## Choose the state directory

By default, both commands keep the journal, activity sidecar, `workspace.json`,
collector lock and preference-signing key together in
`$XDG_STATE_HOME/ishiban`. When `XDG_STATE_HOME` is unset or empty, or holds a
relative path, the default is `~/.local/state/ishiban`, as the XDG Base
Directory Specification requires. Ishiban never expands `~` or environment
variables inside a configured value, and the default never depends on the
current working directory. If neither a usable `XDG_STATE_HOME` nor an absolute
`HOME` is available, the commands stop before creating anything and report the
variable and the `--state-directory` override as remedies.

Pass `--state-directory <path>` to both commands to override the default. An
explicit path always wins over the XDG default; a relative path keeps its usual
meaning and resolves against the directory where the command starts. Keep the
same override for both processes, because `collect` and `serve` must select the
same journal.

Each directory holds exactly one workspace. `collect` refuses to replace a
`workspace.json` that records a different workspace, leaving the existing
marker and journal untouched, and asks for a separate `--state-directory`. Both
commands stop if an existing marker is unreadable, malformed or not a regular
file. A symbolic link at `workspace.json` is refused even if its target exists,
because saving would replace the link itself. A symbolic link to the state
directory remains supported. Only a missing marker counts as an unconfigured
workspace. `--workspace` alone selects the observed workspace; the saved marker
restores that identity for `serve`.

### Migrate working-directory state

Earlier builds stored state in an ignored `.ishiban/` directory beside the
checkout. When the current default is selected and such a directory still holds
a workspace marker, `collect` and `serve` print a read-only notice naming both
paths. Neither command opens, moves or deletes the legacy files. If the working
directory cannot be read, the command warns on standard error and continues
with the selected default. An explicit `--state-directory` skips this check.

That notice appears after the first run of the new build, which has also
created and initialized the new default directory. If that fresh directory is
still the only occupant, set `PRESERVE_NEW_DEFAULT=1` for one migration run to
keep it as `<state_root>/ishiban.before-migration`. Confirm the migrated
journal opens, then remove that preserved directory yourself when it is no
longer needed. If no such directory exists yet, run the same example without
the variable.

Stop both processes, then migrate the legacy state once:

<!-- tested-example: migrate-state -->
```bash
# Stop "ishiban collect" and "ishiban serve" before moving their state.
state_root="${XDG_STATE_HOME}"
case "$state_root" in
  /*) ;;
  *)
    if [ -z "${HOME+x}" ]; then
      home="$(python3 -c 'import pathlib; print(pathlib.Path.home())' 2>/dev/null)"
      if [ -z "$home" ]; then
        home="$(uv run --quiet python -c 'import pathlib; print(pathlib.Path.home())' 2>/dev/null)"
      fi
    else
      home="$HOME"
    fi
    case "$home" in
      /*) state_root="$home/.local/state" ;;
      *)
        printf 'Set an absolute XDG_STATE_HOME or HOME, or migrate with an explicit --state-directory.\n' >&2
        exit 1
        ;;
    esac
    ;;
esac
if [ -L .ishiban ]; then
  printf 'Refusing to move a symbolic link; pass --state-directory .ishiban instead.\n' >&2
  exit 1
fi
if [ ! -d .ishiban ]; then
  printf 'No legacy .ishiban directory in this working directory.\n' >&2
  exit 1
fi
mkdir -p "$state_root"
if [ -e "$state_root/ishiban" ]; then
  if [ "${PRESERVE_NEW_DEFAULT-}" != 1 ]; then
    printf 'Refusing to merge into an existing state directory.\n' >&2
    exit 1
  fi
  if [ -e "$state_root/ishiban.before-migration" ]; then
    printf 'Refusing to overwrite a preserved state directory.\n' >&2
    exit 1
  fi
  mv "$state_root/ishiban" "$state_root/ishiban.before-migration" || exit 1
fi
mv .ishiban "$state_root/ishiban"
```

The move keeps the journal, its `-wal` and `-shm` files, the activity sidecar,
`workspace.json`, the collector lock and `interface-state.key` together, with
their permissions and ownership. It resolves an unset `HOME` with the same
Python rule the CLI uses, and stops when no absolute home is available. A
symbolic-link `.ishiban` is refused because moving the link could break it or
move the wrong target; pass `--state-directory .ishiban` instead. Do not merge
two state directories and do not delete either one: a destination that already
holds reviewed state makes the example stop, so compare both workspaces first.
To keep the old location instead, pass `--state-directory .ishiban` to both
commands from that checkout. That explicit override is also the safe choice
when several checkouts each have their own legacy `.ishiban` state, because one
shared default can hold only one workspace.

## Read the board

When the board contains sessions from several providers, use **Provider** to
filter by the recorded owner. **All providers** restores the combined view. The
filter lasts only for this view. A disconnected provider keeps its entries and
their last known evidence. Check the source health row for each connection and
the age of its evidence before interpreting those entries. **Unspecified**
groups older records without a provider label.

The inspector names the selected source. A session without a supported
destination shows an unavailable message. If the owner does not support agent
details, Ishiban skips that lookup. **Copy session ID** copies the public
Ishiban identifier, which can differ from the provider's original identifier.

Every page shares one header: the Ishiban bar with **Live** and **Demo data**,
then tabs for **Observatory**, **Issue → Prompt**, **Roadmap → Prompt** and
**Sessions**. The current tab is underlined. Below it, each page opens with a
heading that names its capability and summarizes what it reads; the board's
heading also shows the workspace identity.

The live board opens on the `leynos` workspace. Search repository names,
session titles, and branches, filter activity, switch between panorama, matrix,
and list views, and change density. Task marks wrap five across with no
per-stage truncation. Panorama view balances repositories alphabetically across
up to three columns by rendered rows of tiles rather than project count, aiming
for no more than 35 rows of tiles per column and growing column height only
when fitting within three 35-row columns is not possible. Archived and removed
sessions are hidden by default; the archive control includes them for
historical inspection. The first table column remains `12rem` wide in every
density. Each real repository row header, workflow-exception repository
heading, and docked inspector repository fact provides direct **Issues** and
**PRs**/**Pull requests** links to that project's GitHub issues and pull
requests pages in a new tab; synthetic demo repositories and missing repository
names omit those external links. Managed-user names with an enterprise
shortcode and existing owners with several underscore-separated name segments
are supported. Mark density offers Overview, Compact, Balanced, Roomy, and
Comfortable sizes. On desktop, Comfortable also lays two or three panorama
banks side by side when the repositories need them. The board scrolls
horizontally when its content is wider than the available space. Compact hides
the small evidence glyph to keep activity legible; the task's accessible label
and inspector retain the evidence description. Table views scroll within their
own pane, including while the inspector is open.

Pointing at a task mark in Panorama or Matrix, or moving keyboard focus to it,
opens a formatted tooltip. A 150 ms delay paces initial pointer reveals. Moving
directly across task marks updates immediately, focus and Tab open it at once,
and a tooltip opened just after another closes appears without delay. The
tooltip headlines the primary pull request's title when the collector has
supplied one, and otherwise the session title. It lists the repository, branch,
pull-request number (marked when
[inferred from a branch](#pull-requests-inferred-from-a-branch)), workflow
stage, current-tab activity, failure or blocked condition, and evidence
provenance as separate, labelled rows. The number names the recorded primary PR
and adds how many further PRs the task carries. If no primary is recorded, the
tooltip uses the available PR statuses and URLs. While the inspector is open,
both views also use any stack evidence it loads to identify the top PR. A task
with no PR reads "No pull request". An empty condition reads as "None
reported", and activity the collector has not resolved reads "unknown" rather
than a guessed state. When the selected tab is still provisional, the tooltip
says so rather than implying a settled choice. Select the task to open the
inspector for turn errors, evidence history, and interactive Lody and
pull-request links; the tooltip itself never holds a control. Escape closes the
tooltip first and the inspector second, and focus stays on the mark; when
closing the inspector restores focus to a mark, that mark's tooltip reopens on
the restored focus. Moving the pointer onto the tooltip keeps it readable.
Empty cells never open a tooltip. List view keeps its larger session buttons
unchanged.

Opening a tooltip is passive. It reads only the task facts the board already
holds, so it never contacts Lody or GitHub, starts a collector read, or moves
the journal cursor. Opening a tooltip creates no pulse and changes no
selection. An independent task update can still pulse while a tooltip is open;
the tooltip then shows the new facts without a further cue. Synthetic demo
marks stay outside every live read.

Select a mark or a session in List view to open the right-hand inspector. The
inspector is hidden initially, docks beside the board, and leaves the board
interactive. On desktop, it fills the available board height and sits flush
beside the table pane, which retains a small right-hand padding. Horizontal
scrolling keeps every table column reachable while it is open; if opening the
inspector (or selecting another task while it is open) leaves the selected mark
obscured on the right or behind the sticky repository column on the left, the
board smoothly scrolls horizontally to reveal it with extra space to its right,
including across multiple Comfortable banks (using instant scrolling when
`prefers-reduced-motion` is enabled). The board uses the visible scrollport
edge even when a vertical scrollbar takes space, and a newly selected visible
mark cancels an older smooth reveal. In a narrow pane, the reveal can reduce
its left spacing to show the whole mark without crossing the sticky repository
label. Close it with its Close control or Escape. It exposes PR facts, workflow
reasoning, agent activity, and evidence freshness. List view offers larger
selection targets. The 120-repository **Demo data** mode is explicitly
synthetic and stops the live browser subscription while selected. Open
`/?demo=1` to start in demo mode without requesting a live snapshot. The
inspector uses synthetic facts and changes to density, presentation and notes
stay in this view. Selecting **Live** starts a new subscription from a fresh
snapshot. Switching to demo cancels pending inspector lookups. A live note,
status or preference save already sent can still finish. Switching modes does
not undo it. Live annotations never appear on demo tasks. Further live
preference saves resume in order when **Live** is selected again.

Middle-click a real task mark in the table, matrix, list, or workflow-exception
group to open its Lody thread in a new browsing context. The board uses the
same canonical destination as the inspector's **Open in Lody** link. For a
grouped family, it opens the displayed tab rather than the parent's thread. A
web link carries the displayed tab in its `tab` query; a native Lody link
identifies that session in its path and has no tab query. The browser's popup
policy can still block the new context. A middle-click does not select the task
or open the inspector, and ordinary left-click selection is unchanged. The
gesture is unavailable for demo tasks, for a link the inspector reports as
unavailable, and on empty placeholders. Middle-button scrolling remains
available on non-task board areas where the browser and platform support it.
Keyboard users open the inspector and follow **Open in Lody** instead.

Right-click a real task mark in the table, matrix, list, or workflow-exception
group to open its Radix context menu. Keyboard users can focus a task and press
Shift+F10 or the Menu key to open the same controls. From the menu, choose
**Add note…** (or **Edit note…**) to open the note dialog, set the task's
persistent status label (**None**, **Blocked**, or **Prioritized**), or choose
**Inspect task**. Tasks labelled **Blocked** display an indicative dashed oxide
halo and tasks labelled **Prioritized** display a dashed blue halo with a soft
inset pending-blue glow across every density and presentation, separate from
Lody's `waiting` activity stripes, selection outlines, and transient update
pulses. The solid selection outline sits within the mark in oxide, and the
solid keyboard focus outline sits within it in dark ink. These outlines leave
adjacent dashed status halos visible. The docked inspector's **Task status &
note** section also displays and lets you edit or clear both the status label
and note directly. When formerly separate tasks join one family, the inspector
shows a separate editor for each annotated member, named by its task title and
ID. It keeps an open editor if that member's saved row is cleared. The single
board mark shows the root's annotation first, falling back to an annotated
member when the root has none. Its halo shows one status; every saved member
status remains visible in the inspector. Each open editor and note dialog keeps
its original task ID if saved records change. Clearing a status keeps an
unsaved note in that editor and does not save the note. Live annotations are
persisted in `observatory.sqlite3.annotations.sqlite3` and synchronize across
open tabs over SSE without mutating Lody sessions, GitHub PRs, or the
observation journal. Demo-mode annotations stay local to the current browser
tab. Changing a status keeps an unsaved note draft separate from the saved note
until **Save note** is selected.

A solid oxide square with a tonal border marks a failed latest turn. The
oxide/amber candy cane marks blocked activity, corresponding to Lody's
`waiting` state. An idle session that is awaiting a Lody background task—an
active local-daemon automation wait (`waiting` or `checking`), an enabled
schedule targeting that existing session, or native out-of-turn background work
reported by the session's machine daemon (`lody session status` returning
`status.type == "idle"` with `liveStatus.state == "running"`)—renders in the
same dark green as an active running tile with an empty circle (`○`) instead of
`↗`, and exposes its background-work provenance in the inspector. When that
idle session has an explicit Lody `automation` background source, its tile
instead has a static green stripe and an `A` glyph. This cue also applies to an
otherwise idle tile outside **Awaiting background**. A running tile stays solid
green, and a schedule or native background source alone does not add the
stripe. List view places the stripe beside the text. A failed latest turn
suppresses the stripe and the `A` glyph. It keeps its oxide treatment and the
accessible automation label. The activity key explains the stripe. The tile's
accessible name says when its automation evidence is retained or unavailable.
The cue reflects the selected family member and starts no new Lody read. The
board shows a brief update cue when journalled background work starts or stops,
including when a previous on-demand activity reading remains visible. On-demand
activity reads alone do not trigger that cue. When the last background source
ends, a retained on-demand reading returns to idle. A schedule list longer than
one bounded refresh remains at its last complete result until later refreshes
finish and verify the scan. Each multi-page result is checked against a second
complete read because Lody pages can change between offset requests. A
single-page result is available immediately. The board summary renders the
activity key as inert compact-scale (`12px`) tiles next to each label so every
activity swatch remains legible at any density. On Compact and larger densities
(and on List and workflow-exception controls), a small cut-out at the top-right
corner marks a task whose primary PR targets a branch other than the
repository's default branch (or `main` when the repository default branch is
unavailable). Overview density omits the corner cut-out to preserve legibility
at `7px`, while the accessible label and inspector retain the full PR target
provenance, including the default target and whether `main` is an assumed
fallback. When an idle task's primary active pull request has received a
completed CodeRabbit review on its current head commit with no pushes since,
Compact and larger tiles replace the idle dot (`·`) with the monochrome Noto
Emoji 18.0 rabbit outline (and List view shows the rabbit beside the task
title) so idle PRs ready to resume stand out; Overview density omits the rabbit
icon at `7px` while retaining the accessible label, board legend, and inspector
provenance and shows the idle dot. A failed latest turn keeps its oxide tile
and a separate failure cue alongside the rabbit at Compact and larger
densities. If a GitHub refresh fails, the prior review cue clears until a
successful lookup can verify the current head; cached workflow and branch facts
remain available. Labels retain the observed activity and workflow stage. A
brief halo indicates a newly received session update, independently of outcome.
List-view pulses stay within the updated task's button. Initial hydration,
duplicate replay, and view changes do not trigger a pulse; reduced-motion
preferences disable the animation. Empty placeholders are inert.

| PR association evidence                                                                                      | Workflow stage |
| ------------------------------------------------------------------------------------------------------------ | -------------- |
| Successful catalogue reports no associated PR                                                                | Planning       |
| One active PR has a title starting with `Plan:`                                                              | Ready          |
| One non-plan PR is a draft                                                                                   | Building       |
| Multiple active PRs include a non-plan PR ready for review, or one such active PR has no unknown association | Refine         |
| No active or unknown PRs remain and at least one associated PR is merged                                     | Merged         |
| All associated PRs are closed without merge                                                                  | Closed         |
| Other multiple active PRs, missing titles, or unknown associations without confirmed Refine evidence         | Unclassified   |

Table 1: workflow labels. Terminal historical PRs do not override active PRs.
Two confirmed active PRs with a non-plan PR ready for review establish Refine
even when another association has an unknown lifecycle or missing title. One
known active PR alongside an unknown association remains Unclassified.

Agent activity and workflow are separate. A running session need not be
Building, and a completed turn does not prove task success or a merged PR.
Metadata-only sessions have unknown execution activity, even when their
catalogue freshness is synced. Collector following means the observer is
attached; it does not prove every session history or machine is live.

On disconnect, last-known observations remain visible. Evidence from an earlier
collector generation is carried forward until fresh persisted observations
arrive. Metadata refreshes cannot erase durable turn outcomes or make them look
newly verified. GitHub enrichment failures are shown as source-health warnings;
previous PR facts may be cached and stale.

Each source counts generations independently. When the current generation of a
secondary source is unavailable, the board shows the recorded generation
without inferring freshness from the primary collector. The API reports
`lastReceivedAt` for the latest observation recorded in the journal for that
source. An unchanged metadata snapshot leaves the time alone, so an older
timestamp can coexist with a healthy connection.

## Inspect the read API

The board uses snapshots and SSE for activity and stored family recency. The
activity and recency request routes below remain bounded on-demand interfaces;
the board does not poll them as marks become visible.

Session objects in snapshots, session detail and replayed events include
`providerInstance` and `isPrimarySource`. The original Lody collector appears as
`lody-default`. Its generation applies only to its own sessions. An unbound
session is never primary. Older responses without either field are treated as
primary. Additional instances use opaque `source:<digest>` aliases. The value
`unbound:` means no owner is recorded. Use these labels to compare origins.
They identify neither hosts nor workspaces and cannot serve as credentials.
Continue to use `sessionId` for session lookups.

If a registry read fails, the snapshot, session detail and dashboard export
routes return HTTP 503. Retry the request after storage recovers. An open SSE
stream closes before publishing the affected batch. Reconnect from the last
received event ID to retry that batch.

- `GET /.json` returns a self-contained read-only JSON dump of the full
  dashboard (`schema: "ishiban.dashboard.v1"`) for agents and automation,
  taking precedence over the static UI fallback route (`/`). It combines
  collector health, the consistent observation cursor, pre-aggregated `summary`
  counts (over default-visible tasks by stage, activity, task status, failed
  last turn, non-default PR target, and notes), the structured `board` view
  (`repositories` across the five workflow stages plus `exceptions`), every
  grouped logical task family (`tasks`, including canonical `lodyUrl`,
  `primaryPrUrl`, `pullRequests`, nullable `activitySource`, `annotation`, and
  visibility flags), and the workspace `annotations` map without spawning
  subprocesses or advancing the observation cursor. Task annotations are read
  from a separate sidecar and are not consistent with the observation cursor.
  Each task's `activeTurns` is a bounded 100-turn preview alongside
  `activeTurnCount`, `activeTurnsTruncated` and `activeTurnsRevision` for the
  complete turn set. If a parent appears after a child was annotated, the
  exported task retains that child's annotation until the parent has its own.
  The root's annotation wins a collision, while both records remain in the
  workspace map. The task's `providerInstance`, `supportedActions` and
  `navigation` describe its selected activity session. `lodyUrl` is null when
  the root and selected tab have no compatible destination.
- `GET /api/v1/snapshot` returns session projections, collector health,
  persisted `taskAnnotations`, and one transactionally consistent replay
  cursor. The session array is ordered by public ID. Replaying discoveries
  preserves that order even when sessions arrive in a different sequence. Each
  public session includes at most 100 active turns, an exact `activeTurnCount`,
  an `activeTurnsTruncated` flag, an `activeTurnsRevision` for changes hidden
  beyond the preview, and collector-persisted multi-session family recency
  fields (`latestHistoryAt`, `recencyState`, `recencyChecked`,
  `recencyActivityEventId`, `recencyCheckedMessageAt`) and the latest catalogue
  message time (`lastMessageAt`). `recencyState` is `available` only when
  confirmed recency covers the current execution watermark; otherwise it is
  `pending`. A new message or execution makes earlier confirmed recency
  provisional while retaining the last-known history date until a new bounded
  read completes. The inspector says how many active turns are shown when the
  list is truncated. Use `collector.aggregateState` to detect partial service
  and `collector.sources` to inspect additional sources. The top-level
  collector fields describe the primary source. A source can be offline while
  its last observed tasks remain visible. Look up sessions by `sessionId` and
  parents by `parentSessionId`. Each session's `providerInstance`,
  `supportedActions` and optional `navigation` destination identify its origin
  and available operations. Additional sources have stable aliases starting with
  `source:`. Use them to match sessions to source health. A missing
  destination disables external links.
- `GET /api/v1/task-annotations` returns persisted task status labels and notes
  keyed by task identity. When a missing parent later appears, the displayed
  family prefers its new root's annotation, then an annotated former member;
  all saved records remain accessible in the inspector.
  `PUT /api/v1/task-annotations` accepts `application/json` with `taskId` and
  either `status` or `note` (up to 16,384 bytes, notes up to 4,096 characters),
  persists the record in `observatory.sqlite3.annotations.sqlite3` (or deletes
  it when both `status` is `null` and `note` is blank), and broadcasts an
  `annotation` SSE event without advancing the observation journal cursor. Each
  SSE connection first receives the latest annotation baseline, including
  changes made offline. Invalid fields return HTTP 400, unknown task IDs return
  HTTP 404, oversized bodies return HTTP 413, and non-JSON requests return HTTP
  415.
- `GET /api/v1/sessions/{session_id}` returns the current session, up to 100
  known turns, and bounded recent provenance. When `nextTurnCursor` is
  non-null, request
  `GET /api/v1/sessions/{session_id}?turnCursor=<nextTurnCursor>` for the next
  page. A `null` cursor ends the turn list. Invalid, foreign, or older version
  1 continuations return HTTP 400; restart at the first page after updating a
  source build. This is a source-build note, not a release compatibility
  contract. A missing session returns HTTP 404. Each request reads current
  state, so concurrent updates can change later pages. For opaque IDs
  containing path syntax, use
  `GET /api/v1/session-detail?sessionId=<encoded-id>` and append
  `&turnCursor=<nextTurnCursor>` for continuation. The existing path route
  remains available.
- `GET /api/v1/session-agent?sessionId=<encoded-id>` and
  `GET /api/v1/session-pull-requests?sessionId=<encoded-id>` return lazy
  inspector metadata. The browser uses these query routes to preserve opaque
  IDs; the existing `/sessions/{session_id}/agent` and
  `/sessions/{session_id}/pull-requests` routes remain available under
  `/api/v1` for compatible clients. The agent response also gives the session
  revision in `lastEventId` and the lookup `outcome`, including `unsupported`
  when the owner has no agent reader. On both route forms the browser sends
  `workspaceId` and the selected session's `lastEventId` as query parameters
  for these reads and the pull request refresh POST. Clients may omit both for
  compatibility. An incomplete or malformed pair returns HTTP 400. If the
  workspace or revision has changed, HTTP 409 tells the client to check the
  latest board before retrying. Neither error starts a lookup or refresh.
- Both agent metadata routes return HTTP 503 with
  `Session metadata storage is unavailable.` if Ishiban cannot read the local
  session. Retry when storage is available. An absent session returns HTTP
  404. Once Ishiban has identified the session, a failed agent lookup returns
  HTTP 200 with its workspace and session IDs and `"agent": null`.
- `GET /api/v1/events?after=N` replays committed projections after cursor `N`
  and then follows new commits, including quiet collector-owned
  unknown-activity backfills (`activitySource: "collector"`) and multi-session
  family recency updates. The board UI consumes these updates directly over SSE
  without issuing browser viewport polling requests. Browser reconnect uses
  `Last-Event-ID` in preference to the original URL cursor.
- `POST /api/v1/sessions/activity` accepts up to eight session IDs and streams
  one result per ID. Each newline-delimited frame is at most 1,048,576 UTF-8
  bytes. A valid result too large for one frame yields a `response_too_large`
  marker for that member; later members still arrive. A caller can fetch the
  marked session through
  `GET /api/v1/session-activity?sessionId=<encoded-id>&includeKnown=true` under
  its existing response bound. This query route preserves IDs containing path
  syntax. The existing
  `GET /api/v1/sessions/{session_id}/activity?includeKnown=true` route remains
  available for compatible IDs. The opt-in also returns current known activity
  without a new Lody read; the default route still resolves unknown activity
  only. An identity too large even for a marker returns HTTP 413 before any
  stream starts.
- Both single-session activity GET routes return HTTP 503 with
  `Session activity storage is unavailable.` if Ishiban cannot load the
  session, restore cached activity or save fresh activity. Retry when local
  storage is available. A missing session returns HTTP 404. In a batch, a
  storage failure gives the affected session a null result. Other results still
  arrive.
- `POST /api/v1/sessions/recency` accepts a JSON object such as
  `{"sessionIds":["root","child"]}`. It accepts at most eight entries in an
  8,192-byte body, deduplicates IDs and streams `application/x-ndjson` results
  as members complete. Each ID must be nonempty, at most 256 characters and
  contain no NUL; unknown fields or invalid IDs return HTTP 400. Oversized
  bodies or preflighted frames return HTTP 413. Each frame is bounded to
  1,048,576 UTF-8 bytes and includes `workspaceId`, `sessionId`, the execution
  watermark `lastActivityEventId` and `outcome`. An `available` result includes
  `latestHistoryAt`, either an ISO timestamp with a time zone or `null` for an
  explicitly empty history. An `unavailable` result omits that field and
  contains no guessed activity. A missing session or a failed initial storage
  read uses watermark zero and leaves other members unaffected. Clients must
  reject stale or foreign results. These reads do not advance the journal
  cursor or pulse the board.
- `GET /api/v1/studio/repositories`, `/api/v1/studio/issues`,
  `/api/v1/studio/issue` and `/api/v1/studio/lody-catalogues` serve the bundled
  Studio page. They read GitHub and Lody through a disposable cache and change
  neither. `refresh=1` requests a new read, subject to a provider's retry
  delay. An unknown repository or issue returns HTTP 404. A failed read returns
  the last cached data marked `stale`, or HTTP 503 when none is cached. While
  `lody-catalogues` waits for the shared Lody allowance, it returns HTTP 200
  with `errorCategory` set to `deferred` and a `refresh` object that holds
  `completed`, `total` and `retryAfterSeconds`. Ask again after that delay,
  without `refresh=1`, until `refresh` is `null`. A null `syncedAt` means that
  no complete snapshot exists yet, so empty lists prove nothing. The
  `studio_lody_catalogues` MCP tool returns the same fields. These routes can
  change with the page.
- `GET /api/v1/interface-state` returns the browser's decoded density and
  presentation, for example `{"density":"overview","presentation":"panorama"}`.
  Missing, expired or invalid signed cookies return those defaults with HTTP
  200. `POST /api/v1/interface-state` accepts `application/json`, returns the
  validated pair and sets the signed MessagePack cookie. Send both fields to
  retain both selections: an omitted field uses its default, rather than its
  previous cookie value. Density accepts `overview`, `compact`, `balanced`,
  `roomy` or `comfortable`; presentation accepts `panorama`, `matrix` or
  `list`. Malformed bodies, unknown fields and unsupported values return HTTP
  400; bodies over 1,024 bytes return HTTP 413, and other content types return
  HTTP
  415. The cookie is browser-local and does not modify journal data. Snapshots
  also return the restored pair in `interfaceState`.
- `GET /api/v1/lody-usage` accounts for Lody work by operation. `starts` counts
  commands, and `completed`, `failed` and `refused` count their results.
  `deferred` counts requests that waited for the shared allowance and `reused`
  counts answers from a cache. Neither starts an online command, although a
  reused `session.list` can run Lody's offline listing. The totals cover the
  collector and server together since `countedSince`. `optionalAllowance` holds
  the hourly limit on optional checks. Compare its `measuredStarts` with
  `chargedStarts` to see how many charges are measured. `roomRefusals` counts
  the warnings in which Lody refused a session to an attached observer, so one
  session can count more than once. `workspaceRefusals` counts the times that
  Lody refused the whole workspace. `transferredBytes` is always `null`,
  because Ishiban measures only its optional checks. The `lody_usage` MCP tool
  returns the same body. An unreadable count returns HTTP 503.
- `GET /health` checks API process liveness. `GET /ready` checks the local
  database. Neither endpoint claims the Lody source is connected.

A replacement database can invalidate a cursor. The stream then sends
`reset_required`, and the browser takes a new snapshot. Malformed or foreign
workspace observations stop the affected collector generation; they are not
silently dropped. Observer timestamps must be nonnegative epoch milliseconds
within the JavaScript date range (at most 8,640,000,000,000,000). Older stored
values outside the date range display **Timestamp unavailable** in the
inspector while the session evidence remains visible.

## Understand the proof of concept's limits

Lody provides current materialized evidence, not a replay of every historical
transition. Transitions missed while the collector was offline cannot be
recovered from an Ishiban-local cursor, though on reconnect the collector runs
bounded targeted `lody session observe` refreshes for earlier-generation active
sessions whose catalogue row now reports `idle`, replacing stale `running`
projections with synced persisted turn outcomes once verified. A reconnect
waits for a fresh catalogue before attempting these targeted reads. They go
through the queue that [checks quiet sessions](#checks-on-quiet-sessions), one
at a time, about a minute after the catalogue reports the session idle. The
wait is longer when many sessions are due. Temporary read failure retains the
last-known state, and the session is checked again later. If the catalogue
changes during a targeted read, the check stops, its result is discarded, and
the next check fetches fresh evidence. A targeted read that omits the latest
turn cannot clear a previously recorded failed outcome. The collector keeps
that state until a later read supplies enough evidence. The session catalogue
is not a complete repository or work-item inventory. GitHub enrichment is
periodic, and the application does not evaluate CI, review approval, issues, or
dependencies. The collector attaches its observer before GitHub enrichment so a
slow PR lookup does not delay observation. Failed enrichment can leave
associations stale while live session updates continue. If GitHub reports a
rate limit, Ishiban keeps the PR details already returned and stops requesting
more batches for that lookup. Missing details can appear on a later refresh.

If catalogue refresh encounters a temporary SQLite storage error, it retries
with delays from one second up to 30 seconds while observation continues. It
reports a warning when storage accepts writes and clears it after successful
reconciliation. Initial retries retain the quiet startup baseline, so recovery
does not turn initial catalogue data into a flood of update pulses.

Observation writes use the same capped retry delays. The collector retains a
received event until its journal write succeeds, then continues with the next
record. Retrying an uncertain commit does not duplicate the event. Stopping the
collector cancels a waiting retry even if storage cannot record final health.

Generation starts and disconnection records also retry temporary storage
failures before observation or reconnection proceeds. If cancellation happens
before a generation acknowledgement, the collector logs a warning and leaves
the last recorded health unchanged instead of writing under a stale generation.
That last state may remain visible until the next start; no observer is started
under an unconfirmed generation. Reconnecting does not recover upstream events
missed while disconnected.

An incomplete refresh shows `Catalogue incomplete; associations may be stale.`
The board retains known sessions omitted from the page. Sessions on the page
can receive fresh evidence. Wait for a complete refresh before relying on the
full set of associations.

`Catalogue response is malformed.` means the collector could not decode a
catalogue. It cannot use that response to update the board. Check the Lody CLI
version and workspace selection before retrying startup. During a periodic
refresh, the collector retains existing data and retries.

A message such as `Observer unavailable (OSError); reconnecting.` identifies a
source failure outside the observation protocol. The collector keeps the last
known state while reconnecting. If the warning persists, check the source
process and connection. The warning omits private error text.

When Lody reports a problem with one session room in the observer stream, such
as a Streams rate limit, the collector keeps observing. **Latest source error**
shows the report's headline plus any safe HTTP status and recognized error
code, for example
`Lody observer error: Streams sync failed: server_error (HTTP 429, rate_limited)`,
updated at most once a minute; the next catalogue refresh clears it. Request
identifiers, room IDs, session IDs, URLs, and arbitrary upstream text are
discarded. Lody retries the room itself, so the board keeps updating.

If Lody then ends the observer, the collector shows **Disconnected** with that
summary followed by `observer exited`, and logs
`Lody refused the observer; reconnecting in … s.` It waits at least a minute,
and up to fifteen, before reconnecting, because each reconnect re-joins every
session room and renews the rate limit. During that wait the collector pauses
individual session probes and runs Lody catalogue polls with `--offline`
(reading only Lody's local cache with zero Streams egress) at most once every
five minutes, even across repeated refusals. Sources without an offline cache
skip the poll instead of falling back online. Cached or skipped polls keep
health **Disconnected**, preserve previously known sessions, and never count as
recovery; other configured sources keep progressing. Online work also waits for
the shared workspace budget after a new observer becomes ready.

When an installation adds other providers, the board shows their aliases,
health, generations and latest errors alongside the primary source. Each source
can report `online`, `connecting` or `offline` beside its lifecycle state.
**Connection** describes the browser’s link to Ishiban. A disconnected provider
keeps its last known sessions. A provider configured against a different
workspace shows `disabled` with a diagnostic, even if its previous run ended
while following. Restore its original workspace or use a new provider instance
for the new workspace. Other providers can still update. A reconnect
establishes a quiet baseline only for sessions owned by the reconnecting
provider. The standard command still starts one Lody observer.

During validation of the `leynos` workspace, the upstream Lody observer used
approximately 4.4 GiB of resident memory after hydration; the collector and API
used roughly 90 MiB each. These are single-run observations, rather than
capacity guarantees. Stop the collector when observation is no longer needed.

The local journal is append-only with no retention policy. It contains private
session titles, repository associations, PR metadata, and observation evidence;
keep the resolved state directory private and out of Git. No authentication
tokens or transcript bodies are written to the browser or journal. Access
beyond loopback needs an explicit authentication and transport-security design
before deployment.

## Quality Gates

Install Bun 1.4.x and Node.js 24 or 26 before running the combined quality
gates. CI pins Bun 1.4.3. JavaScript tooling dependencies are installed
automatically from `bun.lock` when a JavaScript gate runs. `make install-js`
can install them separately without creating the Python environment.

Before the first quality-gate run, initialize Git at the generated project root
with `git init`. Python source discovery and Markdown table formatting use Git
repository metadata.

Generated projects use `make all` as the standard local quality gate. It runs
these targets in order:

- `build`: create the local virtual environment and install development
  dependencies with `uv sync --group dev`.
- `check-fmt`: check Biome formatting for JavaScript, TypeScript, CSS, and JSON,
  Ruff formatting for Python sources and, when Rust is enabled, `cargo fmt` for
  the Rust extension.
- `lint`: run `lint-python`, Biome, type-aware Oxlint, and, when Rust is
  enabled, `lint-rust`.
- `typecheck`: run `ty check` and TypeScript with no emitted files.
- `test`: run pytest, Bun tests, and, when Rust is enabled, Rust tests.
- `spelling`: regenerate `typos.toml` and check repository-wide spelling.

Run `make markdownlint` separately to lint Markdown and run the same spelling
gate. Run `make audit` separately to check dependencies with `pip-audit`,
`bun audit`, and, when Rust is enabled, `cargo audit`.

`make fmt` applies both Python and JavaScript formatting plus Markdown table
formatting. For JavaScript-only work, use `make fmt-js`, `make check-fmt-js`,
`make lint-js`, `make typecheck-js`, and `make test-js`. The
[developers' guide](developers-guide.md#typescript-tooling) explains the rules
and checked source directories.

The Python baseline and minimum supported version are both `3.14`.

Git discovers Python sources from tracked and untracked files, including hidden
action directories. `lint-python` runs Ruff 0.16.8 and Interrogate for 100%
docstring coverage, followed by the pinned base Pylint (`PYLINT_VERSION`). It
uses the interpreter selected for the baseline:

uv-managed CPython 3.14 (`PYLINT_PYTHON`)

The base sweep keeps `syntax-error` enabled, so a module that the interpreter
cannot parse fails linting rather than being skipped.

The DF12 Python Lints v0.4.0 Pylint plugin adds its configured project rules.
DF12 Pylint, Ambrleaks, Skylos, Vulture, and the duplication detector run as
isolated tools on Python 3.14. Ambrleaks checks `tests/`; Skylos checks the
repository, and Vulture checks test helpers. The duplication gate installs its
pinned Nose detector with the shared verified installer before checking
duplication families. `make lint-actions` validates GitHub Actions sources with
actionlint, action-validator, yamllint, and shellcheck.

Ruff and `ty` run as isolated tools on Python 3.14; `ty` is pinned to 0.0.56.
The Makefile pins mdtablefix to 0.6.1 for Markdown table formatting. CI
installs these CLI tools and runs `make markdownlint`.

The spelling target regenerates `typos.toml` from the live shared dictionary
and the `typos.local.toml` overlay on every run, so `typos.toml` is never drift
checked in continuous integration. Run `make spelling` directly when updating
documentation; commit the regenerated `typos.toml`. An ignored local cache
remains usable when the shared source is temporarily offline.

Pytest discovery is limited to the top-level `tests/` tree. Keep generated
project unit tests there rather than in package module directories or
`unittests/` subdirectories. Ordinary `make test` runs pytest through xdist;
the CI coverage lane runs SlipCover serially so Alembic migration hits remain
visible.

When the Rust extension is enabled, `lint-rust` runs:

- `cargo doc` with warnings denied;
- `cargo clippy` with the generated Clippy configuration; and
- Whitaker with `whitaker --all`.

The generated Makefile never installs Whitaker; it fails with a clear error
when the wrapper is missing. Install it yourself with `whitaker-installer` (see
<https://github.com/leynos/whitaker>) before running local Rust linting.

## Dependency Auditing

Run `make audit` to check generated project dependencies for known
vulnerabilities. Ishiban also runs `bun audit` against its JavaScript lockfile.
All generated projects run `pip-audit` against the Python environment created by
`uv sync --group dev`. CI skips `make audit` for Dependabot pull requests; a
weekly scheduled audit on the default branch is the compensating control.
Rust-enabled projects also run `cargo audit` from the `rust_extension` crate
directory.

## Scheduled Mutation Testing

The `.github/workflows/mutation-testing.yml` workflow runs mutation testing
daily at 09:30 UTC and can also be started manually from GitHub Actions. Adjust
the generated cron schedule to stagger it against other repositories.

For projects whose minimum Python version is 3.13 or newer, the workflow runs
mutmut against `ishiban/`. The Python mutation job is omitted for older
baselines because the shared workflow helpers require Python 3.13 or newer.

## Rust Test Behaviour

Rust-enabled projects use `cargo nextest run` when `cargo-nextest` is
available. If `cargo-nextest` is not installed, the generated `test` target
falls back to `cargo test`. Rust documentation tests still run through
`cargo test --doc`.

If cargo is missing from the local environment, generated Rust test targets
fail early with a clear error instead of falling through to an unusable `cargo`
invocation.

## Local GitHub Actions Validation

The generated Makefile supports optional local workflow validation using
[`act`](https://github.com/nektos/act). When `act` is installed and Docker is
available, pass `WITH_ACT=1` to the `test` target:

<!-- tested-example: act-validation -->
```bash
make test WITH_ACT=1
```

This sets `RUN_ACT_VALIDATION=1` for the pytest invocation, enabling the
act-based integration tests that run the generated CI workflow locally. Omitting
`WITH_ACT` (or setting it to `0`) skips act validation; the rest of the test
suite runs unchanged.

## Cleaning Local State

Run `make clean` to remove local build and cache outputs, including `.venv`,
`.uv-cache`, `.uv-tools`, Python cache directories, coverage outputs, and Rust
`target` output when the Rust extension is enabled.

## Open the original session and inspect failures

The inspector's **Open in Lody** link opens the selected real session in its
configured workspace. A configured workspace slug supplies the web link. A
child tab named `.` or `..` can appear in a web query, but neither value can
identify the root in a URL path. When only the workspace ID is available, the
`lody://` link opens the Lody app. Native links require session and workspace
IDs containing only ASCII letters, digits, underscores and hyphens. Lody
accepts at most 8,192 characters in a native link. If these checks fail, the
session remains visible without a native link. Synthetic demo sessions have no
external session link. Middle-clicking a real task mark offers the same
destination without selecting the task or opening the inspector.

Failed latest turns include a **Last turn error** section. Supplied error text
is displayed as plain text, with long messages bounded and scrollable. If Lody
omits the diagnostic, the inspector states: “Lody did not provide error details
for this turn.” The installed CLI currently emits failed outcomes without the
underlying provider error message; its visible-history command also omits that
message. Ishiban does not infer errors from assistant prose or collector health.

## Saved interface state and unknown activity

If a session's original provider is offline, its saved projection remains
visible. Live details may be unavailable. Ishiban never looks up the same
session ID on a different provider to fill a gap. If the provider reconnects
during a collector read, Ishiban discards the old result and can refresh the
session in a later read.

In live mode a signed cookie saves density and presentation. New windows in the
same browser profile restore the last saved choices; the footer explains the
cookie's use and reports save failures. Search, selection and filters remain
local to each window. Clearing the cookie returns the controls to Overview and
Panorama.

When returning from demo mode, the live board keeps any edit still saving when
it requests the snapshot. If that request fails and the save finishes before
the retry, the board can restore newer choices saved in another tab.

Unknown activity is enriched by `ishiban collect` after catalogue data is
available. Verified persisted observations are written to the journal and
labelled “Collector enrichment; journalled”. `ishiban serve` does not perform
proactive activity or family-recency sweeps. Only activity is checked
automatically. Marks becoming visible in the browser do not start reads.
Bounded on-demand activity and recency API routes remain available to callers.
Quiet enrichment updates the board without a pulse. Inspector metadata lookups
remain bounded on-demand reads.

Collector enrichment writes verified observations to the append-only journal,
so they survive page refreshes and API or collector restarts as journalled
activity. On-demand activity observations and their supplied error details are
stored separately in the local SQLite sidecar
(`observatory.sqlite3.activity.sqlite3`), shared by windows viewing the same
workspace. Newer execution evidence replaces them; metadata or unknown startup
snapshots retain them. The displayed observation time describes when the
runtime facts were read.

To clear only on-demand sidecar observations, stop the API and collector, remove
`observatory.sqlite3.activity.sqlite3` from the resolved state directory, then
restart both processes and refresh the browser. This does not remove or reset
journalled collector enrichment; the collector owns that activity and will
continue to display it. The resolved directory is `$XDG_STATE_HOME/ishiban` or
`~/.local/state/ishiban` by default, and the explicit `--state-directory` when
one was passed. Previously lost browser-only results need to be collected again.

The inspector uses the session's persisted primary PR as its linked heading,
followed on the same line by its number in grey, with the session title
underneath. When no primary is recorded, it uses the top PR in the stack. A
prerequisite can be the heading when it is the persisted primary, for example
while stack enrichment is incomplete; otherwise a dependent PR that would merge
last takes precedence. When former stack relationships are unavailable, an
active PR takes precedence over merged prerequisites. Missing PR names,
including already merged PRs, are loaded on demand. If a title refresh times
out, the inspector still tries its cached read before the overall lookup
deadline. Titles are preserved as written; an issue reference in the title is
distinct from the PR link's number. PR links also show a muted `#123`-style
number. Inspector links are underlined on hover.

The inspector's PR target row shows the primary PR's base branch and whether it
differs from the repository default branch. When the default branch is unknown,
the row names `main` as the assumed fallback and marks it as assumed.

The board groups sessions by `parentSessionId`, showing one entry for each
family root. The root supplies the PR, branch, title, and workflow context; the
selected tab supplies its own title, activity, error, agent details, and copied
public session ID. The inspector keeps the root session route and adds
`?tab=session:<selected-session-id>` when a child tab is selected. Search
matches member session IDs and titles. Board counts and PR-workflow filters
count families. See [ADR 007](adrs/adr-0007-session-tab-families.md) for
recency and selection details.

The read-only `/.json` dashboard export applies the same tab ordering,
including fractional timestamp precision and valid time-zone offsets, so its
activity, counts, and Lody link refer to the tab selected by the board.

The collector checks history for members of multi-session families in bounded,
rotating sweeps. Until a member has a confirmed result for its current
execution and catalogue message evidence, family tab selection can remain
provisional. Browser visibility and scrolling do not start reads or allocate
lookup capacity. An unavailable result leaves the member eligible for a later
collector sweep; other members continue to update independently. New execution
or message evidence invalidates an older confirmation while retaining its
last-known history as fallback ordering evidence.

The inspector keeps your selection as the board discovers related tabs.

Archiving the root hides the logical task, including any child tabs Lody leaves
unarchived. **Include archived and removed** reveals those families. A removed
root catalogue record does not hide a child that is still present.

After updating a source build to one with family support, restart both the API
and collector so the new routes and parent metadata are loaded. Existing stored
session data remains compatible; the added parent and creation-time fields are
optional and nullable. This is a source-build note, not a release compatibility
contract.

**Copy session ID** copies the public Ishiban identifier. For the original Lody
provider, that identifier also works with `lody session show <id>`. Other
providers can have a different external ID. The copied value is never the
provider’s ACP conversation ID.

The inspector takes the session's configuration from the latest catalogue that
the collector stored. It asks Lody instead for a removed session, or if the
catalogue names no configuration. It takes the configuration's name from
Studio's dispatch choices if they are less than a day old. Lody is asked only
for what these sources lack. A name read from Lody is kept for an hour and
serves every session that uses the configuration, so a renamed configuration
can show its old name for just over a day. If the shared Lody limits delay the
name, the inspector shows **Name unavailable**. Open the inspector again later
to complete it. Configuration secrets are never requested.

Demo sessions disable copying. If a session identifier is `.` or `..` in the
Lody link path, the inspector shows an unavailable-link notice instead of
opening a different destination. Its copyable ID remains available. A selected
tab carried in the web link's query keeps its exact ID. Resolved on-demand
activity survives metadata-only collector refreshes and reconnect snapshots;
newer execution evidence still replaces it.

### One collector for each workspace

For one user on one computer, only one collector can observe a workspace, even
if a second collector uses a different `--state-directory` or another name for
the same workspace. The second command stops and names the process and state
directory of the first, which continues unchanged. A second collector with the
same state directory also stops, but without naming the first. Serve that state
directory, or stop the first collector. A new collector can start as soon as
the first stops or crashes. After a crash, the old observer process can stay
attached beside the new one until it next has something to write. In a quiet
workspace, that can take a long time. Look for a leftover
`lody session observe` process and stop it. Collectors for different workspaces
can run together.

A collector with a new state directory must first read the catalogue. If the
shared Lody limit defers that read, the command stops and says that another
collector may already observe the workspace. If a wait would help, it says how
long.

Ishiban cannot see collectors on other computers or under other users, or those
with a different `XDG_STATE_HOME`. To observe one workspace twice on purpose,
use a separate `XDG_STATE_HOME`. Each copy then has its own Lody limits, and
both transfer the full stream.

### The hourly limit on optional checks

The collector's optional checks share an hourly allowance for each workspace.
They cover quiet sessions, automations, schedules and idle confirmations. The
default is 10,000 kB received in any rolling hour, which is about 118 typical
checks of idle sessions or 59 of sessions in an unknown state. A few checks are
far larger, because Lody first downloads a session that it has not stored. One
such check can pass the limit, and later checks then wait for up to an hour.
Change it with `ishiban collect --optional-lody-kilobytes 50000`. Zero stops
these checks.

The automation and schedule lists are small and show background work, so they
go first. When one is due, other checks leave it the next slot. The catalogue
refresh waits up to 40 seconds for both lists. They still start when the
allowance is used up, which can add about 340 kB an hour to it. Cooldowns and
the minimum time between commands still apply, so a list can miss a refresh.

The allowance never limits live observation, the session catalogue or anything
requested from the board or MCP. Those still obey Lody's cooldowns and the
minimum time between commands.

When the allowance is used up, the board keeps the last known facts, which can
then be older than usual. Checks resume as earlier ones leave the hour. The
operation or session that has waited longest goes first. `optionalAllowance` in
[`/api/v1/lody-usage`](#inspect-the-read-api)
shows the total as `chargedKilobytes`. Its `availableAt` says when the
allowance next opens. A cooldown or the minimum time between commands can still
delay a check after that.

On Linux, Ishiban measures each optional check from outside Lody and charges
what it received. Elsewhere, or if a measurement fails, it charges a typical
size instead, so a large download can go unnoticed. The largest cost,
connecting the observer, is outside this limit. See
[Lody egress](lody-egress.md).

### Checks on quiet sessions

The collector asks Lody about a session on its own only when the session has
been quiet. All attached providers share the same order and pace.

- A session joins after ten minutes without an update or a check. The session
  that has waited longest goes first, after any finished turn that is ready for
  its check.
- Across all attached providers, at most one read starts in any ten seconds,
  including after a restart or a reconnect.
- After each check that finds nothing new, the next wait doubles, up to one
  hour. The wait stays at ten minutes while native background work keeps the
  **Awaiting background** label.
- If a check of an unknown session fails or takes longer than 45 seconds, the
  collector tries again after two minutes. That wait also doubles after each
  failure, up to one hour. A failed background check or stale-session repair
  keeps its ordinary schedule. Neither failure triggers an extra two-minute
  retry.
- If Lody says that a session's state is unknown but its last turn completed,
  the board shows the session as idle. Lody has not confirmed that state.
- If Lody says that the state is unknown and no completed turn explains it, the
  collector does not ask again until the session changes, even after a restart.
- A session is also checked about a minute after a turn finishes. This
  includes a turn that finished while the collector was not connected, if the
  session list reports the session idle and its last message is recent. The
  collector cannot tell when an older one finished, so it skips that check. If
  the provider is away, the check waits for it.
- An idle session leaves the queue a day after its last message, unless
  Lody's own background work still keeps the **Awaiting background** label.
  Schedules and automations also show that label, but they come from the
  session list and need no check. If an older session is used again, it still
  gets the one check after its turn finishes.
- Archived sessions are never checked.
- A room refusal leaves the last known activity in place. Affected reads
  are unavailable. Healthy rooms keep updating. The warning omits room
  identifiers and error detail.

### Shared Lody read limits

The collector, web interface and MCP tools share one local allowance. Allow at
least ten seconds between online commands. A workspace rate limit pauses new
reads for at least five minutes, even after restart. Repeated refusals increase
the wait. One successful read begins a gradual recovery. Time spent connected
does not count as recovery. During a pause, a lookup can return unavailable
while previous results remain visible.

The collector uses live observations and checks local metadata at most every
five minutes. It uses Lody's local session list, with any changed titles,
message times and new sessions, as long as that list still has every session
from the last online check. Otherwise earlier associations remain visible until
the next online check. After success, catalogue checks wait an hour, automation
checks wait 15 minutes and schedule pages wait ten minutes. The collector no
longer opens history to scan every family. Family selection can remain
provisional until fresh evidence becomes available. Explicit recency requests
remain available through the API and MCP.

Studio asks for Lody choices only when a control needs them. Move to **Agent
role**, **Machine**, **Agent config**, **Project** or **MCP servers** by
keyboard or pointer to load them. Browsing issues, reading a roadmap, editing a
draft and copying a prompt start no such read. If a read fails, move to another
control and back to retry. **Refresh data** asks Lody for new choices only
after a control on the page has used them.

Studio needs five Lody lists before it can offer a new set of machines, agent
configurations, roles, projects and MCP servers. It reads them one at a time as
the allowance permits, so a first load takes about a minute. The page shows
`Reading Lody choices · 2 of 5` and updates when the set is complete. Until
then it keeps the previous complete set and its original read time. **Refresh
data** joins a refresh that is already running and cannot shorten a pause.

Command counts are not traffic. See [Lody egress](lody-egress.md) for measured
costs. Connecting the observer transfers far more than any single lookup, so
avoid restarting the collector without need.

See the [shared budget](adrs/adr-0023-lody-admission.md) for recovery,
measurement limits and the effect of authentication failures.

Restarting the collector establishes a fresh pulse baseline. Replayed metadata,
unchanged runtime facts and on-demand enrichment do not pulse. Meaningful task
changes received after startup continue to pulse. During the initial catalogue
enrichment attempt, the collector remains `catalogue_ready`. Activity updates
remain visible without pulses until that attempt finishes or reports a metadata
warning.

API warning categories distinguish capacity, deadline, CLI, protocol and
storage failures. A `partial` PR-title warning retains known sibling titles
while some requested titles remain unavailable. Diagnostic messages omit source
payloads and provider error text.

`ishiban collect` and `ishiban serve` write diagnostics to standard error. Each
line starts with the part of Ishiban that wrote it and a level, for example
`ishiban.studio_service [WARN] Studio GitHub sync unavailable category=deadline`.

Press Ctrl+C to stop either command, or send it `SIGTERM`. An open board or
Model Context Protocol (MCP) client does not delay `ishiban serve`, and neither
command prints a stack trace. A second signal ends the command at once and may
lose its last diagnostic lines. Any other failure still prints a trace.

| Command                          | Signal    | Exit status             |
| -------------------------------- | --------- | ----------------------- |
| `ishiban serve`                  | Ctrl+C    | 0                       |
| `ishiban collect`                | Ctrl+C    | 130                     |
| Either, in the first second      | Ctrl+C    | Ended by `SIGINT`       |
| `ishiban collect`, second Ctrl+C | Ctrl+C    | Ended by `SIGINT`       |
| `ishiban serve`, second Ctrl+C   | Ctrl+C    | 0, or ended by `SIGINT` |
| Either                           | `SIGTERM` | Ended by `SIGTERM`      |

A shell reports "ended by `SIGINT`" as 130 and "ended by `SIGTERM`" as 143. If
the command has almost stopped, a second Ctrl+C may not change its status.

Both commands write their remaining lines before they stop. If a pager or a
pipe stops reading, they wait for up to about nine seconds and then stop
without the rest. They then try to write
`Diagnostic records abandoned at shutdown`, which appears only if standard
error can still accept a line. Its `root_dispatch_dropped` value counts only
the records the root logger refused to pass on. Even a zero value can mean
lines are missing. The standard error handler can drop lines when its queue of
1,024 records fills or leave lines unwritten at shutdown.

## Turn a roadmap task into a prompt

Choose **Roadmap → Prompt** or open `/studio/roadmap`. Select a linked
repository with GitHub App contents access. Ishiban tries `docs/roadmap.md` on
the default branch, then `roadmap.md`. Put the same `mapsplice` executable with
version 2, 3 or 4 JSON export on both commands' paths.

With GitHub enabled, `ishiban collect` starts checking accessible linked
repositories before the page opens. It waits five minutes between passes,
checks for GitHub push events and periodically rechecks the default branch in
case an event was missed. A push to another branch cannot replace the
default-branch document. Reopen the page to read the latest collected copy. The
collector does not replace a draft on an open page. If Lody or GitHub is
unavailable, collection pauses for any repository it cannot verify and resumes
where it stopped.

A recent cached document opens without a GitHub lookup. A cold or expired
entry, an explicit refresh or a changed exporter triggers a check on demand.
The server can therefore still load roadmaps when the collector is stopped or
runs with `--no-github`. Without `mapsplice`, the page offers a simpler
numbered checkbox outline and the original Markdown. Returning to the same
source revision through the repository picker restores the selected task and
edited briefs. A changed roadmap source starts a new draft. Tasks with the same
number retain separate edits. Selecting a duplicate keeps that row selected
when the address updates. A fresh link to a shared number selects its first
occurrence, regardless of the previous selection.

### Compare projects and inspect progress

On the first visit the page prefers a cached structured roadmap. Later visits
reopen the last accessible project in this workspace. This browser also
remembers the ledger, graph or JSON view, the task and project status filters,
**Open only**, and each project's dependency revision choices. Search text and
drafts stay on the current page. Demo choices are separate and temporary.

Use Back and Forward to retrace project and task selections. Share the current
selection by copying the address, for example
`/studio/roadmap#leynos/weaver/12.1.1`. A link to a specific available
repository overrides that default. Markdown outlines keep the catalogue, task
list and inspector in the same columns as the structured view.

Use **Hide roadmaps** to exclude categories from the dropdown. Press a pill
again to restore the category. Hiding the current project leaves its document
and drafts open. Each project gets at most one category.

- **Ready** takes priority whenever an actionable task has no linked session.
- **In flight** means all actionable tasks have linked sessions. A session
  counts until it is archived, even while its agent is idle between turns.
- **Blocked** means every remaining task has an unmet prerequisite.
- **Complete** means all numbered tasks are done.
- **Unavailable** means collection found no roadmap.

Uncached and Markdown-only projects remain visible. Unverified external
prerequisites alone cannot establish that a project is blocked.

Right-click a task in the structured ledger or dependency graph, or focus it
and press Shift+F10. The ledger also has a **•••** button. Each copy has its
own notification. Notifications stack and can be dismissed individually. Open
the source line on GitHub, copy the original entry with its phase and step
headings and introductory text, or open its linked in-flight Lody session.
Opening the menu checks `docs/execplans` on matching task branches first, then
on `main`. For task `1.2.3`, names such as `1-2-3-deliver.md` and
`1.2.3-deliver.md` match. The grey lookup message disappears when no plan
exists. A warning indicates that the lookup failed. GitHub links use the
checked commit. Press Escape to dismiss the menu.

Expand **Repository progress** to compare projects. The picker shows cached
totals without requesting each roadmap. **Open roadmap** means there is no
cached summary yet. **Markdown only** marks a roadmap that Mapsplice could not
structure. **Unavailable** marks a missing document. Reopen the page after
collection to see updated totals. Choose a row to return to that project. The
percentage counts completed tasks divided by all tasks. Nested details do not
add to the denominator. The catalogue shows the same figures for each phase and
the task count for each step. A numbered detail retains its own source checkbox
state, so a finished detail satisfies a prerequisite even while its parent task
remains open.

Choose a phase or step to jump to it. The structured ledger keeps the question,
success criteria and subtasks together. Each checkbox keeps its notes, even
without a number. Closing notes follow the tasks or steps they describe.

Search by title, number, hypothesis, trailing note, table header or cell. A
phase or step match also shows its tasks. Choose **All** to include sections
with notes but no tasks. A phase stays visible when any step matches, even if
the matching step contains only notes. A readiness filter hides sections
without tasks because they have no task status.

Select a task to inspect what it requires and what depends on it. **Dependency
Graph (DAG)** places dependent tasks in later columns. Solid arrows mark
satisfied prerequisites. Dashed arrows mark unmet ones. Its legend identifies
task states, and the selected task and connected arrows are emphasized. A task
that requires itself shows a loop beside its box. Select a graph box with a
pointer or keyboard to inspect it in the ledger. Referenced phases, steps and
numbered details also appear as graph boxes and can be inspected from their
ledger anchors. **Canonical JSON** shows the original export, and the footer
names its Mapsplice format version.

The page reads Mapsplice export format versions 2, 3 and 4. Version 3 exports
tables written in phase and step content. They appear in the ledger and, with
their column headers, in the inspector. Notes written after a step's last task
or a phase's last step, such as a deferred-scope table, appear beneath them. An
installed Mapsplice that still exports version 2 keeps working without tables.
Install a current Mapsplice to see them.

Version 4 adds external prerequisites. Link the upstream repository in the same
workspace. For example, `OrthoConfig` matches `ortho-config` regardless of
case, hyphens, underscores and dots. The name must identify one other linked
repository. In **Structured Ledger** or **Dependency Graph (DAG)**, choose
**main HEAD** (the default) or **Latest release** for each project. The latter
uses the tag of GitHub's latest published release. Follow the commit link to
check the exact source. Choices carry across both views while the page is open.

Select a task to see which upstream tasks remain open. A section covers its
tasks and a range includes both ends in roadmap order. If a repository, release
or anchor is missing, the prerequisite stays **unverified**. Any known open
prerequisite still blocks the task. Completed tasks keep their checkmarks. A
numbered detail counts when the requirement names it as an end of its range, or
when the range does not include the detail's task. Otherwise the task's own
checkbox decides. External tasks never count towards local progress.

When a session in the selected repository uses a generated branch beginning
with a task number, the ledger links it to that task even if the session title
omits the number. An otherwise ready task then shows as in flight. Blocked and
completed tasks keep their existing status. Only a number present in the
current roadmap can link. Similarly numbered tasks remain separate.

Checkboxes are read-only and show completion in the source roadmap. Click
anywhere on a task, including its checkbox, to inspect it. Select a
**Requires** link to jump to the prerequisite. Keyboard users can focus the
task title and press Enter or Space.

In the structured ledger, steps whose tasks are all complete start collapsed.
An empty step stays expanded. Click a step heading, or focus it and press Enter
or Space, to show or hide its contents. The heading keeps the step number and
full task count when closed. Counts use the full roadmap even after filtering.
Step choices persist for each project and roadmap while the page is open,
including across visits to the graph or JSON view. Selecting a step in the
catalogue opens it. Following a link to a task or nested detail opens its step
on return to the ledger.

Right-click a step heading, press Shift+F10 while it is focused, or use its
**Actions for step** button to copy the full step with the phase heading and
introduction. The copied Markdown comes from the selected roadmap revision and
includes hidden tasks, nested details, prerequisites and trailing notes. It
keeps headings inside fenced examples and excludes neighbouring steps. If the
phase or step number is ambiguous, the menu shows **Step source unavailable**.
If clipboard access fails, the notification provides the same full excerpt for
manual copying. It stays open until dismissed or replaced by another failed
copy on that page. Opening the menu preserves the selection and step expansion.

### Find work that unlocks other tasks

Turn on **Unlock potential** in the ledger or dependency graph. Warmer task
rows and graph nodes indicate higher scores. Each coloured task also has a
number. The inspector lists the five highest positive scores across the
portfolio. The browser and MCP break ties by the full task identifier
(`owner/repository/number`) in ascending Unicode code point order. For example,
`acme/Foo/1.1.1` precedes `acme/bar/1.1.1` in every locale. Follow a link to
inspect a candidate, or expand the lists of affected tasks. The browser
remembers the overlay and selected outlook.

- **Immediate** (default) counts open tasks that would become ready after
  completing this one task now.
- **Ambitious** adds later tasks that could become ready after completing
  each newly available task in turn. No independent blocker can remain.
- **Ikarean** also credits tasks that need other work. Each outside blocker
  halves the credit. Later tasks inherit the lowest credit among their incoming
  branches before applying any new discounts.

For example, suppose completing A makes B ready. Completing B makes C ready and
leaves D waiting for one unrelated task. A scores 1 in Immediate, 2 in
Ambitious and 2.5 in Ikarean. Two paths to C still count C only once.

Only ready and in-flight tasks are candidates. The overlay includes the open
roadmap and accessible structured roadmaps in the collector cache, including
projects hidden in the picker. `ishiban collect` fills that cache. Requirements
on other projects need a Mapsplice `format_version` 4 export. The current
document uses the selected upstream revisions. Other projects use cached
default branches. Completing a task on a branch cannot change an existing
release. Missing evidence and unresolved cycles do not earn credit, and neither
does any task that waits on one. Scores describe dependencies, not estimates of
effort, urgency or delivery dates.

### Prepare a task brief

Select a task and choose **Draft prompt** to jump to its editable brief. Choose
a template, edit the text, and copy the prompt or Lody command. The ledger
remembers the selected task, scroll position and edited briefs while switching
between unchanged projects on this page. **Reset template** clears the current
edit. Drafts survive a data refresh while the roadmap source is unchanged.
Leaving the page clears them. Ishiban never runs the commands.

The ledger excludes archived and removed sessions. It shows activity when a
session's branch, title or pull request title matches a current task anchor in
the repository. **Parent session** offers only those whose Lody identity is
known in this workspace, as in Issue → Prompt.

The draft shows prerequisites from the structured roadmap when it is available.
The Markdown fallback reads each task's own `Requires` clauses and keeps its
source excerpt intact, including nested detail text.

To prepare one brief for a whole structured step, select its heading and use
**Draft full step prompt** in the inspector, or choose **Prepare step prompt**
from the heading's context menu. The editor identifies the project, phase and
step, and shows the original Markdown. Its preview includes every task in
source order, including completed or filtered tasks and tasks inside a closed
step. An empty step has an empty `tasks` list. Missing source blocks produce an
explicit unavailable message. Step drafts have their own edit and reset state
within the selected project and roadmap revision. They never start a session.
The Markdown-only fallback explains that full-step prompts need a structured
roadmap export; its single-task drafts remain available.

The same template bank, project YAML and document references apply. The
project's selected template stays selected. A task-only template reports that
it needs a task; choose **Step overview** or edit a template for step facts.
The **Step overview** example iterates over the full list. To build a similar
template, put `{% for item in tasks %}`, `{{ item.block }}` and `{% endfor %}`
on three consecutive lines. Each iteration includes the task and its original
checkbox.

`step.number`, `step.title`, `step.question`, `step.phaseNumber`,
`step.phaseTitle`, `step.markdown` and `step.tasks` describe the selected step.
`tasks` holds each task's `number`, `text`, `block`, `checked`, `path` and
`sections`. `phase.number` and `phase.title` describe its parent;
`roadmap_excerpt` holds the exact phase introduction and full step Markdown. The
`block` includes nested details and written prerequisites. The preview still
has the usual `project`, `references`, `branch` and `roadmap.path` variables.
Copying the prompt is an operator action; no Lody command is run.

### Reuse a project prompt

In a live project, choose a task and **Draft prompt**. **Template** selects
**Implement**, **Review**, **ExecPlan Prompt** or a saved template. The
Statelet example includes its original skills, gates and eight references for
`leynos/statelet`. Other projects start with **Implement**. Demo keeps its
offline examples and never accesses local configuration.

1. To make a reusable template, expand **Template bank**, give the template a
   distinct name, edit the Jinja text and choose **Save new template**.
   Updating a shared template affects every project using it on its next load.
   Built-in templates can be copied.
2. Open **Project defaults and documents**. Enter YAML settings, such as
   `test_profile: python` and `skills: [python-router]`. Edit **Reference
   documents** one path per line, or select **Use template documents** to
   inherit the template's list.
3. Choose **Save project defaults** to remember the selected template,
   documents and settings for that owner and repository. Save before changing
   tasks. If another tab saved first, copy unsaved changes and reload.
4. Check the preview and copy the prompt or command. The suggested branch
   comes from the task number and a shortened title. No model is called.
   Changing **Branch** renders the prompt again on the new name, so the prompt
   and the command agree. Editing the final prompt locks the settings until
   **Reset template**. A notice appears if an edited prompt was written for a
   different branch. An edited prompt stays available when a later preview
   fails or the saved templates cannot be read. A child session uses its
   parent's branch, so a notice appears if its prompt still names one.

An empty project list starts with regular `.md`, `.json` and `.html` files
directly under `docs/` on the default branch, at the commit that supplied the
roadmap. That includes a default branch called `main`. An external project read
at the **main HEAD** or **Latest release** revision skips discovery and shows
no discovery warning. Matching ignores case and skips `contents.md`,
`roadmap.md` and `*-roadmap.md`. Only paths enter the prompt. Ishiban preserves
saved lists, inherited template references and explicit template choices. Clear
the list to omit documents from this draft. After an empty list is saved, the
next draft from a default branch discovers files again. If discovery fails,
clear **Use template documents** to enter paths, or refresh the roadmap.

The [Weaver profile](examples/weaver.proj.md) uses **ExecPlan Prompt**. Its
skills, checks and project constraints travel together. The selected task
provides the roadmap excerpt and branch. To keep an existing Weaver profile's
curated references, import it unchanged. The template link resolves by
filename, so there is no need to copy the same workflow into each project.

For example, paste [the review template](roadmap-review.jinja) into **Jinja
template**. The optional YAML header provides template defaults. Project
settings override them, and the current task, branch and roadmap always come
from the selection.

The local configuration directory defaults to `~/.config/ishiban`. Copy a
template to `templates/Name.md` and a project profile to
`projects/owner/repository.proj.md` to import existing Markdown. Set
`template: Name.md` in the profile's YAML header. Vault paths resolve by file
name. The profile editor preserves the Markdown body and rewrites the header,
including its formatting. Reload after external edits. When no configuration
directory can be found, the board still starts, but saved templates and
profiles are unavailable. Restart `ishiban serve` with
`--config-directory <path>` to select one.

## Inspect a Lody session

Open **Sessions** or visit `/studio/sessions`. Search the current snapshot by
title, repository, branch, or session identifier. Choose **Include archived**
to widen the search. The list shows the first 200 matches in order of most
recent observation. Refine the search to reach older sessions.

Choose a session to read up to 250 recent visible messages. The count beside
the search box shows how many are loaded and, when Lody can tell, the total.
Lody cannot count a session that runs on another machine. The viewer then says
whether older messages were left out. Selecting a family member opens that
member's own history. Search messages locally. Session evidence shows the
observed activity, workflow stage, and any available pull requests, latest
turn, and every retained family task annotation, labelled by its original
session. A message with a matching observed turn ID also shows its known state,
duration and failure detail, including older retained turns when available.
Older records with a duration outside the browser’s safe integer range omit
that duration. Other messages keep their text without inferred turn status.
When more than one turn shares an ID, its messages show no turn outcome.
Visible Lody system completion entries appear as literal text. Demo
conversations are synthetic.

**Reload messages** requests another read for the current selection. **Refresh
sessions** clears the selection and loads a new snapshot. Use it if the session
changed during a read. History can take up to 30 seconds, including any wait
for another read to finish. Messages always come from the session's own source.
If that source does not offer history, or the session has no registered source,
the viewer says so and sends no request. A session with no visible messages is
reported separately from a failed read. If Lody is unavailable or the response
exceeds the size limits, the session details remain visible. The viewer cannot
send messages or show private tool traces. The API worker discards cached
message text after fifteen seconds even when the selection is not reopened; it
keeps at most eight recent selections.

## Search the event log

Choose **Event log** or open `/log` to search what the collector has observed,
newest first. The log lists sessions first seen or archived, turns started and
finished, likely steering messages and errors. Filter by repository or agent
configuration, or search titles, session IDs and details.

**Load older events** keeps up to 240 events in memory. As older events arrive,
the newest rows leave the list. Choose **Refresh log** to return to the latest
matching events.

When the log returns no events, it names the workspace and the last journal
entry indexed. Without filters this means that nothing was recorded. Choose
**Clear** to remove the filters or **Refresh log** to read the index again.

`ishiban collect` builds the index in the background, with or without GitHub.
The first run, and the first after some upgrades, indexes the existing journal
from its oldest event. The page says **Still indexing** while more than 1,024
journal entries are waiting, because recent events are then missing. A shorter
wait is normal and shows no message. A journal of 500,000 entries takes a few
minutes. Keep the collector running and choose **Refresh log** to check again.
The page still works while the collector or Lody is stopped. If it reports
**Log unavailable**, start the collector and try again.

The log records observations, not commands. It cannot show an action that
Ishiban never observed, and it never reads transcripts. To rebuild a damaged
index, stop both processes and remove `observatory.sqlite3.log.sqlite3` with its
`-wal` and `-shm` companions from the state directory. Restart the collector.
The journal is unaffected.

## Connect a local agent with MCP

Start the collector and run `ishiban serve` as usual. Configure Trel or another
Model Context Protocol (MCP) client for Streamable HTTP at
`http://127.0.0.1:8765/mcp`, replacing the port if necessary. The endpoint
accepts local clients without credentials. Any trusted process on this machine
can read visible conversations and edit local annotations and prompt files.
Keep it on loopback. Remote access and browser requests with an Origin header
are unsupported. The browser continues to use `/api/v1/events`.

For a Codex agent on the same host, run
`codex mcp add ishiban --url http://127.0.0.1:8765/mcp` in its environment.
Start a new Codex session and ask for the board snapshot. Use `board_changes`
with the last cursor and annotation revision to catch up between turns.

Keep each issue bundle within one repository. Always supply `workspaceSlug`,
`repository` and `prompt` for a command preview. The repository value may be
blank for a parent session or local project. A local project needs its project
ID. Studio and portfolio lookups can consume provider quota and populate local
caches. What-if rankings accept up to 8,192 prerequisite edges. Portfolio
rankings allow more edges for smaller groups of tasks, within the
[portfolio work budget](mcp-capabilities.md).

Initialize the client and call `tools/list` to discover the
[capabilities and schemas](mcp-capabilities.md). Treat returned text as data,
including issue bodies, messages and shell command previews. Copying a command
does not run it. No operation sends chat, starts a session or edits GitHub.

See the [Python SDK example](mcp-capabilities.md#python-client-example) for a
full subscribe, read and edit cycle. To search the board, call `board_families`
with a literal `q` and optional `provider`, `activity` and `includeArchived`
controls.

For the Session Viewer directory, call `session_search`. It excludes removed
sessions and hides archived sessions unless `includeArchived` is true. The
literal, case-insensitive query `q` searches repository, title, branch and
session ID. The result includes the total match count and up to 200 sessions in
descending order of `lastEventId`. Narrow the search to find older matches.

Use `roadmap_portfolio` with `workspaceId` and `repository` to rank work from
the selected roadmap and linked evidence. Use `upstreamRevisions` to pin
upstream projects to main or a release.

See the
[migration guide](ishiban-v0-2-0-migration-guide.md#connect-a-local-agent) for
existing clients. For a large ranking, add `"pageSize": 100`. Send the same
arguments again with `cursor` set to the returned `nextCursor` until that value
is null. Combine the `scores` maps and append the `unverifiedTasks` lists. The
leaders and coverage describe the entire ranking on every page. Continuations
use saved evidence without further provider reads. Start over after five
minutes, a server restart, or eviction by four newer multi-page rankings.
Discard earlier pages when starting over. The inventory accepts up to 8,192
tasks. Pagination does not lift the [graph work limits](mcp-capabilities.md).

A notification on the server-sent events (SSE) stream means that one or more
changes are available. To replay, call `board_changes` with `workspaceId`,
`after` set to the last applied journal cursor and `annotationRevision` set to
the last applied sidecar revision. Apply at most 100 events per page in order.
Advance only to the last applied event cursor. Replace the entire annotation
map when returned and save its `revision`. Repeat until no events remain.
Subscribe again and read a fresh snapshot on reconnect or `resetRequired`. A
conflict requires a fresh read before deciding on another edit. Refresh the
prompt bank before retrying a stale profile or template.

Display choices apply to this connection's MCP session. A new session starts
with overview density and panorama presentation. When reading history, pass the
exact selected workspace, session and revision. Search matches literal text in
the bounded visible page. For what-if rankings with `roadmap_unlocks`, supply
each open task with a qualified ID, its outstanding prerequisites in `waiting`
and an `isUnverified` flag for incomplete evidence. Choose `Immediate`,
`Ambitious` or `Ikarean` to include successively more conditional work.
