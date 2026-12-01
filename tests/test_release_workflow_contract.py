"""Structural contracts of the release workflow and of every ``run`` script.

These read the parsed workflow rather than executing it: which job holds which
token scope, what gates the upload, and which values may reach a shell. The
executed behaviour of the same steps lives in
``tests/test_release_publish_steps.py`` and
``tests/test_release_github_steps.py``.
"""

import re
import typing as typ

import yaml

from tests.release_workflow_support import (
    ROOT,
    WORKFLOW,
    job,
    jobs,
    step,
    step_script,
)

_PINNED = re.compile(r"@[0-9a-f]{40}$")
_PYPROJECT_CHECK = "Check the pyproject.toml version against the tag"
_GH_VERSION_CHECK = "Check the GitHub CLI version"
_GH_VERSION_COMMAND = "gh --version | python3 scripts/release_gh_version.py"
_FETCH_INDEX = "Fetch the PyPI index"
_PROVENANCE_STEP = "Verify provenance of PyPI bytes"
_PROVENANCE_DIR = "pypi-provenance"

#: Each job's exact token scopes. Only the GitHub Release jobs may write
#: repository contents, and only the attesting and uploading jobs may mint an
#: OpenID Connect token. `publish-pypi` reads contents only to check out
#: `scripts/`; it sees the draft through `draft-release`'s snapshot instead.
_EXPECTED_PERMISSIONS: typ.Final = {
    "version": {"contents": "read"},
    "build": {"contents": "read"},
    "attest": {"contents": "read", "id-token": "write", "attestations": "write"},
    "publish-pypi": {"contents": "read", "id-token": "write"},
    "draft-release": {"contents": "write", "attestations": "read"},
    "github-assets": {"contents": "write", "attestations": "read"},
    "finalize": {"contents": "write"},
}


def _needs(name: str) -> set[str]:
    """Return every job ``name`` waits on, directly or transitively.

    Returns
    -------
    set[str]
        The selected values.
    """
    declared = job(WORKFLOW, name).get("needs", [])
    direct = (
        {declared}
        if isinstance(declared, str)
        else set(typ.cast("list[str]", declared))
    )
    return direct.union(*(_needs(parent) for parent in direct))


def _uses(job_name: str, prefix: str) -> dict[str, object]:
    """Return the single step of ``job_name`` that uses action ``prefix``.

    Returns
    -------
    dict[str, object]
        The mapped values.
    """
    found = [
        item
        for item in typ.cast(
            "list[dict[str, object]]", job(WORKFLOW, job_name)["steps"]
        )
        if str(item.get("uses", "")).startswith(f"{prefix}@")
    ]
    assert len(found) == 1, f"{job_name} must use {prefix} exactly once"
    assert _PINNED.search(str(found[0]["uses"])), f"{prefix} must be pinned by SHA"
    return found[0]


def _telemetry(job_name: str) -> dict[str, object]:
    """Return one job's final telemetry step.

    Returns
    -------
    dict[str, object]
        The mapped values.
    """
    found = [
        item
        for item in typ.cast(
            "list[dict[str, object]]", job(WORKFLOW, job_name)["steps"]
        )
        if item.get("uses") == "./.github/actions/release-telemetry"
    ]
    assert found, f"{job_name} must record its phase"
    return found[-1]


def test_every_job_holds_only_the_scopes_it_needs() -> None:
    """Nothing inherits a write scope from the top level."""
    document = yaml.safe_load(
        (ROOT / ".github" / "workflows" / WORKFLOW).read_text(encoding="utf-8")
    )
    assert document.get("permissions") == {}, (
        "release.yml must grant nothing at the top level"
    )
    declared = {name: job(WORKFLOW, name).get("permissions") for name in jobs(WORKFLOW)}
    assert declared == _EXPECTED_PERMISSIONS, "Every job holds only the scopes it needs"


