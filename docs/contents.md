# Documentation contents

[Documentation contents](contents.md) indexes Ishiban's guides, design, and
reference material.

## Design and reference

- [Shared Lody read budget](adrs/adr-0023-lody-admission.md) defines admission,
  freshness, refusal handling and measurement limits.

- [Lody egress](lody-egress.md) gives the measuring procedure, the baseline
  and the limits of attribution.

- [Local MCP adapter](adrs/adr-0022-local-mcp.md) records the shared worker
  and [capability matrix](mcp-capabilities.md).

- [Session execution and placement](session-execution-design.md) proposes
  separate authority for future workload creation and control.

- [Observation and board boundaries](adrs/adr-0018-observation-and-board-boundaries.md)
  defines ownership, source evidence and dependency direction.

- [Femtologging diagnostics boundary](adrs/adr-0014-femtologging-diagnostics-boundary.md)
  records the decision to run every Ishiban diagnostic through Femtologging
  behind one boundary, the preserved ADR 0011 contract, and the handler that
  `collect` and `serve` each own.
- [Cuprum command execution](adrs/adr-0013-cuprum-command-execution.md) records
  the decision to replace the in-house process adapter with Cuprum, the
  preserved invariants, and the deliberately changed teardown behaviour.

- [Collector roadmaps](adrs/adr-0017-collector-roadmaps.md) records the
  scheduling, publication and event boundaries for linked repositories.
- [Local roadmap prompt bank](adrs/adr-0019-roadmap-prompt-bank.md) defines
  portable profiles, reusable templates and source-owned prompt facts.
- [Session event log](adrs/adr-0020-session-event-log.md) describes the
  collector-owned mirror, search and limits of observation.
- [Studio dependency boundaries](adrs/adr-0021-studio-dependency-boundaries.md)
  separates facts, decoding, rendering, providers, services and HTTP.

- [Bounded observability for lookups and recency](adrs/adr-0011-bounded-observability-for-lookups-and-recency.md)
  records the fixed redacted warning allowlist, the operational questions the
  proof of concept answers or defers, and the trace ownership binding on future
  instrumentation.
- [Persistent task annotations and Radix context menu](adrs/adr-0016-task-annotations-and-context-menu.md)
  stores user-authored task notes and status labels in a dedicated SQLite
  sidecar, streams updates quietly over SSE, and exposes Radix context-menu,
  dialog, and inspector controls.
- [Collector-owned activity and recency enrichment over SSE](adrs/adr-0015-collector-enrichment-and-sse.md)
  moves unknown-activity and multi-session family-recency polling into
  `ishiban collect` under one shared Lody concurrency budget and streams quiet
  enrichment updates over SSE.
- [Domain and serialization boundaries](adrs/adr-0010-domain-serialization-boundary.md)
  records the accepted split between typed records, pure runtime policy, and
  storage, presentation and transport adapters.
- [Packaged frontend and release pipeline](adrs/adr-0011-packaged-frontend-and-release-pipeline.md)
  records package resource ownership, the sdist contract, and the reviewed
  Cuprum release adaptations.
- [Enrichment command and query boundaries](adrs/adr-0009-enrichment-command-query-boundary.md)
  records the accepted split between retained-data queries, bounded enrichment
  reads and collector commands, including the collector-only journal boundary.
- [Runtime evidence transition policy](adrs/adr-0008-runtime-evidence-policy.md)
  separates pure merge decisions from compatible public-projection encoding.
- [Logical session families](adrs/adr-0007-session-tab-families.md) records the
  approved board grouping, per-tab recency, and bounded metadata-read policy.
- [Public turn previews and fixed-size cursors](adrs/adr-0006-public-turn-previews-and-cursors.md)
  bounds public active-turn arrays and detail continuation size.
- [Batched activity and update cues](adrs/adr-0005-batched-activity-and-update-cues.md)
  bounds concurrent lazy reads and suppresses unchanged startup pulses.

