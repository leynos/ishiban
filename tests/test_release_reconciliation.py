"""End-to-end behaviour of the release's asset reconciliation across its jobs.

Each test runs the checked-in steps of ``draft-release``, ``publish-pypi``,
``github-assets``, and ``finalize`` in order, against ``gh`` and ``curl``
stand-ins whose directories hold the GitHub Release's assets and PyPI's files.
The one step that cannot run here, pypa's upload action, is modelled as
copying the staged files to PyPI without overwriting, which is what
``skip-existing`` promises. The assertions are about bytes: every name ends up
identical on both sides, taken from PyPI first, then GitHub, then this run, and
nothing is replaced.
"""

import json
import shutil
import sys
import typing as typ

import pytest

from tests.release_asset_provenance import provenance_record, sha256_hex
from tests.release_fake_release import (
    FakeRelease,
    fake_release,
)
from tests.release_reconciliation_support import (
    ARTEFACTS,
    BUNDLE,
    PRE_PROVENANCE,
    SDIST,
    WHEEL,
    draft_and_publish_pypi,
    finalize,
    holdings,
    job_directory,
    job_path,
    local,
    seeded,
    step,
    upload_github_assets,
)
from tests.release_workflow_support import (
    outputs,
    run_bash,
    step_script,
)

if typ.TYPE_CHECKING:
    import pathlib

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="The release workflow's steps run under Bash on Linux.",
)


@pytest.fixture
def fake(tmp_path: pathlib.Path) -> FakeRelease:
    """Return the seeded destinations with both canonical bytes attested.

    Returns
    -------
    FakeRelease
        The fake destinations, ready for a successful publish.
    """
    return seeded(tmp_path)


def test_every_name_converges_on_its_canonical_bytes(fake: FakeRelease) -> None:
    """PyPI's bytes win, then GitHub's, then this run's, on both sides."""
    draft_and_publish_pypi(fake)
    upload_github_assets(fake)
    finalize(fake)

    expected = {WHEEL: b"pypi", SDIST: b"github"}
    assert holdings(fake.pypi) == expected, (
        "Every name converges on its canonical bytes"
    )
    assert holdings(fake.github) == {**expected, BUNDLE: b"bundle"}, (
        "Every name converges on its canonical bytes"
    )


def test_a_name_neither_destination_has_uses_this_runs_bytes(
    tmp_path: pathlib.Path,
) -> None:
    """A fresh release publishes this run's attested build to both sides."""
    release = fake_release(tmp_path)
    draft_and_publish_pypi(release)
    upload_github_assets(release)
    finalize(release)

    expected = {name: local(name) for name in ARTEFACTS}
    assert holdings(release.pypi) == expected, (
        "A name neither destination has uses this runs bytes"
    )
    assert holdings(release.github) == {**expected, BUNDLE: b"bundle"}, (
        "A name neither destination has uses this runs bytes"
    )


def test_verified_prior_run_asset_is_published_to_pypi(fake: FakeRelease) -> None:
    """A tag-bound prior attestation permits interrupted-run carryover."""
    draft_and_publish_pypi(fake)

    assert (fake.pypi / SDIST).read_bytes() == b"github", (
        "PyPI must receive the bytes from the approved prior release"
    )
    assert any(call[:2] == ["attestation", "verify"] for call in fake.calls("gh")), (
        "the draft job must verify the carried asset before PyPI staging"
    )


def test_unverified_differing_asset_stops_before_pypi_upload(
    tmp_path: pathlib.Path,
) -> None:
    """An untrusted GitHub asset fails staging before either destination writes."""
    release = fake_release(tmp_path)
    (release.github / SDIST).write_bytes(b"untrusted carried bytes")
    draft, env = job_directory(release, "draft-release")
    step("draft-release", "Snapshot the release assets", draft, env)
    step("draft-release", "Verify carried asset provenance", draft, env)

    pypi, env = job_directory(release, "publish-pypi")
    shutil.copytree(
        job_path(release, "draft-release") / "github-state", pypi / "github-state"
    )
    step("publish-pypi", "Fetch the PyPI index", pypi, env)
    local_bytes = local(SDIST)
    completed = run_bash(
        step_script("publish-pypi", "Skip artefacts already on PyPI"),
        pypi,
        env,
    )

    assert completed.returncode != 0, "unverified release bytes must stop staging"
    assert SDIST in completed.stderr, (
        "the staging failure must name the unverified release asset"
    )
    assert "delete the named asset and rerun" in completed.stderr, (
        "the staging failure must explain the recovery action"
    )
    assert (pypi / "dist" / "publish" / SDIST).read_bytes() == local_bytes, (
        "failed provenance validation must preserve this run's local bytes"
    )
    assert not (release.pypi / SDIST).exists(), "PyPI receives no bytes"