def test_checkouts_do_not_persist_the_token() -> None:
    """A checked-out repository must not keep a usable token on disk."""
    checkouts = [
        item
        for name in jobs(WORKFLOW)
        for item in typ.cast(
            "list[dict[str, object]]", job(WORKFLOW, name).get("steps", [])
        )
        if str(item.get("uses", "")).startswith("actions/checkout@")
    ]
    assert checkouts, "the version check must check the repository out"
    assert all(
        typ.cast("dict[str, object]", item["with"])["persist-credentials"] is False
        for item in checkouts
    ), "Checkouts do not persist the token"


def test_the_pypi_upload_runs_in_the_pypi_environment() -> None:
    """Trusted Publishing is bound to the protected ``pypi`` environment."""
    assert job(WORKFLOW, "publish-pypi")["environment"] == {
        "name": "pypi",
        "url": "https://pypi.org/project/ishiban/",
    }, "The pypi upload runs in the pypi environment"


def test_a_repushed_tag_queues_instead_of_cancelling() -> None:
    """A cancelled release could stop part-way through the upload."""
    document = yaml.safe_load(
        (ROOT / ".github" / "workflows" / WORKFLOW).read_text(encoding="utf-8")
    )
    assert document["concurrency"] == {
        "group": "release-${{ github.ref }}",
        "cancel-in-progress": False,
    }, "A repushed tag queues instead of cancelling"


def test_the_index_lookup_retries_and_is_bounded() -> None:
    """Every index reader shares one bounded, retrying, timed-out lookup."""
    script = step_script("publish-pypi", _FETCH_INDEX)
    for job_name in ("publish-pypi", "github-assets", "finalize"):
        assert step_script(job_name, _FETCH_INDEX) == script, (
            f"{job_name} must use the shared index lookup"
        )
    for fragment in (
        'while [ "${attempt}" -lt 6 ]; do',
        "--connect-timeout 10",
        "--max-time 60",
        "000|429|5??)",
        "attempts=%s",
    ):
        assert fragment in script, f"the index lookup must include {fragment!r}"
    assert "404) echo '{\"files\": []}' > pypi-index.json ;;" in script, (
        "a project absent from PyPI must still read as an empty index"
    )


def test_every_publishing_job_waits_on_the_version_check() -> None:
    """No attestation, upload, or release happens for a mismatched tag."""
    assert _needs("publish-pypi") >= {"attest", "draft-release"}, (
        "PyPI needs the draft's snapshot to carry GitHub's bytes over"
    )
    assert "publish-pypi" in _needs("github-assets"), "GitHub takes PyPI's bytes"
    assert "github-assets" in _needs("finalize"), "the release is published last"
    for name in (
        "attest",
        "publish-pypi",
        "draft-release",
        "github-assets",
        "finalize",
    ):
        assert "version" in _needs(name), f"{name} must wait on version"
    pyproject = step("version", _PYPROJECT_CHECK)
    assert pyproject["env"] == {"TAG_VERSION": "${{ steps.tag.outputs.version }}"}, (
        "the pyproject check must compare against the tag-derived version"
    )


def test_the_cli_version_is_checked_before_anything_is_published() -> None:
    """An old CLI must stop the release before PyPI holds any of its files."""
    found = step("version", _GH_VERSION_CHECK)
    assert "if" not in found, (
        "the early gate must run on every release, including one with no carryover"
    )
    assert step_script("version", _GH_VERSION_CHECK) == _GH_VERSION_COMMAND, (
        "version must use the same version gate as the verifier steps"
    )
    assert _GH_VERSION_COMMAND in step_script("github-assets", _PROVENANCE_STEP), (
        "the verifier step must still check the CLI that verifies attestations"
    )
    recorded = typ.cast("dict[str, object]", _telemetry("version")["with"])["steps"]
    assert "version_mismatch=${{ steps.gh-version.outcome }}" in str(recorded), (
        "version telemetry must record the CLI version outcome"
    )


