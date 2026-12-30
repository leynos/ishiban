# Draft prompts from a roadmap

## Purpose and context

An operator can open Roadmap → Prompt, select a linked repository, find a
numbered checkbox, and copy an editable task brief and Lody command. In Demo
the same journey works offline. The next branch adds the Lody viewer using the
same navigation and read boundary.

## Conformance basis

Start at Issue Studio commit `05fd5be`. Follow
[Studio sources §2.3](../studio-remote-cache-design.md) and
[ADR 009](../adrs/adr-0009-enrichment-command-query-boundary.md). The browser
already has a repository selector, cancellable reads, and a command preview
under `src/ui/issue-studio/`. Falcon serves these through
`ishiban/api_routes.py`.

## Constraints

Only linked repositories may be read through the configured GitHub App. Bound
Markdown to one mebibyte. Preserve the journal, keep Demo offline, and never
execute a command. Discard responses after a change of scope.

## Tolerances (exception triggers)

Keep this layer under 30 files and 1500 added lines. If a dependency or schema
change becomes necessary, retain raw source access and record the limitation.
Run unattended under the operator's instruction.

### Recorded size exception for the completed layer

The initial route and list estimate above no longer covers the completed layer.
The distribution correction raised the file budget to 32. The presentation
revision added 20 files and 2,600 lines to the estimate. The later operator
requests for read-only task selection, a template bank and persistent project
profiles added scope without a further numeric cap.

On 30 December, the comparison from `87155462` to `fa3dc557` contained 121
changed files and 13,592 added lines. Of those additions, 5,282 lines in 48
test files cover the expanded behaviour. The browser accounts for 4,145 lines
in 27 files and the Python package for 2,971 lines in 30 files. Documentation
accounts for 1,057 lines in 12 files. The remaining 137 lines in four files
cover packaging, dependencies and architecture checks.

This records an exception to the original size tolerance for the scope
described below, including review repairs to the same contracts. The counts
precede this note. They do not authorize additional features. Retaining the
tests keeps the publication fences, rendering bounds and browser interactions
verifiable together. The original verification gates still apply.

## Risks

As recorded on 2026-12-12, some installed Markdown parsers lacked JSON export.
Identify the supported subset explicitly, ignore fenced examples, and keep
source visible. Reject malformed and truncated responses before rendering.

## Plan of work and recovery

From the repository root, extend the Falcon route fixture and navigation test
first. Add a scoped GitHub read and a browser task list, then reuse the command
builder. Run the gates below. Revert the layer to remove both the route and
screen. No journal migration or credentials are required for tests.

## Verification plan

Use the mock transport to prove linked access and refusal for foreign names.
Exercise task ordering, dependencies, filtering, editing, and reset through
Bun. Assume GitHub resolves HEAD to the default branch. Run `make fmt`,
`make check-fmt`, `make build-web`, `make lint`, `make typecheck`, `make test`,
`make audit`, `make markdownlint`, and `make nixie`. Expect zero exits. Open
`/studio/roadmap` in Demo and verify the preview follows the selection.

## Progress

- [x] 2026-12-12 01:22 UTC. Verified the base and available provider tools.
- [x] 2026-12-12 01:30 UTC. Delivered the route, page, and browser checks.
- [x] 2026-12-14 (superseded in part by Presentation revision). Kept roadmap
  exports in the remote cache, keyed by the default-branch commit and the
  `mapsplice` binary digest, so a read fetches text and exports again only when
  one of them changes.
- [x] 2026-12-12. Delivered read-only completion, selection across the task and
  the prompt bank.
- [x] 2026-12-23. Answered the first review follow-up below.
- [x] 2026-12-24. Answered the second and third review follow-ups below.

## Surprises & discoveries

When this was recorded on 2026-12-12, the local `mapsplice` binary supported
editing only and GAP-001 applied. Superseded by the Presentation revision
below, which verified version 2 JSON export against `mapsplice` at `bc8f2b1`.

## Decision log

Initial decision (2026-12-12; canonical export superseded by Presentation
revision below): use a labelled Markdown outline and editable built-in
templates, and defer the canonical export, persistent dependency graph,
external template vault, and optional model calls. This kept a usable path on
the toolchain installed at the time.

## Outcomes & retrospective

The missing route and navigation tests failed first. The implementation passed
1109 Python and 268 Bun tests. The packaged Demo generated a brief for task
`1.1.2` in Chromium and fit a 390-pixel viewport. The release test caught
missing package entries, now included in the manifest.

## Revision note

Updated after implementation to record the release correction and checks.

## Distribution correction

The hosted check and local `make test-dist` both found that the wheel and
source archive omitted the favicons. The Hatch lists now include both icons and
the CodeRabbit image already in the browser build. The installed-server test
checks every approved asset against the wheel bytes. This correction extends
the file budget to 32 to keep both pages installable.

## Presentation revision

- [x] 2026-12-12. Verified Mapsplice at `bc8f2b1` with its own roadmap.
  Version 2 export and the comparison check passed for 54 tasks.
- [x] Reproduce the reference ledger, graph and inspector in the roadmap PR,
  then replay the viewer layer without changing the upstream issue PR.

Use the [reference](../../reference/studio-mockups/gist-roadmap-viewer.html)
for the catalogue, phase hierarchy, readiness badges, dependency graph, JSON
and inspector. Preserve the editable prompt and real repository selector. Run
local export with a private temporary file, a ten-second deadline and a
four-mebibyte response cap. Retain Markdown when export is unavailable. The new
request extends the implementation budget by 20 files and 2600 lines including
styles and illustrative data. Verify interactive state through Bun, test the
command boundary using cmd-mox and compare the packaged page with the reference
at desktop and phone widths. Run the original gates again.

