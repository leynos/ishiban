# Ishiban

*A read-only observatory for coding-agent sessions across a Lody workspace.*

Ishiban is an early experiment from df12 Productions. The repository currently
contains a live observer, a durable SQLite journal, a Falcon read API, and a
React board for one Lody Cloud workspace. A separate labelled demo preserves
the reference interface's 120-repository stress view. The 0.1.0 proof of
concept is unreleased: no authorized release has completed, so no wheel or tag
is published yet.

______________________________________________________________________

## Why Ishiban?

Following agents across a fleet of repositories should not require opening
every session. Ishiban's design brings session activity into one compact view,
with enough evidence to tell what is known and how recently it was observed.

- Scan many repositories with a dense panorama and inspect individual tasks.
- Keep session activity, evidence freshness, and collector health distinct.
- Observe Lody without dispatching tasks or changing agent sessions.

______________________________________________________________________

## Quick start

### Install a release build

A published wheel contains the prepared browser interface, the Alembic
migrations and the Python application. It needs no source checkout, Bun or
Node.js:

```bash
uv tool install --python 3.14 ishiban
```

This path applies once a release has been published. Until then, use
[Develop from a source checkout](#develop-from-a-source-checkout).

Authenticate the `lody` CLI for the target workspace. For associated PR
metadata,
[configure the `ishiban-observatory` GitHub App](docs/users-guide.md#configure-github-app-access);
otherwise add `--no-github` to the first command. In one terminal, start the
collector:

```bash
ishiban collect --workspace leynos
```

Wait for `Workspace catalogue connected`, then in another terminal start Falcon:

```bash
ishiban serve
```

Open <http://127.0.0.1:8765/>. Search repositories, select a task mark to
inspect its evidence, or switch to **Demo data**. Both commands use the shared
`$XDG_STATE_HOME/ishiban` state directory, or `~/.local/state/ishiban` when
`XDG_STATE_HOME` is unset or invalid, so they may start from different
directories. Pass `--state-directory` to both commands to override the default.
Press Ctrl+C in each terminal to stop them.

### Develop from a source checkout

Install uv, Python 3.14+, Bun 1.4.x, and Node.js 24 or 26, then build the
interface from the locked frontend dependencies:

```bash
git clone https://github.com/leynos/ishiban.git
cd ishiban
uv sync --group dev
bun install --frozen-lockfile
bun run build
```

Run `uv run ishiban collect --workspace leynos`, wait for
`Workspace catalogue connected`, then run `uv run ishiban serve` from the
checkout. `ishiban serve --web-root PATH` serves an alternative built asset
directory during development. These commands use the same shared XDG state
directory described above, and `--state-directory` overrides it for both. Stop
both processes with Ctrl+C when you are done.

See the [users' guide](docs/users-guide.md) for configuration, source-health
semantics, and the proof of concept's limits. Ishiban has no GitHub release,
Git tag, or PyPI package; install it from this source checkout, as described
under
[release status and upgrades](docs/users-guide.md#release-status-and-upgrades).

## Features

- A dense repository panorama, five-wide wrapping marks, five mark sizes, and
  a docked task inspector with search, filters, and keyboard access.
- Oxide failure marks, striped waiting marks, and brief update pulses with
  reduced-motion support.
- Explicit Planning, Ready, Building, Refine, and Merged stages from PR facts,
  with separate Closed and Unclassified groups.
- Independent agent activity, evidence freshness, and collector health.
- An append-only SQLAlchemy/SQLite journal and cursor-resumable server-sent
  events, with typed Effect v4 decoding and scoped browser connections.
- Semantic Tailwind v4 and daisyUI v5 styling, built and tested with Bun 1.4.x.
- A browser bundle packaged as Python resources and an attested release
  pipeline with digest reconciliation, Trusted Publishing and fail-open
  telemetry.

The observer cannot recover transitions missed while it was offline or prove
that a completed turn produced a successful task. PR metadata is polled and may
be stale; unavailable titles remain unclassified. See the
[workflow evidence decision](docs/adrs/adr-0002-workflow-evidence.md).

______________________________________________________________________

## Learn more

- [Documentation contents](docs/contents.md) — the full documentation index.
- [Users' guide](docs/users-guide.md) — running the board and interpreting
  evidence.
- [Developers' guide](docs/developers-guide.md) — contributor workflow and
  automation conventions.
- [Observation spike design](docs/ishiban-lody-observation-spike-design.md) —
  proposed architecture, scope, and acceptance criteria.
- [Implementation sequence](docs/ishiban-lody-observation-spike-design.md#10-suggested-implementation-sequence)
  — planned increments towards a working live observer.
- [Reference interface](reference/ishiban-mockup.html) — a static, read-only
  visual mockup that opens directly in a browser, not an earlier release.
- [Release process](docs/release-process.md) — operator setup, tagging,
  recovery and toolchain pins.
- [Packaging and release decision](docs/adrs/adr-0011-packaged-frontend-and-release-pipeline.md)
  — package resource ownership and the Cuprum adaptations.

______________________________________________________________________

## Licence

ISC — see [LICENSE](LICENSE) for details.

The imported df12 Oxlint plugin retains its
[MIT licence](tools/oxlint-plugin-df12/LICENSE).

______________________________________________________________________

## Contributing

Contributions welcome! Start with the
[design](docs/ishiban-lody-observation-spike-design.md) and
[developers' guide](docs/developers-guide.md), and follow the conventions in
[AGENTS.md](AGENTS.md). Run `make all` for the standard local quality gates,
`make test-dist` for the packaged-distribution gate, and `make markdownlint`
for documentation linting and spelling. Release operators should read the
[release process](docs/release-process.md) before tagging.

The combined gates require Bun 1.4.x and Node.js 24 or 26 alongside Python; see
the [TypeScript tooling guide](docs/developers-guide.md#typescript-tooling).
