# Assistant instructions

## Code style and structure

- **Code is for humans.** Write code with clarity and empathy—assume a
  tired teammate will need to debug it at 3 a.m.
- **Comment *why*, not *what*.** Explain assumptions, edge cases, trade-offs,
  or complexity. Don't echo the obvious.
- **Clarity over cleverness.** Be concise, but favour explicit over terse or
  obscure idioms. Prefer code that's easy to follow.
- **Use functions and composition.** Avoid repetition by extracting reusable
  logic. Prefer generators or comprehensions, and declarative code to
  imperative repetition when readable.
- **Small, meaningful functions.** Functions should have a clear purpose, single
  responsibility, and obey command/query segregation.
- **Clear commit messages.** Commit messages should be descriptive, explaining
  what was changed and why.
- **Use consistent spelling and grammar.** Comments must use en-GB-oxendict
  ("-ize" / "-yse" / "-our") spelling and grammar, with the exception of
  references to external APIs.
- **Illustrate with clear examples.** Function documentation must include clear
  examples demonstrating usage and outcome. Test documentation should omit
  examples that only restate the test logic.
- **Keep file size manageable.** No single code file should be longer than 400
  lines. Long switch statements or dispatch tables should be broken up by
  feature and constituents colocated with targets. Large blocks of test data
  should be moved to external data files. A file vendored byte for byte from an
  upstream, such as `scripts/uv_gate.py`, is exempt, because splitting it would
  break its canonical digest.
- **Name things precisely.** Use clear, descriptive variable and function names.
  For booleans, prefer names with `is`, `has`, or `should`.
- **Structure logically.** Each file should encapsulate a coherent module. Group
  related code (for example, models + utilities + fixtures) close together.
- **Group by feature, not layer.** Colocate views, logic, fixtures, and helpers
  related to a domain concept rather than splitting by type.
- **Use clear file boundaries.** Each module, component, and package should have
  an obvious responsibility and avoid accidental coupling.

## Documentation maintenance

- **Reference:** Use the markdown files within the `docs/` directory as a
  knowledge base and source of truth for project requirements, dependency
  choices, and architectural decisions. Start with
  [documentation contents](docs/contents.md) and
  [repository layout](docs/repository-layout.md) when orienting within the
  project.
- **Update:** When new decisions are made, requirements change, libraries are
  added/removed, or architectural patterns evolve, **proactively update** the
  relevant file(s) in the `docs/` directory to reflect the latest state.
- **Design decisions:** Record substantive decisions in the relevant design
  document. For major decisions, capture an architectural decision record (ADR)
  and reference it from the design document.