def test_agreeing_pypi_and_github_bytes_still_need_provenance(
    tmp_path: pathlib.Path,
) -> None:
    """Matching digests do not prove who built bytes that differ from this run."""
    release = fake_release(tmp_path)
    untrusted = b"agreed but unverified bytes"
    (release.pypi / WHEEL).write_bytes(untrusted)
    (release.github / WHEEL).write_bytes(untrusted)
    draft, env = job_directory(release, "draft-release")
    step("draft-release", "Snapshot the release assets", draft, env)
    step("draft-release", "Verify carried asset provenance", draft, env)

    pypi, env = job_directory(release, "publish-pypi")
    shutil.copytree(
        job_path(release, "draft-release") / "github-state", pypi / "github-state"
    )
    step("publish-pypi", "Fetch the PyPI index", pypi, env)
    completed = run_bash(
        step_script("publish-pypi", "Skip artefacts already on PyPI"), pypi, env
    )

    assert completed.returncode != 0, "unverified agreed bytes must stop staging"
    assert WHEEL in completed.stderr, "the failure must name the untrusted asset"
    assert (release.pypi / WHEEL).read_bytes() == untrusted, (
        "staging must not modify PyPI"
    )


def test_reported_digest_mismatch_stops_before_pypi_upload(fake: FakeRelease) -> None:
    """Reject carried bytes that disagree with GitHub's release metadata."""
    reported_digest = sha256_hex(b"different release metadata")
    fake.reported_digests[SDIST] = reported_digest
    draft, env = job_directory(fake, "draft-release")
    step("draft-release", "Snapshot the release assets", draft, env)
    step("draft-release", "Verify carried asset provenance", draft, env)

    record = draft / "github-state" / "provenance" / f"{SDIST}.json"
    assert json.loads(record.read_text(encoding="utf-8")) == provenance_record(
        SDIST, sha256_hex(b"github")
    ), "the verifier must attest the downloaded bytes, not the metadata override"

    pypi, env = job_directory(fake, "publish-pypi")
    shutil.copytree(
        job_path(fake, "draft-release") / "github-state", pypi / "github-state"
    )
    step("publish-pypi", "Fetch the PyPI index", pypi, env)
    publish = pypi / "dist" / "publish"
    before_publish = holdings(publish)
    before_pypi = holdings(fake.pypi)
    completed = run_bash(
        step_script("publish-pypi", "Skip artefacts already on PyPI"), pypi, env
    )

    assert completed.returncode != 0, "mismatched release metadata must stop staging"
    assert SDIST in completed.stderr, "the error must name the carried asset"
    assert f"expected {reported_digest}" in completed.stderr, (
        "the error must identify the independently reported digest"
    )
    assert holdings(publish) == before_publish, "staging must not change local bytes"
    assert holdings(fake.pypi) == before_pypi, "PyPI must receive no uploaded bytes"


def test_each_destination_is_sent_only_what_it_lacks(fake: FakeRelease) -> None:
    """GitHub is sent only the PyPI-held wheel and the bundle."""
    draft_and_publish_pypi(fake)
    upload_github_assets(fake)
    finalize(fake)

    uploads = [call for call in fake.calls("gh") if call[:2] == ["release", "upload"]]
    assert len(uploads) == 1, uploads
    sent = sorted(path.rsplit("/", 1)[-1] for path in uploads[0][3:])
    assert sent == sorted((WHEEL, BUNDLE)), (
        "Each destination is sent only what it lacks"
    )
    assert not any("--clobber" in call for call in fake.calls("gh")), (
        "Each destination is sent only what it lacks"
    )


def test_a_rerun_after_success_uploads_nothing(fake: FakeRelease) -> None:
    """A second complete run finds every name on both sides and changes nothing."""
    draft_and_publish_pypi(fake)
    upload_github_assets(fake)
    finalize(fake)
    before = (holdings(fake.pypi), holdings(fake.github))
    for job in ("draft-release", "publish-pypi", "github-assets", "finalize"):
        shutil.rmtree(job_path(fake, job))

    draft_and_publish_pypi(fake)
    upload_github_assets(fake)
    finalize(fake, publish=False)

    assert (holdings(fake.pypi), holdings(fake.github)) == before, (
        "A rerun after success uploads nothing"
    )
    assert outputs(job_path(fake, "publish-pypi") / "output")["remaining"] == "false", (
        "A rerun after success uploads nothing"
    )
    assert outputs(job_path(fake, "github-assets") / "output")["pending"] == "false", (
        "A rerun after success uploads nothing"
    )