### Presentation outcomes

The browser comparison at 1440 by 960 reproduced the reference layout and the
390-pixel viewport had no horizontal overflow. A real export through the worker
adapter decoded eight phases, left no temporary source behind, and passed the
browser schema. The earlier Markdown-only decision now applies to degraded
reads. Repository comparisons and per-project draft restoration expanded this
revision to about 3000 lines including reference styles and examples. The
operator requested unattended delivery.

### Read-only completion and task selection

- [x] 2026-12-12. Delivered. `tests/app-navigation.test.tsx` and the packaged
  browser journey cover source-only checkboxes and row selection.

The operator requested source-only checkboxes and selection across each task.
Remove the simulation state and inspector action. Extend the title button
across the row while preserving independent prerequisite links. Verify keyboard
activation, clicks in the padding and source totals for open and closed tasks.

### Template bank and project profiles

The operator wants repeatable task prompts without copying each roadmap into
Obsidian. This extension follows the Studio design's configuration boundary.
Proceed unattended. A successful run selects a template, saves a project's
document paths and defaults, then reproduces the same prompt after a restart.

- [x] Exercise Statelet, including its filters, optional sections, Markdown
  excerpt and offline branch name. Check invalid syntax and settings.
- [x] Add bounded local configuration reads, writes and rendering. Keep
  portable Markdown in the configuration directory. Use atomic replacements and
  reject stale saves. Test isolation across owners and restarts.
- [x] Connect both roadmap views to the editor and copy-only command.
  Validate a browser round trip and run the repository gates on the stack.

Keep source identity, task status and branch independent of authored YAML.
Treat document names as references only. Do not fetch files or call inference.
Template defaults precede project defaults. The original reference uses
Nunjucks. Use the design's Jinja implementation and restrict it to data,
formatting and bounded iteration. Preserve offline Demo and existing drafts.
Limit changes to the prompt path, local configuration, packaging, tests and
guidance. Recovery consists of reverting the code and retaining the portable
files. No migration or journal changes are needed.

#### Template checks

A browser run against an isolated worker used the real Statelet Markdown and
Mapsplice export with the GitHub and Lody catalogues replaced by fixtures. Task
2.2.1 reproduced the supplied prompt outside the excerpt. The current excerpt
retains the original wrapping and relative link. Saving a new template with two
document paths and reloading applied the same defaults to another task. A
separate API test reopened the profile in a new application and checked
same-name repository isolation. The branch heuristic also drops an article
following “with” to reproduce the supplied branch without a model.

### Review follow-up, 2026-12-23

The review found that the reader and the prompt bank mixed their rules with
storage, process and HTTP concerns. The rules now sit behind ports, as the
developers' guide describes under "Roadmap backend". The same review led to
these corrections:

- Private roadmaps leave the cache when App access ends.
- A refresh with a transient export failure no longer brings back the
  superseded document.
- The prompt and the command share one branch, including a typed one.

Two suggestions were declined. A missing `mapsplice` stays a successful read
with a Markdown outline, because that fallback is a requirement of this plan.
The preview request stays one `msgspec.Struct`, as ADR 0010 allows for wire
records that double as domain records.

### Second review follow-up, 2026-12-24

- A roadmap read cannot store text for a repository that the App lost while the
  read ran.
- A broken output stream no longer counts as an oversized export, so the next
  read tries again.
- Storage that fails during the access check reports an unavailable roadmap.
- Templates cannot name an unknown filter in a condition that does not run, and
  repeated shell quoting stops at the prompt limit.
- The branch notice, wrapped titles and graph selection handle further valid
  branch characters, tilde fences and keyboard focus.

### Third review follow-up, 2026-12-24

- [x] A `mapsplice` run ended by a signal is transient, so the next read tries
  again.
- [x] Joining text with `~` stops at the prompt limit before it allocates the
  result.
- [x] An edited prompt stays visible and copyable when its preview fails, and a
  numbered list under a task no longer joins its title.
- [x] `Roadmaps` keeps only reuse, locking and logging. GitHub reads and
  outcome mapping have their own modules, and composition supplies the exporter
  and the bank store.
- [x] Identity purges report a row count, and a refused save is logged.
- [x] ADR 0019 and the module text state that an outside edit made during a
  save can be replaced. A test holds that limit.

The read-through in `StudioService.get_roadmap` stays by the owner's decision.
Counters and spans stay deferred under ADR 0011.

### Fourth review follow-up, 2026-12-26

- The outline, task blocks and prerequisite scan compared indentation by
  counting characters, so a file that mixed tabs and spaces could lose a task.
  They now compare columns through `textColumn`.
- The save conflict message, and the prompt bank decision, now say that a
  reload discards unsaved edits.
- Tests cover each `roadmap_exports` constraint, and a first branch suggestion
  that arrives after the operator has typed a branch.
- The developers' guide names the linked repository rules, the transport and
  exporter settings, and the remaining browser modules.
- The suites hold 2,483 passing Python tests, 44 skipped, and 635 passing
  browser tests.

Final validation, 2026-12-24, after rebasing onto `main` at `61c7c8b6`:

- `make check-fmt`, `make lint`, `make typecheck`, `make markdownlint`,
  `make nixie`, `make architecture` and `make audit` passed.
- The suites hold 2,434 passing Python tests, 44 skipped, and 590 passing
  browser tests. Two Python tests and two browser tests reached time limits
  while the host was overloaded. All four passed when they ran alone.
- The CodeScene delta against the parent branch reported no decline.
- Twelve deliberate faults in the changed behaviour each failed a test. They
  covered the document cap, the signal outcome, bounded joins, both log
  messages, the toolbar totals, the edited prompt, list titles and
  prerequisites.
