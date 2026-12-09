# Release process

This document is the operator procedure for publishing Ishiban. It records the
external configuration the pipeline depends on, the tagging rules, the recovery
paths, and the toolchain pins. The governing decision is
[ADR 0011](adrs/adr-0011-packaged-frontend-and-release-pipeline.md).

## Status

Ishiban 0.1.0 is unreleased. No authorized release has completed: no wheel,
sdist or tag has been published on PyPI or as a GitHub Release. Nothing in this
document is evidence that a publication occurred. A release is complete only
when an authorized operator has run the tag workflow and `finalize` has made
the GitHub Release visible.

## External setup to verify

The workflow cannot create these settings. Before the first authorized tag,
confirm each item in the repository and organization settings.

### PyPI Trusted Publishing

- The `ishiban` project exists on PyPI, or the first upload may create it under
  a pending publisher.
- Its Trusted Publisher names owner `leynos`, repository `ishiban`, workflow
  `release.yml`, and environment `pypi`.
- No PyPI API token is stored in the repository, the environment, or the
  workflow. Publishing uses the OpenID Connect token from
  `pypa/gh-action-pypi-publish`.

### GitHub environment and tag protection

- The `pypi` environment exists and its deployment branches or tags allow the
  release tag pattern. Add required reviewers if publication needs a second
  human approval.
- Tags matching `v*.*.*` are protected so only the release operator can create
  or move them.
- Actions are allowed the permissions the workflow declares per job:
  `contents`, `id-token` and `attestations`. The workflow grants nothing at the
  top level.

### GitHub CLI

Every job that verifies provenance or publishes runs `gh`. The required minimum
is 2.102.0; `scripts/release_gh_version.py` fails the job on an older release
or on output it cannot parse. The version is checked in `version` before any
attestation or PyPI publication, and again in the jobs that verify carried or
PyPI bytes.

## Toolchain pins

| Tool                              | Pin                         | Where                                                 |
| --------------------------------- | --------------------------- | ----------------------------------------------------- |
| Python                            | 3.14                        | `requires-python`, every release job's `setup-python` |
| Bun                               | 1.4.3                       | `package.json` `packageManager`, `build-wheels.yml`   |
| Hatchling                         | `>=1.27.0,<2`               | `build-system.requires`                               |
| `build` frontend                  | 1.6.1                       | `Makefile` `BUILD_VERSION`                            |
| GitHub CLI                        | 2.102.0 or newer            | `scripts/release_gh_version.py`                       |
| `pypa/gh-action-pypi-publish`     | commit pin in `release.yml` | release workflow                                      |
| `actions/attest-build-provenance` | commit pin in `release.yml` | release workflow                                      |

The build sets `SOURCE_DATE_EPOCH` from the tag commit's timestamp, so a
rebuild of the same commit is reproducible where the backend allows it.
Hatchling always adds `.gitignore`, `PKG-INFO`, the readme and the licence to
the sdist; the inspector treats those as mandatory, not stray.

## Preparing a release

1. Confirm the expected version. The project is unreleased, so the first
   authorized release starts from `0.1.0` unless the maintainers decide
   otherwise.
2. Set `project.version` in `pyproject.toml` to the exact release version.
   The tag is `v` followed by that string. Prereleases use the same spelling,
   for example `0.2.0-beta1` in `pyproject.toml` and `v0.2.0-beta1` as the tag.
   `scripts/release_version.py` compares the strings exactly and reports
   whether the version is a prerelease.
3. Run the local gates: `make check-fmt`, `make lint`, `make typecheck`,
   `make test`, `make markdownlint`, `make nixie`, and `make test-dist`. The
   last target builds the frontend, the sdist and the wheel, inspects the
   archives, and installs both wheels into clean environments.
4. Commit the version change and merge it through the normal review process.
5. Create and push an annotated tag for that commit. Do not move a tag after it
   has been pushed; provenance and carried-asset checks bind to the tag and the
   commit it names. The workflow resolves the live tag before each publication
   and fails when it no longer names the triggering commit.

The tag push starts `.github/workflows/release.yml`. Every release run shares
one concurrency group with `cancel-in-progress: false` and `queue: max`, so
runs for different tags cannot reconcile the same destinations at once and up
to 100 pending runs are retained rather than cancelled.

## Pipeline phases

| Phase         | Job             | Outcome                                                                                                                                                     |
| ------------- | --------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Version       | `version`       | Tag equals `pyproject.toml`; prerelease status and `gh` version recorded.                                                                                   |
| Build         | `build`         | `build-wheels.yml` builds the bundle, sdist and wheel, inspects and installs them, and uploads one `distributions` artefact.                                |
| Attest        | `attest`        | Exactly one wheel and one sdist are attested; a run-unique Sigstore bundle is staged.                                                                       |
| Draft         | `draft-release` | The tag's GitHub Release is created or reused as a draft; existing assets and their provenance are snapshotted.                                             |
| PyPI          | `publish-pypi`  | Filenames PyPI already holds are skipped; the remainder is published with Trusted Publishing and `skip-existing`.                                           |
| GitHub assets | `github-assets` | Missing assets are fetched from PyPI, checked against the index digest and approved provenance, and uploaded without `--clobber`.                           |
| Finalize      | `finalize`      | Both destinations must hold the same digest for every filename and the attached bundle must match the staged bundle; only then is the release made visible. |