def test_the_check_fails_when_the_destinations_disagree(
    tmp_path: pathlib.Path,
) -> None:
    """Differing bytes under one name stop the release before it is visible."""
    release = fake_release(tmp_path)
    (release.pypi / WHEEL).write_bytes(b"same")
    (release.github / WHEEL).write_bytes(b"same")
    (release.pypi / SDIST).write_bytes(b"same")
    (release.github / SDIST).write_bytes(b"clobbered by an earlier workflow")
    release.attest_pypi_holdings()

    cwd, env = job_directory(release, "finalize")
    step("finalize", "Fetch the PyPI index", cwd, env)
    step("finalize", "List the release assets", cwd, env)
    completed = run_bash(
        step_script("finalize", "Check both destinations hold the same bytes"),
        cwd,
        env,
    )

    assert completed.returncode != 0, "a digest mismatch must fail the release"
    assert f"{SDIST} differs" in completed.stderr, (
        "The check fails when the destinations disagree"
    )
    assert (
        release.github / SDIST
    ).read_bytes() == b"clobbered by an earlier workflow", (
        "The check fails when the destinations disagree"
    )


def _drop_attestation(fake: FakeRelease, name: str) -> None:
    """Remove the recorded attestation for one asset name."""
    records = json.loads(fake.attestations.read_text(encoding="utf-8"))
    fake.attestations.write_text(
        json.dumps([record for record in records if record["subject_name"] != name]),
        encoding="utf-8",
    )


def test_only_the_unapproved_post_snapshot_asset_stops_publication(
    fake: FakeRelease,
) -> None:
    """An unapproved wheel added after the snapshot stops publication."""
    draft_and_publish_pypi(fake)
    _drop_attestation(fake, WHEEL)
    shutil.copyfile(fake.pypi / WHEEL, fake.github / WHEEL)
    upload_github_assets(fake)

    with pytest.raises(AssertionError, match=WHEEL):
        finalize(fake)

    assert not any(call[:2] == ["release", "edit"] for call in fake.calls("gh")), (
        "publication must not run after an unapproved asset"
    )


def test_a_github_held_pypi_asset_needs_provenance(fake: FakeRelease) -> None:
    """An asset added after the snapshot still needs approved provenance."""
    draft_and_publish_pypi(fake)
    upload_github_assets(fake)
    fake.attestations.write_text("[]", encoding="utf-8")

    with pytest.raises(AssertionError, match="held-provenance"):
        finalize(fake)


def test_a_differing_attached_bundle_stops_publication(fake: FakeRelease) -> None:
    """The attached bundle must match this run's staged bundle byte for byte."""
    draft_and_publish_pypi(fake)
    upload_github_assets(fake)
    (fake.github / BUNDLE).write_bytes(b"stale attached bundle")
    cwd, env = job_directory(fake, "finalize")
    step("finalize", "Fetch the PyPI index", cwd, env)
    step("finalize", "List the release assets", cwd, env)

    completed = run_bash(
        step_script("finalize", "Check both destinations hold the same bytes"),
        cwd,
        env,
    )

    assert completed.returncode != 0, "a differing bundle must stop publication"
    assert BUNDLE in completed.stderr, "the failure must name the attached bundle"
    assert "differs" in completed.stderr, (
        "the failure must describe the bundle digest disagreement"
    )


def test_bytes_that_do_not_match_the_index_are_never_uploaded(
    fake: FakeRelease,
) -> None:
    """A PyPI download whose digest differs from the index stops the upload."""
    draft_and_publish_pypi(fake)
    cwd, env = job_directory(fake, "github-assets")
    shutil.copytree(
        job_path(fake, "draft-release") / "github-state", cwd / "github-state"
    )
    for name in PRE_PROVENANCE[:2]:
        step("github-assets", name, cwd, env)
    (fake.pypi / WHEEL).write_bytes(b"tampered in transit")
    step("github-assets", PRE_PROVENANCE[2], cwd, env)

    completed = run_bash(step_script("github-assets", PRE_PROVENANCE[3]), cwd, env)

    assert completed.returncode != 0, "a download must match PyPI's digest"
    assert WHEEL in completed.stderr, (
        "Bytes that do not match the index are never uploaded"
    )
    assert WHEEL not in holdings(fake.github), (
        "Bytes that do not match the index are never uploaded"
    )


def test_pypi_downloads_retry_and_are_bounded(fake: FakeRelease) -> None:
    """Every PyPI file download keeps the retry and timeout flags."""
    draft_and_publish_pypi(fake)
    upload_github_assets(fake)
    finalize(fake)

    downloads = [call for call in fake.calls("curl") if "--fail" in call]
    assert downloads, "the PyPI-only name must be fetched from PyPI"
    for call in downloads:
        joined = " ".join(call)
        for flag in ("--retry 5", "--retry-all-errors", "--connect-timeout 10"):
            assert flag in joined, f"a PyPI download must pass {flag}"