def test_the_published_artefacts_are_the_attested_ones() -> None:
    """Provenance covers every file, and later jobs ship exactly those bytes."""
    attest = _uses("attest", "actions/attest-build-provenance")
    assert attest["with"] == {"subject-path": "dist/publish/*"}, (
        "The published artefacts are the attested ones"
    )
    for name in ("publish-pypi", "draft-release", "github-assets", "finalize"):
        assert "attest" in _needs(name), f"{name} must wait on the attestation"
        downloads = [
            item["with"]
            for item in typ.cast(
                "list[dict[str, object]]", job(WORKFLOW, name)["steps"]
            )
            if str(item.get("uses", "")).startswith("actions/download-artifact@")
        ]
        assert {"name": "release-dist", "path": "dist"} in downloads, (
            f"{name} must take the attested artefact, not rebuilt files"
        )


def test_the_collection_requires_one_wheel_and_one_sdist() -> None:
    """The attested handoff must not silently accept a missing distribution."""
    script = step_script("attest", "Collect release artefacts")
    for fragment in (
        "wheels=(dist/publish/*.whl)",
        "sdists=(dist/publish/*.tar.gz)",
        '"${#wheels[@]}" -ne 1',
        '"${#sdists[@]}" -ne 1',
        "Expected exactly one wheel and one source distribution.",
    ):
        assert fragment in script, f"collection must enforce {fragment!r}"


def test_carried_assets_are_verified_before_they_reach_the_pypi_job() -> None:
    """The draft snapshot hands policy-verified records to the token-free job."""
    draft_steps = typ.cast(
        "list[dict[str, object]]", job(WORKFLOW, "draft-release")["steps"]
    )
    names = [item.get("name") for item in draft_steps]
    handoff = next(
        index for index, item in enumerate(draft_steps) if item.get("id") == "handoff"
    )
    assert (
        names.index("Snapshot the release assets")
        < names.index("Verify carried asset provenance")
        < handoff
    ), "verification must precede handoff"

    verifier = step_script("draft-release", "Verify carried asset provenance")
    for fragment in (
        "carryover_file=github-state/carryover.txt",
        'if [ ! -f "${carryover_file}" ]; then',
        'if [ ! -s "${carryover_file}" ]; then',
        'echo "verification_failures=0" >> "${GITHUB_OUTPUT}"',
        "required_version=2.102.0",
        "sort -V",
        '--repo "${GH_REPO}"',
        '--signer-workflow "${GH_REPO}/.github/workflows/release.yml"',
        '--source-ref "${GITHUB_REF}"',
        "--deny-self-hosted-runners",
        "--format json",
        'rm -f "${record}"',
        "verification_failures=$((verification_failures + 1))",
        '>> "${GITHUB_OUTPUT}"',
        "::warning title=attestation::",
    ):
        assert fragment in verifier, f"the verifier must enforce {fragment!r}"
    assert verifier.index('if [ ! -s "${carryover_file}" ]; then') < verifier.index(
        "required_version=2.102.0"
    ), "the CLI minimum applies only when carried assets need verification"
    assert "${{" not in verifier, (
        "the verifier script must not interpolate workflow expressions"
    )

    pending = step_script("publish-pypi", "Skip artefacts already on PyPI")
    assert "--provenance github-state/provenance" in pending, (
        "PyPI staging must receive the verifier records"
    )
    telemetry = typ.cast("dict[str, object]", _telemetry("draft-release")["with"])
    assert "attestation=${{ steps.attestation.outcome }}" in str(telemetry["steps"]), (
        "Carried assets are verified before they reach the pypi job"
    )
    assert telemetry["verification-failures"] == (
        "${{ steps.attestation.outputs.verification_failures }}"
    ), "Carried assets are verified before they reach the pypi job"
    pypi_telemetry = typ.cast("dict[str, object]", _telemetry("publish-pypi")["with"])
    assert "digest_mismatch=${{ steps.pending.outcome }}" in str(
        pypi_telemetry["steps"]
    ), "Carried assets are verified before they reach the pypi job"