- [Persistent on-demand activity decision](adrs/adr-0004-persist-on-demand-activity.md)
  preserves collected runtime outcomes across browser and process restarts.
- [Interface state and lazy activity decision](adrs/adr-0003-interface-state-and-lazy-activity.md)
  separates signed MessagePack preferences and ephemeral activity reads from
  the durable observation journal.

- [Observation proof-of-concept plan](execplans/initial-spike.md) records the
  implementation milestones, validation evidence, and remaining limits.
  Candidate-specific acceptance and review status is tracked in
  [PR #9](https://github.com/leynos/ishiban/pull/9).
- [Femtologging 0.2.0-beta1 adoption plan](execplans/issue-119-adopt-femtologging-v0-2-0-beta1-for-ishiban-diagnostics.md)
  records the dependency pin, the collector diagnostic boundary, the measured
  evidence, and the serve-scope decision.
- [GitHub App installation transport plan](execplans/github-app-transport.md)
  plans the bounded HTTPS `ishiban-observatory` GitHub App installation client,
  XDG configuration and `0o600` key loading, ADR 0011 diagnostic categories,
  and migration of board PR lookups off `gh` user auth.
- [Session viewer plan](execplans/lody-session-viewer.md) covers scoped
  on-demand conversation reads.
- [Roadmap prompt plan](execplans/roadmap-to-prompt.md) covers task selection
  and copy-only command generation.
- [GitHub Issue-to-Prompt Studio plan](execplans/issue-to-prompt-studio.md)
  plans the disposable XDG SQLite remote cache, bounded Lody workspace
  catalogue readers, GitHub App issue and CodeRabbit prompt sync, read-only
  Studio API routes, and React Issue-to-Prompt Studio interface.
- [Observation spike report](observation-spike-report.md) records bounded live,
  synthetic storage and fan-out, browser timing, and cleanup measurements.
- [Workflow evidence decision](adrs/adr-0002-workflow-evidence.md) defines the
  PR-based stages and independent activity/freshness semantics.
- [Primary pull-request target evidence](adrs/adr-0012-primary-pr-target-evidence.md)
  records the primary-PR selection rule, the non-default target classification,
  and the bounded default-branch cache and diagnostics.

- [TypeScript tooling decision](adrs/adr-0001-typescript-tooling.md) records the
  imported linting, formatting, compiler policy, and Bun runtime pins.
- [Lody observation spike design](ishiban-lody-observation-spike-design.md)
  defines the proposed read-only workspace observer, persistence model, live
  interface, verification plan, and implementation sequence.
- [Studio remote data caching and source design](studio-remote-cache-design.md)
  designs the XDG-backed disposable SQLite cache (`remote-cache.sqlite3`),
  `ishiban-observatory` GitHub App installation authentication, and empirically
  verified upstream data sources for the Issue-to-Prompt Studio, GIST Roadmap
  Viewer, and Lody Session Viewer capabilities.
- [Weaver planning profile](examples/weaver.proj.md) illustrates how a project
  can reuse the shared ExecPlan template with its own skills and checks.
- [Reference interface](../reference/ishiban-mockup.html) provides an
  interactive panorama of 120 repositories using synthetic data, with density
  controls, filters, and a task inspector.
- [Studio capability mockups](../reference/studio-mockups/index.html) provide
  standalone HTML references for the proposed Issue-to-Prompt Studio, GIST
  Roadmap Viewer, and Lody Session Viewer.

## Project guides

- [Provider coexistence runbook](provider-coexistence.md) covers the
  deterministic migration rehearsal, outage recovery, source retirement and
  rollback of new workload placement.

- [Repository layout](repository-layout.md) locates runtime, frontend, schema,
  test, and local state files.

- [Release process](release-process.md) is the operator procedure for
  external setup, tagging, publication, recovery and toolchain pins.
- [Preparing for Ishiban 0.2.0](ishiban-v0-2-0-migration-guide.md) covers the
  pre-release journal ownership change.
- [User guide](users-guide.md) explains read-only Lody observation, board
  controls, session evidence, and proof-of-concept limitations.
- [Developer guide](developers-guide.md) explains the contributor workflow and
  points maintainers to script automation standards.
- [Documentation style guide](documentation-style-guide.md) defines the
  spelling, structure, Markdown, Architecture Decision Record (ADR), Request
  for Comments (RFC), and roadmap conventions used by this documentation set.
- [Cuprum users' guide](cuprum-users-guide.md) is the vendored upstream guide
  for the command execution library Ishiban depends on; it is imported at
  `v0.2.0-beta3` and must not be edited by hand.
- [Cuprum 0.2.0 migration guide](cuprum-v0-2-0-migration-guide.md) is the
  vendored upstream upgrade guide for the same release.
- [Cuprum adoption postmortem](postmortems/cuprum-v0-2-0-beta3-adoption.md)
  records the adoption evidence, performance comparison, and upstream findings.
- [Femtologging users' guide](femtologging-users-guide.md) is the vendored
  upstream guide for the diagnostics library Ishiban depends on; it is imported
  at `v0.2.0-beta1` and must not be edited by hand.
- [Femtologging 0.2.0 migration guide](femtologging-v0-2-0-migration-guide.md)
  is the vendored upstream upgrade guide for the same release.
- [Femtologging adoption postmortem](postmortems/femtologging-v0-2-0-beta1-adoption.md)
  records the collector adoption evidence, performance comparison, retained
  standard-library paths and upstream findings.

## Engineering practice

- [Multibyte capture investigation](debugging/debugging-plan-2026-11-11-multibyte-capture.md)
  records falsifiable tests for the bounded cross-runtime fixture.
- [Complexity antipatterns and refactoring strategies](complexity-antipatterns-and-refactoring-strategies.md)
  explains cognitive complexity, the bumpy-road antipattern, and refactoring
  approaches for maintainable code.
- [Local validation of GitHub Actions with act and pytest](local-validation-of-github-actions-with-act-and-pytest.md)
  explains how to validate workflow behaviour locally before relying on remote
  Continuous Integration (CI) runs.
- [Scripting standards](scripting-standards.md) explains the preferred Python
  scripting stack, command execution patterns, and test expectations for helper
  scripts.

## Frontend architecture and testing

These shared reference guides inform implementation. Ishiban's design and
decision records define the project's selected scope and tooling.

- [v2a front-end stack](v2a-front-end-stack.md) describes the shared mockup and
  full application tiers, their dependencies, and integration boundaries.
- [React and Tailwind with Bun](react-tailwind-with-bun.md) walks through
  building, serving, and bundling a React interface with Bun.
- [Effect 4.0 in TypeScript](effect-4-0-in-typescript.md) explains typed effects
  and their use in TypeScript applications.
- [Data model-driven card architecture](data-model-driven-card-architecture.md)
  explains entity-backed rendering, localization, and measurement boundaries.
- [Pure, accessible, and localizable React components](pure-accessible-and-localizable-react-components.md)
  covers component boundaries, accessibility, and localization with Radix,
  TanStack, and daisyUI.
- [Accessibility-first component testing](high-velocity-accessibility-first-component-testing.md)
  describes a layered testing strategy for fast feedback and accessible
  components.

## Frontend styling

- [Tailwind v4 guide](tailwind-v4-guide.md) explains Tailwind CSS v4 conventions
  and implementation patterns.
- [daisyUI v5 guide](daisyui-v5-guide.md) provides component classes, themes,
  and usage guidance for daisyUI 5 with Tailwind CSS 4.
- [Semantic Tailwind with daisyUI](semantic-tailwind-with-daisyui-best-practice.md)
  describes semantic markup and styling with Tailwind, daisyUI, and Radix.
- [Enforcing semantic Tailwind](enforcing-semantic-tailwind-best-practice.md)
  explains automated rules for semantic, accessible markup and token-based
  styling.