- **User-facing behaviour:** Update [users' guide](docs/users-guide.md) for
  behaviour or user-interface changes that users should know about.
- **Internal interfaces:** Document internally facing interfaces in the relevant
  component architecture document. Record internally facing conventions and
  practices in [developers' guide](docs/developers-guide.md).
- **Style:** All documentation must adhere to the
  [documentation style guide](docs/documentation-style-guide.md).

## Engineering workflow

For non-trivial changes, identify the affected contracts, invariants and
failure modes before choosing an implementation. Use an ExecPlan when it helps
make milestones and observable acceptance criteria clear; avoid adding planning
overhead to small changes. Keep domain decisions in the domain layer and
process, filesystem, network and framework effects at their existing
boundaries. Make errors, side effects and partial outcomes explicit. For
subprocesses, streams, retries and caches, preserve their size and time bounds,
ownership, cancellation and cleanup.

Before review, inspect the complete diff, including fixtures, documentation,
comments and assertion messages. Check new helpers against existing repository
and dependency support, document their reuse scope, and record consequential
architecture choices in the indexed design documents. Treat automated review
findings as evidence to verify; keep or reject each with a reason rather than
applying suggestions without checking their assumptions.

## Project invariants

### Evidence and journal

- Lody observations and associated GitHub pull-request lookups are read-only.
  Never add task dispatch, session mutation or transcript scraping to the
  observer.
- Derive workflow stage only from the explicit PR evidence in
  [ADR 002](docs/adrs/adr-0002-workflow-evidence.md). Agent activity, collector
  connectivity and evidence freshness are separate facts; for example,
  `running` does not imply `Building`, and `waiting` does not imply a workflow
  dependency is blocked.
- Keep the source journal append-only. Deduplicate Lody events by workspace,
  stream and sequence. Its durable cursor identifies committed Ishiban journal
  order, not a Lody sequence. Duplicate replay must not append an event or
  advance that cursor.
- On-demand activity is derived runtime evidence. Persist it in the separate
  activity sidecar and overlay it on current metadata; do not write it into the
  observation journal. A newer execution watermark wins, while metadata-only
  refreshes preserve a valid last-known result. See
  [ADR 004](docs/adrs/adr-0004-persist-on-demand-activity.md).

### Process and API boundaries

- Validate CLI protocol version, workspace identity, session identity and
  state before using returned data. Keep subprocess input, output size and
  lifetime bounded; cancellation must clean up the child and its waiters.
  Preserve partial-result semantics where a failure in one member should not
  discard successful members. Keep request and response schemas typed and
  reject stale or foreign browser results.
- The one documented exception to the subprocess-lifetime bound is Cuprum's
  post-SIGKILL reap, which has no caller-facing ceiling. A child in
  uninterruptible sleep (Linux state `D`) does not act on SIGKILL until its
  kernel wait ends, so a cancelled read's teardown can wait indefinitely. The
  repository does not abandon the reap, because that would leak the waiter this
  invariant forbids; the gap is recorded in
  [ADR 013](docs/adrs/adr-0013-cuprum-command-execution.md) and raised upstream
  as `cuprum#832`.
- The app is a local, single-workspace proof of concept, served on loopback by
  one API worker. Treat multi-user sharing, authentication and horizontal API
  scaling as out of scope until their boundaries are designed explicitly.
- Application database access uses async SQLAlchemy with `aiosqlite`. Startup
  schema migrations bridge to Alembic's synchronous API through
  `AsyncConnection.run_sync`; keep that bridge at schema initialization.
- `ishiban` invokes every external command through Cuprum (`cuprum==0.2.0b3`).
  `ishiban/commands.py` owns the project catalogue, the `Command`/`live_bytes`
  executable binding and the bounded read helpers; call sites supply fixed
  argument vectors and never a shell. Prefer the installed `cmd-mox` pytest
  fixture for ordinary command-response fixtures, including calls through the
  project catalogue. Keep a dedicated child executable for tests of chunking,
  delayed EOF, transport teardown, deadlines or cancellation, and read the real
  child's fate through Cuprum's `observe()` events rather than patching Cuprum
  internals. See [scripting standards](docs/scripting-standards.md) and the
  vendored [Cuprum users' guide](docs/cuprum-users-guide.md).
- Ishiban-owned operator diagnostics use Femtologging (`femtologging==0.2.0b1`)
  through a small, explicitly owned boundary, `ishiban/diagnostics.py`; name
  every logger in its level policy. Keep third-party loggers (Uvicorn, Alembic,
  SQLAlchemy) on the standard library and never replace the root logger or
  monkey-patch `logging`. Femtologging's dependencies are pinned to CPython
  3.12-3.14, so the development interpreter is pinned to 3.14 in
  `.python-version`. See the vendored
  [Femtologging users' guide](docs/femtologging-users-guide.md) and the
  [developers' guide](docs/developers-guide.md#vendored-femtologging-guides).

### Browser and presentation

- Use Radix UI primitives by default for interactive components such as
  context menus, dialogs, tooltips, and toasts. Reuse existing Ishiban patterns
  and styles. Preserve native semantics for simple controls and test keyboard
  operation, focus behaviour, and dismissal.
- Run proactive unknown-activity and family-recency enrichment in
  `ishiban collect`; the board consumes persisted facts over snapshots and SSE
  while retained on-demand API reads stay bounded and read-only. Validate each
  response frame and apply it only to its current workspace and session
  revision. Quiet collector enrichment advances the durable journal cursor
  without pulsing tiles, whereas on-demand sidecar enrichment does not append a
  journal event. Establish a quiet semantic baseline on collector startup;
  animate meaningful task changes only. See
  [ADR 0015](docs/adrs/adr-0015-collector-enrichment-and-sse.md).
- Store only density and presentation in the signed MessagePack interface
  cookie. Do not move journal data or task selection into browser preferences.
  Keep synthetic demo sessions separate from live subscriptions and on-demand
  reads.
- Preserve accessible semantic controls and the users' guide's board
  behaviour: the inspector is docked and hidden initially; horizontal scrolling
  remains available while it is open; the sticky first column stays `12rem` in
  every density; empty cells are inert. See the
  [users' guide](docs/users-guide.md).
- Use Bun 1.4.x for browser bundling and tests. Build the React interface with
  Effect v4 schemas at untrusted data boundaries, Tailwind v4 utilities and
  daisyUI v5 semantic styles. Keep controls keyboard-accessible and use
  semantic HTML. Validate frontend changes with the relevant `make build-web`,
  `make check-fmt`, `make lint`, `make typecheck` and `make test` gates.

## Change quality and committing

- **Atomicity:** Aim for small, focused, atomic changes. Each change (and
  subsequent commit) should represent a single logical unit of work.
- **Quality gates:** Before considering a change complete or proposing a
  commit, ensure all of the following are met:
  - New functionality or behaviour changes are fully validated by relevant unit
    and behavioural tests.
  - Bug fixes include a failing test before the fix and a passing test
    afterwards.
  - Code passes lint checks.
  - Formatting is correct and validated.
- **For Python files:**
  - **Testing:** Passes all relevant unit and behavioural tests (`make test`).
    Use `make test WITH_ACT=1` when local GitHub Actions workflow validation
    should run through `act`; this sets `RUN_ACT_VALIDATION=1` for the pytest
    invocation.
  - **Linting:** Passes lint checks (`make lint`).
  - **Formatting:** Adheres to formatting standards (`make check-fmt`; use
    `make fmt` to apply fixes).
  - **Typechecking:** Passes type checking (`make typecheck`).
  - **Auditing:** Passes dependency vulnerability checks (`make audit`).
  - The generated Makefile wiring for these targets is:
    - `make check-fmt` runs Ruff formatting checks with
      `ruff format --check $(PYTHON_TARGETS)`.
    - `make lint` runs `make lint-python`; `make lint-python` runs
      `ruff check $(PYTHON_TARGETS)` and
      `interrogate --fail-under 100 $(PYTHON_TARGETS)` for 100% docstring
      coverage. Git discovers tracked and untracked Python sources, including
      hidden action directories. The base Pylint sweep covers
      `$(PYLINT_TARGETS)` using the interpreter selected for the baseline:
      uv-managed CPython 3.14.
      The package runtime baseline is Python 3.14+, as declared in
      `pyproject.toml`. DF12 Python Lints is pinned to v0.4.0; it and
      Ambrleaks, Skylos, Vulture, and the duplication detector
      run as isolated tools on Python 3.14. Ambrleaks checks `tests/`, Skylos
      checks the repository, and Vulture checks test helpers. The strict
      Skylos and Vulture dead-code checks, shared Nose duplication gate, and
      action validation are also part of `make lint`.
    - `make typecheck` runs `ty check $(PYTHON_TARGETS)`.
      `ty` 0.0.56 and Ruff 0.16.8 run in isolated Python 3.14 tools.
      `make lint-actions` validates workflows and actions with actionlint,
      action-validator and shellcheck; `make yamllint` checks every tracked YAML
      file with yamllint 1.38.0.
    - `make test` runs `pytest -v -n $(PYTEST_XDIST_WORKERS)` and honours
      `WITH_ACT=1` through `RUN_ACT_VALIDATION=1`.
    - `make audit` runs `pip-audit`.
  - Temporary lint suppressions must include a link to the planned fix or
    implementation that will remove the suppression.

  - **Markdown files (`.md` only):**
    - **Linting and spelling:** Passes Markdown linting and the shared
      en-GB-oxendict spelling gate (`make markdownlint`; spelling scope is
      `all`).
    - **Formatting:** Uses mdtablefix 0.6.1 through `make check-fmt`; use
      `make fmt` to apply fixes.
    - **Mermaid diagrams:** Passes validation using nixie (`make nixie`).
- **Committing:**
  - Only changes that meet all quality gates should be committed.
  - Write clear, descriptive commit messages that summarize the change,
    following:
    - **Imperative mood** in the subject line (for example, "Fix bug", "Add feature").
    - **Subject line length:** around 50 characters or fewer.
    - **Body:** Separate subject from body with a blank line. Explain *what* and
      *why* in wrapped lines (approximately 72 columns).
    - **Formatting:** Use Markdown for formatted text inside the message body.
  - Do not commit changes that fail any quality gate.

## Refactoring heuristics and workflow

- **Recognizing refactoring needs:** regularly assess the codebase for potential
  refactoring opportunities. Consider refactoring when you observe:
  - **Long methods/functions:** functions that are excessively long or try to do
    too many things.
  - **Duplicated code:** identical or very similar code blocks appearing in
    multiple places.
  - **Complex conditionals:** deeply nested or overly complex `if`/`else` or
    `switch` statements.
  - **Large code blocks for single values:** significant logic blocks dedicated
    to calculating or deriving one value.
  - **Primitive obsession / data clumps:** groups of simple variables that are
    frequently passed together, which may indicate a missing abstraction.
  - **Excessive parameters:** functions or methods requiring too many
    parameters.
  - **Feature envy:** methods that focus more on other data than their own.
  - **Shotgun surgery:** one change that forces many files to be edited.
- **Abstraction / port / helper policy:** before adding a new abstraction, port,
  or helper:
  - Sweep the repository to confirm there is no existing equivalent helper,
    port, or abstraction.
  - Document the new abstraction's intended scope and re-use policy.
  - Record the decision in architecture, design, or developers-guide docs using
    `docs/contents.md` as the index.
- **Post-commit review:** after functional changes or bug fixes that meet
  quality gates, review changed code and adjacent areas using these heuristics.
- **Separate atomic refactors:** if refactoring is required, implement it in a
  separate atomic commit after the functional change and ensure it passes all
  relevant gates.

## Python verification and testing

- For Python work, use `pytest` for unit tests and `pytest-bdd` for behavioural
  tests. Cover happy paths, unhappy paths, and relevant edge cases. Use the
  installed `cmd-mox` fixture for ordinary command-response fixtures through
  the project catalogue. Do not replace dedicated child-process tests where
  chunking, delayed EOF, transport framing, timeout, cancellation or cleanup is
  the contract.
- Keep pytest tests in the top-level `tests/` tree. Do not place unit tests in
  package module directories or `unittests/` subdirectories. Ordinary tests use
  xdist; CI coverage uses the serial SlipCover lane so dynamically loaded
  Alembic migration hits remain visible.
- Snapshot tests (using `syrupy`) should be provided where multivariant output
  format consistency is relevant to the requirements. Snapshot tests must
  capture meaningful, reviewer-useful contracts rather than generic dumps of
  broad objects. Keep snapshots focused on stable output boundaries, pair them
  with semantic assertions for the behaviours they represent, and avoid
  snapshot-only coverage for logic that can be asserted directly. Redact or
  normalize nondeterministic fields such as timestamps, absolute paths, random
  identifiers, ordering-dependent maps, hostnames, and environment-specific
  values before snapshotting. Do not accept brittle snapshots that churn after
  harmless formatting or dependency changes; narrow the captured output until a
  snapshot failure identifies a real contract change.
- Add end-to-end tests where a change affects externally observable workflows,
  integration contracts, persistence, command-line behaviour, network
  boundaries, user interface flows, or other system-level behaviour.
- Use property tests with `hypothesis` or `CrossHair` when a change introduces
  an invariant over a range of inputs, states, orderings, or transitions.
- Run relevant unit, behavioural, property, and end-to-end suites before and
  after each change.

## Markdown guidance

- Validate Markdown files using `make markdownlint`.
- `make markdownlint` runs markdownlint-cli2 and the shared spelling gate over
  all repository content. Spelling scope is `all`.
- Run `make fmt` after documentation changes to format Markdown and fix table
  markup with mdtablefix 0.6.1.
- Validate Mermaid diagrams in Markdown by running `make nixie`.
- Markdown paragraphs and bullet points should be wrapped at 80 columns.
- Code blocks should be wrapped at 120 columns.
- Tables and headings should not be wrapped.
- Use dashes (`-`) for list bullets.
- Use GitHub-flavoured Markdown footnotes (`[^1]`) for references and footnotes.

<!-- typos-config-builder:agents-md:start -->

## Spelling

- `make spelling` runs the pinned `typos-config-builder gate`, which
  regenerates `typos.toml` from the shared en-GB-oxendict dictionary and
  `typos.local.toml`, then checks spelling and the shared phrase corrections.
- `typos.toml` is generated: never edit it by hand. Put narrow
  repository-specific exceptions in `typos.local.toml`, as exact or full-line
  patterns rather than bare accepted words.
- When `make spelling` changes `typos.toml`, commit the regenerated file. If
  the change is unrelated to your work, commit it in a separate base pull
  request and stack your branch on it, so each review diff stays focused.

<!-- typos-config-builder:agents-md:end -->

## Project documentation

Record design decisions in the design document. Where a decision is
substantive, record it in an ADR document following the documentation style
guide, then reference that ADR from the design document.

Update `docs/users-guide.md` for any change to application behaviour or user
interface that users should know about. Document internally facing interfaces
or practices in the relevant component architecture document. Document
internally facing conventions or practices in `docs/developers-guide.md`.

## Python development guidelines

For Python development, refer to the detailed guidelines in the `.rules/`
directory:

- [Python code style guidelines](.rules/python-00.md) - Core Python 3.12+ style
  conventions. The package runtime currently requires Python 3.14+ in
  `pyproject.toml`.
- [Python context managers](.rules/python-context-managers.md) - Best practices
  for context managers.
- [Python exceptions and logging][python-exceptions] -
  Raising and handling exceptions and logging.
- [Python generators](.rules/python-generators.md) - Generator and iterator
  patterns.
- [Python project configuration](.rules/python-pyproject.md) -
  `pyproject.toml` and packaging.
- [Python return patterns](.rules/python-return.md) - Function return
  conventions.
- [Python typing](.rules/python-typing.md) - Type annotation best practices.

[python-exceptions]: .rules/python-exception-design-raising-handling-and-logging.md

Additional docs:

- [Scripting standards](docs/scripting-standards.md) - Guidance for writing
  robust scripts, including secure command execution via `cuprum`, catalogue
  allowlisting, and command mocking patterns with `cmd-mox`.
- Before adding or updating helper scripts, read the scripting standards guide
  and follow its `Cyclopts`, `cuprum`, `pathlib`, and `cmd-mox` conventions.

## Key takeaway

These practices help maintain a high-quality codebase and facilitate
collaboration.

## Model Context Protocol parity

Every pull request adding, changing or removing an operator capability must
update the corresponding Model Context Protocol (MCP) operation, schema,
[capability matrix](docs/mcp-capabilities.md), users' guide and executable
parity tests in the same change. This includes new UI actions, HTTP routes,
event fields, local writes, failure modes and scope checks. Keep both adapters
on the same application ports. Reconcile the matrix after restacking.

Document why any presentation-only change or deliberate exception has no MCP
operation and obtain maintainer review. Inspect the contract snapshot diff
before accepting it. See the [developers' guide](docs/developers-guide.md).