def test_the_upload_keeps_pypi_attestations_and_is_idempotent() -> None:
    """PEP 740 attestations stay on, and a partial earlier upload is tolerated."""
    upload = _uses("publish-pypi", "pypa/gh-action-pypi-publish")
    assert upload["if"] == "steps.pending.outputs.remaining == 'true'", (
        "The upload keeps pypi attestations and is idempotent"
    )
    assert upload["with"] == {"packages-dir": "dist/publish/", "skip-existing": True}, (
        "The upload keeps pypi attestations and is idempotent"
    )


def test_the_release_is_published_only_after_pypi() -> None:
    """A failed upload or a digest mismatch leaves the GitHub Release a draft."""
    assert {"draft-release", "publish-pypi", "github-assets"} <= _needs("finalize"), (
        "The release is published only after pypi"
    )
    assert "--draft" in step_script(
        "draft-release", "Create or reuse the draft release"
    ), "The release is published only after pypi"
    names = [
        item.get("name")
        for item in typ.cast(
            "list[dict[str, object]]", job(WORKFLOW, "finalize")["steps"]
        )
    ]
    assert names.index("Check both destinations hold the same bytes") < names.index(
        "Publish the GitHub Release"
    ), "the digests must be compared before the release becomes visible"
    assert "--draft=false" in step_script("finalize", "Publish the GitHub Release"), (
        "The release is published only after pypi"
    )


def test_pypi_bytes_are_verified_before_the_release_upload() -> None:
    """Fetched PyPI bytes need approved provenance, not just the index digest."""
    found = step("github-assets", _PROVENANCE_STEP)
    assert "if" not in found, (
        "the gate must run unconditionally, even with an empty fetch list"
    )
    script = step_script("github-assets", _PROVENANCE_STEP)
    for fragment in (
        "gh --version | python3 scripts/release_gh_version.py",
        f"mkdir -p {_PROVENANCE_DIR}",
        '--repo "${GITHUB_REPOSITORY}"',
        '--signer-workflow "${GITHUB_REPOSITORY}/.github/workflows/release.yml"',
        '--source-ref "${GITHUB_REF}"',
        '--source-digest "${GITHUB_SHA}"',
        "--predicate-type https://slsa.dev/provenance/v1",
        "--deny-self-hosted-runners",
        "--format json",
        f'record="{_PROVENANCE_DIR}/${{name}}.json"',
        'rm -f "${record}"',
        "failed=0",
        "failed=1",
        '[ "${failed}" -eq 0 ] || exit 1',
        "::error title=pypi-provenance::",
        "check-provenance --publish dist/publish",
        "--index pypi-index.json",
        "--output github-upload",
        f"--provenance {_PROVENANCE_DIR}",
    ):
        assert fragment in script, f"the provenance gate must include {fragment!r}"
    assert "${{" not in script, (
        "the provenance script must not interpolate workflow expressions"
    )
    assert "done < pypi-fetch.tsv" in script, (
        "only the files actually fetched from PyPI need verification"
    )
    loop = script.partition("done < pypi-fetch.tsv")[0]
    assert "exit 1" not in loop, (
        "a failed verification must not stop the remaining checks"
    )
    telemetry = typ.cast("dict[str, object]", _telemetry("github-assets")["with"])
    assert "attestation=${{ steps.pypi-provenance.outcome }}" in str(
        telemetry["steps"]
    ), "provenance failures must not count as setup"


def test_every_scripts_checkout_is_sparse_and_credential_free() -> None:
    """The jobs that run `scripts/` fetch it and the telemetry action only."""
    expected = {
        "persist-credentials": False,
        "sparse-checkout": "scripts\n.github/actions/release-telemetry\n",
    }
    for name in (
        "attest",
        "draft-release",
        "publish-pypi",
        "github-assets",
        "finalize",
    ):
        assert _uses(name, "actions/checkout")["with"] == expected, (
            f"{name} must check out only what its steps run"
        )
