# Architectural decision record (ADR) 0011: Package the browser bundle and adopt an attested release pipeline

## Status

Accepted on 2026-12-01.

The
[2026-12-12 package resource addendum](#2026-12-12-package-resource-addendum)
and the [review indicator addendum](#2026-12-12-review-indicator-addendum)
supersede only the original three-file distribution inventory.

## Date

2026-12-01.

## Context and problem statement

At commit `c1b76c1`, `ishiban serve` resolved `./dist` relative to the process
working directory and required a separately built frontend. The Hatch wheel
carried the Python package and Alembic migrations but not the browser bundle, so
`pip install --user ishiban` produced an application that could not serve its
interface. A source checkout could build the bundle with Bun, but an installed
user has no checkout and must not need Bun or Node.

The project also needs a release process that publishes the same bytes to PyPI
and to a GitHub Release, never overwrites a published filename, proves which
run built those bytes, and can recover safely from an interrupted run. The
repository is a pure-Python application, so Cuprum's native-wheel pipeline is
not a suitable template, but its reconciliation, provenance and telemetry
contracts are.

## Decision drivers

- A wheel installed with pip must serve a usable application with no source
  checkout, Bun or Node.
- The same Python version, frontend version and migrations must move together
  under pip's install, upgrade and uninstall ownership.
- A source distribution must build a wheel that still contains the prepared
  frontend, without invoking Bun.
- No release filename may be replaced once published.
- A re-pushed tag must be safe to rerun and must fail loudly when the two
  destinations already disagree.
- The job holding the PyPI Trusted Publishing credential must resolve no
  third-party Python code and must have no GitHub write access.
- Every phase must leave a bounded, durable outcome record without an external
  telemetry service. A failed checkout uses an inline fallback record because
  the local action is unavailable without the workspace.

## Requirements

### Functional requirements

- The production bundle is built once, from locked frontend dependencies, and
  shipped inside the wheel as package resources.
- `ishiban serve` resolves the bundle through `importlib.resources` and holds
  the resource context open for the server's lifetime.
- `--web-root` remains available for development and tests.
- The wheel and sdist contain the frontend, the migrations, and no private or
  development files.
- The release workflow validates the tag against `pyproject.toml`, attests the
  build, publishes to PyPI through Trusted Publishing, reconciles the GitHub
  Release, and publishes the release only after both destinations agree.

### Technical requirements

- Python 3.14+, Hatchling >=1.27.0,<2, Bun 1.4.3 for the browser build.
- `gh` 2.102.0 or newer for attestation verification.
- Release scripts use only the standard library and run under the workflow's
  pinned Python 3.14.

## Options considered

### Option A: Serve a working-directory bundle, documented as a developer setup

This preserves the status quo. It fails the central requirement: an installed
wheel remains unusable without a checkout and Bun.

### Option B: Build the frontend on first run

This would make the installed application depend on Bun and network access at
runtime, and would put mutable generated files under the installation. It
breaks pip's ownership and offline use.

### Option C: Ship the prepared bundle as package resources (chosen)

The bundle is built in CI before the distributions are assembled, selected as a
Hatch artefact for both targets, and resolved from the installed package. The
sdist carries the prepared bundle, so a source build does not need Bun.

## Decision outcome

### Package resource ownership

`pyproject.toml` selects exactly `ishiban/web/index.html`, `app.js` and
`styles.css` as Hatch artefacts for the wheel and the sdist. The three-file
list is the distribution contract. `migrations` remains force-included at
`ishiban/migrations`, and `ishiban/storage/database.py` already prefers that
packaged directory.

`ishiban/web_resources.py` yields a real directory from
`importlib.resources.files("ishiban") / "web"` through `as_file()`. `serve`
enters that context before calling `create_app` and keeps it open until
`uvicorn.run` returns, so a loader that extracts to a temporary directory
cannot remove assets while they are being served. The CLI translates a missing
bundle into the existing `cyclopts.ValidationError` style and names both
remedies: install a release wheel, or run `bun run build` in a source checkout.

### The sdist contract

The sdist uses a member-level allowlist, not a directory-level one. It accepts
the generated `pyproject.toml`, `README.md`, `LICENSE`, `.gitignore` and
`PKG-INFO`; the Python modules named by the reviewed package manifest; the
three prepared frontend artefacts; and the reviewed files under `migrations/`
and `ishiban/migrations/`. Hatch always emits `.gitignore`, `PKG-INFO`, the
readme and the licence, and the inspector requires them rather than merely
permitting them. Hidden path segments, extra web assets, extra migration files
and unreviewed wheel metadata are rejected. Excludes name the development and
private paths that must never travel: `.github`, `docs`, `node_modules`,
`reference`, `scripts`, `tests`, `.ishiban`, `.venv`, `__pycache__`, compiled
Python and OS metadata.

The sdist therefore contains the prepared frontend rather than the frontend
sources. Building a wheel from it is a pure Python build and never invokes Bun.
Installing the published wheel never requires Bun or Node. Both claims are
exercised by `make test-dist`, which installs the direct wheel and the wheel
rebuilt from the sdist into clean environments.

### The release pipeline

The pipeline is adapted from leynos/cuprum at source commit
`2d7da55583e625872ebc341292d9afa1961e1d6b`. It is not copied wholesale: Cuprum
builds a Rust extension, and Ishiban is pure Python.

| Cuprum part                                         | Ishiban outcome | Reason                                                                                                                                               |
| --------------------------------------------------- | --------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------- |
| `.github/workflows/release.yml`                     | Adapted         | Same job ordering, reconciliation and provenance policy; Ishiban job names, Python 3.14 setup, no Cargo, and `github-assets`/`finalize` split.       |
| `.github/workflows/build-wheels.yml`                | Rewritten       | One pure sdist-then-wheel build; no native matrix, manylinux containers, QEMU, Maturin or cibuildwheel.                                              |
| `.github/actions/release-telemetry/action.yml`      | Reused          | Same fail-open record and 90-day upload contract.                                                                                                    |
| `docs/adrs/adr-0017-release-pipeline.md`            | Adapted         | Rationale retained in this ADR; native-wheel sections and Cargo checks omitted.                                                                      |
| `scripts/release_assets.py`                         | Adapted         | Ishiban index URL and project name; staging split into `release_staging.py`; dataclass fields use builtin types.                                     |
| `scripts/release_assets_cli.py`                     | Adapted         | Same subcommands and `GITHUB_OUTPUT` protocol.                                                                                                       |
| `scripts/release_version.py`                        | Adapted         | Compares `TAG_VERSION` exactly and reports prerelease status.                                                                                        |
| `scripts/release_gh_version.py`                     | Reused          | Same 2.102.0 minimum and failure behaviour.                                                                                                          |
| `scripts/release_provenance.py`                     | Reused          | Same subject parser and fail-closed record contract.                                                                                                 |
| `scripts/release_github_upload.py`                  | Adapted         | Same upload-set assembly and provenance gate.                                                                                                        |
| `scripts/release_telemetry.py`                      | Adapted         | Schema 2, with a `build` operation for the reusable build phase.                                                                                     |
| Cuprum release tests and helpers                    | Adapted         | Ported into flat `tests/release_*_support.py` modules and `tests/test_release_*.py`; Cuprum's conftest, benchmark and CrossHair support are omitted. |
| Cargo/Maturin checks and `ensure-cargo-version`     | Omitted         | No Rust manifest or native build.                                                                                                                    |
| Native-wheel matrix, manylinux, QEMU and ABI policy | Omitted         | The wheel is `py3-none-any`.                                                                                                                         |
| Cuprum runner placement and cache keys              | Omitted         | No native build lanes to place.                                                                                                                      |

The workflow keeps the guarantees that matter for Ishiban:

- the tag version must equal `pyproject.toml` exactly, and prerelease spelling
  is reported from that same string;
- every release shares one concurrency group, queues rather than cancels, and
  retains up to 100 pending runs;
- the build hands on exactly one wheel and one sdist, both attested;
- GitHub assets carried from an earlier run are verified against the
  repository, `release.yml`, the tag ref, the triggering commit, the SLSA v1
  predicate and denial of self-hosted runners; PyPI bytes uploaded to GitHub
  use the same identity and pin the source digest;
- PyPI publishing uses Trusted Publishing and `skip-existing`, and the job
  holds no `GH_TOKEN`;
- an open or zero-byte GitHub asset that occupies an expected filename after
  an interrupted upload, or a completed Sigstore bundle whose digest differs
  from the staged bundle, is removed before reconciliation by the numeric REST
  asset ID carried in its `apiUrl`; completed distributions and matching
  bundles are never touched, and `gh` reports a GraphQL node ID in `id` that
  the REST endpoint rejects;
- PyPI-held bytes that also appear on the GitHub Release must have verified
  carried provenance when they differ from this run's attested build; a name
  only PyPI holds was written by Trusted Publishing and is not a carried asset;
- a successful PyPI index response must list every local artefact in
  `github-assets` and `finalize`; an absent (404) or stale response is retried
  within a fixed bound and then fails, rather than staging from an incomplete
  view, and the final response is recorded for telemetry before the failure;
- no upload uses `--clobber`;
- the GitHub Release remains a draft until both destinations hold the same
  digest for every filename and the attached Sigstore bundle matches the staged
  bundle;
- each phase writes a bounded telemetry record even when it fails.

The `gh` minimum is 2.102.0, which includes the fixes for
[GHSA-wjmr-j3rp-mh2g](https://github.com/cli/cli/security/advisories/GHSA-wjmr-j3rp-mh2g)
and
[GHSA-4mq3-hpgx-9cx8](https://github.com/cli/cli/security/advisories/GHSA-4mq3-hpgx-9cx8).
The version is checked before any attestation or publication.

### Release status and related work

No authorized release has completed. The unreleased 0.1.0 version remains the
only declared version, and the operator procedure is documented in
[Release process](../release-process.md). Mutable state still defaults to
`.ishiban/`; its move to the XDG state directory is tracked separately in
[#19](https://github.com/leynos/ishiban/issues/19). The missing-Bun coverage
workflow defect tracked by [#17](https://github.com/leynos/ishiban/issues/17)
remains open and is not concealed or fixed by this release work.

## Consequences

- An installed wheel serves its own bundle; a source checkout may still use
  `--web-root` for a development build.
- Distribution contents are checked directly on the archive bytes, so a build
  configuration change cannot silently drop the frontend or ship private files.
- Release jobs are least-privilege and the PyPI credential never coexists with
  GitHub write access or third-party Python resolution.
- A divergent filename blocks publication until an administrator removes the
  offending GitHub asset; PyPI filenames can never be replaced.
- The release scripts intentionally diverge from the Cyclopts and Cuprum
  scripting baseline. That divergence is confined to modules that run only
  inside the release workflow.

## Known risks

- The reconciliation precedence is a single point of correctness. It is
  covered by model-based tests, controlled holdings and the workflow contract
  tests, but a defect would choose the wrong canonical bytes.
- The PyPI simple index is the source of truth for existing filenames; an
  index outage that returns neither 404 nor 2xx fails the phase rather than
  guessing.
- Attestation verification depends on the runner's `gh` and on GitHub's
  attestation store; neither is under this repository's control.

## 2026-12-12 package resource addendum

The current reviewed distribution inventory contains five web resources:
`index.html`, `app.js`, `styles.css`, `favicon.ico` and `favicon.png`. The
wheel and sdist select all five through `pyproject.toml`, and the archive
inspector derives its web allowlist from `WEB_FILES`. This replaces the
three-file inventory in the accepted package ownership and sdist sections
above. The packaged frontend remains prepared before distribution, and an
installed wheel still requires neither Bun nor a source checkout.

## 2026-12-12 review indicator addendum

The idle task indicator adds `coderabbit-rabbit.svg` and its accompanying
licence notice `coderabbit-rabbit-OFL.txt` (SIL Open Font License 1.1) to the
five web resources in the package resource addendum. The build copies the
monochrome Noto Emoji rabbit outline and its OFL-1.1 text into the prepared
frontend. Both the wheel and the sdist include the same seven resources. The
archive inspector requires both files in each archive. Installed-server tests
exercise the SVG's static URL.