Every phase that reaches its telemetry step writes a
`release_phase_outcomes_total` record through
`.github/actions/release-telemetry` and uploads it with 90-day retention. The
record is fail-open: telemetry never blocks or fails a release. A job whose
checkout fails cannot load the local action, so each job also carries a bounded
inline fallback that writes a setup-failure record and uploads it without
reading the workspace.

Do not edit a draft's assets while `finalize` is running. It re-lists the live
release immediately before publication and fails rather than publishing a
partial asset set.

Before publication, `finalize` downloads every live GitHub asset whose filename
PyPI also holds and verifies its build provenance against the tag and
triggering commit. An asset added to the draft after the snapshot therefore
cannot be published without approved provenance.

The attached Sigstore bundle attests the artefacts this run built. Bytes
carried from PyPI are fetched and checked in `github-assets` against the
repository's stored attestations for the triggering commit, so the attached
bundle does not cover them. Verify a carried file with
`gh attestation verify <file> --repo leynos/ishiban --source-digest <commit>`.

## Recovery

The pipeline is designed to be rerun. Prefer rerunning the tag workflow over
manual repair.

### A run stopped before or during PyPI

Rerun the tag workflow. The queued run rebuilds, re-attests, and reconciles
against both destinations. PyPI filenames the interrupted run already accepted
are skipped by `skip-existing`; nothing is overwritten.

### The GitHub Release is still a draft

This is the expected state after any failure before `finalize`. Fix the named
failure and rerun. Do not publish the draft by hand: the digest and provenance
checks exist to prevent unverified bytes from becoming visible.

### The destinations hold different bytes for one filename

`finalize` fails and names the filename. PyPI bytes are canonical and cannot be
deleted. An administrator must delete the offending asset from the GitHub
Release, then rerun the tag workflow so reconciliation can proceed without
ambiguity. This is deliberate friction: it can only happen for a name that
predates the current no-overwrite policy or was uploaded outside the workflow.

### A carried GitHub asset cannot be verified

`stage-pypi` refuses to send unverified differing bytes to PyPI. The same gate
applies when PyPI already holds a name that also appears on the GitHub Release
with the same bytes: if those bytes differ from this run's attested build, the
carried GitHub asset must have approved provenance before the release can
publish. A name only PyPI holds was written by Trusted Publishing and is not a
carried asset. Rerun once to recheck the reported digest and provenance. If it
still fails, delete the named GitHub Release asset and rerun. A filename PyPI
does not hold then takes this run's attested file; a filename PyPI already
holds keeps PyPI's existing bytes as canonical, and the release can proceed
only with verified provenance for them.

### The index is stale after a publication

`github-assets` and `finalize` require a successful PyPI index response to list
every local artefact. An absent index (HTTP 404) and a stale 200 response are
both retried within the same six attempts as a transient failure. If the index
is still absent or incomplete, the job fails rather than staging from an
incomplete view. Rerun the tag workflow once PyPI's index has caught up.

### An interrupted GitHub upload leaves an incomplete asset

A failed upload can leave an open or zero-byte asset occupying an expected
filename. `draft-release` and `github-assets` remove only those incomplete
expected assets before they snapshot or list the release. The cleanup also
covers this run's Sigstore bundle: a completed bundle whose digest differs from
the staged bundle is stale and is replaced, while a matching bundle is kept.
The deletion uses the numeric REST asset ID carried in the record's `apiUrl`;
the `id` that `gh release view` reports is a GraphQL node ID and is not
accepted by the REST endpoint. Completed distributions are never touched. A
rerun therefore repairs that state without `--clobber`.

### A PyPI download does not match the index

`check-fetched` fails before any upload. Rerun the tag workflow to fetch a
fresh index and download. If the mismatch persists, stop and investigate the
PyPI-side record; do not upload the mismatched bytes.

### The tag names a different commit

Provenance verification pins the tag ref and, for PyPI bytes, the triggering
commit. If the tag was moved, restore it to the commit that built the published
bytes and rerun. A tag must not be retargeted as a recovery method.

### A filename must change

PyPI never reuses a filename. Once a file is published, a corrected artefact
requires a new version, for example a post-release, not a replacement upload.
Deleting the GitHub asset does not make the PyPI filename reusable.

## Verification checklist

Before declaring a release complete:

- `version` reports the expected prerelease status and a `gh` version of at
  least 2.102.0.
- `attest` reports exactly one sdist and one wheel.
- `publish-pypi` either uploaded or reported that nothing remained.
- `github-assets` reports `pending` false on a final rerun, or uploaded the
  missing names once.
- `finalize` reports that both destinations hold the same bytes, then publishes
  the release.
- The GitHub Release lists the wheel, the sdist and the run's Sigstore bundle.
  The bundle attests this run's build; carried PyPI bytes verify through the
  repository attestation store as described above.
- The `release-telemetry-*` artefacts exist for each phase that reached its
  telemetry step.

## Package resource ownership

The wheel owns the browser bundle at `ishiban/web/` and the migrations at
`ishiban/migrations/`. `ishiban serve` resolves the bundle through
`importlib.resources` and keeps the resource context open for the server's
lifetime. The sdist carries the prepared bundle, so building a wheel from it
never invokes Bun. Mutable state remains outside the package; see
[#19](https://github.com/leynos/ishiban/issues/19) for the planned XDG default.

The missing-Bun coverage workflow defect tracked by
[#17](https://github.com/leynos/ishiban/issues/17) remains open. This release
work does not conceal or fix it.
