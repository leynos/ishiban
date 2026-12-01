"""Provenance gates around the bytes the GitHub Release publishes.

``github-assets`` must not upload PyPI bytes whose build provenance this
repository's release workflow did not attest, and ``publish-pypi`` must not
carry GitHub bytes whose provenance it cannot verify. These tests pin the
refusals, the identity policy, the CLI minimum, and the path that succeeds.
"""

import sys
import typing as typ

import pytest

from tests.release_fake_release import (
    AttestationOverrides,
    fake_release,
)
from tests.release_reconciliation_support import (
    PREDICATE_TYPE,
    SDIST,
    WHEEL,
    assert_gate_refuses,
    draft_and_publish_pypi,
    finalize,
    holdings,
    ready_to_verify,
    seeded,
    upload_github_assets,
)
from tests.release_workflow_support import (
    run_bash,
    step_script,
)

if typ.TYPE_CHECKING:
    import pathlib

    from syrupy.assertion import SnapshotAssertion

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="The release workflow's steps run under Bash on Linux.",
)


def test_a_fetched_file_without_provenance_is_never_uploaded(
    tmp_path: pathlib.Path,
) -> None:
    """The index digest alone must not place bytes on the release."""
    release = fake_release(tmp_path)
    (release.pypi / WHEEL).write_bytes(b"pypi without provenance")
    cwd, env = ready_to_verify(release)

    completed = assert_gate_refuses(release, cwd, env)

    assert "Could not verify build provenance" in completed.stderr, (
        "the step must report the failed verification"
    )


def test_an_attested_pypi_file_carries_over_to_the_release(
    tmp_path: pathlib.Path,
) -> None:
    """PyPI's bytes may be uploaded when this tag and commit attested them."""
    release = seeded(tmp_path)
    draft_and_publish_pypi(release)
    cwd = upload_github_assets(release)
    finalize(release)

    assert (release.github / WHEEL).read_bytes() == b"pypi", (
        "approved PyPI bytes must reach the release"
    )
    evidence = cwd / "pypi-provenance" / f"{WHEEL}.json"
    assert evidence.exists(), "the verifier record must be kept for the gate"
    assert not (cwd / "github-upload" / f"{WHEEL}.json").exists(), (
        "verifier output must stay outside the directory that is uploaded"
    )


@pytest.mark.parametrize(
    "overrides",
    [
        AttestationOverrides(source_ref="refs/tags/v9.9.9"),
        AttestationOverrides(source_digest="b" * 40),
        AttestationOverrides(
            signer_workflow="attacker/other/.github/workflows/release.yml"
        ),
    ],
    ids=["other-tag", "other-commit", "other-signer"],
)
def test_evidence_for_another_identity_does_not_authorize_the_bytes(
    tmp_path: pathlib.Path, overrides: AttestationOverrides
) -> None:
    """Only this tag, commit, and signer workflow may approve the upload."""
    release = fake_release(tmp_path)
    (release.pypi / WHEEL).write_bytes(b"pypi with foreign provenance")
    release.add_attestation(release.pypi / WHEEL, overrides)
    cwd, env = ready_to_verify(release)

    assert_gate_refuses(release, cwd, env)


def test_a_subject_name_mismatch_is_rejected(tmp_path: pathlib.Path) -> None:
    """A record must name the exact file, not merely carry its digest."""
    release = fake_release(tmp_path)
    (release.pypi / WHEEL).write_bytes(b"pypi with a mismatched subject")
    release.add_attestation(
        release.pypi / WHEEL, AttestationOverrides(subject_name="other.whl")
    )
    cwd, env = ready_to_verify(release)

    completed = assert_gate_refuses(release, cwd, env)

    assert "has no approved build provenance" in completed.stderr, (
        "the gate must report the missing provenance"
    )


def test_every_unattested_file_is_named_in_one_run(tmp_path: pathlib.Path) -> None:
    """The gate reports every file it could not verify, not just the first."""
    release = fake_release(tmp_path)
    (release.pypi / WHEEL).write_bytes(b"unattested wheel")
    (release.pypi / SDIST).write_bytes(b"unattested sdist")
    cwd, env = ready_to_verify(release)

    completed = assert_gate_refuses(release, cwd, env)

    assert WHEEL in completed.stderr, "the wheel must be named"
    assert SDIST in completed.stderr, "the sdist must be named too"


def test_an_old_github_cli_fails_before_any_verification(
    tmp_path: pathlib.Path,
) -> None:
    """An unpatched CLI cannot be trusted to enforce the identity flags."""
    release = seeded(tmp_path)
    cwd, env = ready_to_verify(release)
    before = len(release.calls("gh"))

    completed = run_bash(
        step_script("github-assets", "Verify provenance of PyPI bytes"),
        cwd,
        {**env, "FAKE_GH_VERSION": "2.101.9"},
    )

    assert completed.returncode != 0, "an old CLI must fail the gate"
    assert "GitHub CLI 2.102.0 or newer is required; found 2.101.9." in (
        completed.stderr
    ), "the gate must name the minimum and the found release"
    assert not any(
        call[:2] == ["attestation", "verify"] for call in release.calls("gh")[before:]
    ), "no attestation may be checked with an unpatched CLI"


def test_the_verifier_is_called_with_the_full_identity_policy(
    tmp_path: pathlib.Path, snapshot: SnapshotAssertion
) -> None:
    """Every identity flag the policy depends on must reach the verifier."""
    release = seeded(tmp_path)
    draft_and_publish_pypi(release)
    upload_github_assets(release)
    verification = next(
        call
        for call in release.calls("gh")
        if call[:2] == ["attestation", "verify"]
        and call[2].startswith("github-upload/")
    )

    # The public SLSA predicate URL is asserted directly rather than captured
    # in the snapshot, so the snapshot holds no URL that a leak scanner must
    # redact.
    normalized = [
        "<predicate-type>" if value == PREDICATE_TYPE else value
        for value in verification
    ]
    assert PREDICATE_TYPE in verification, "the verifier must request SLSA v1"
    assert normalized == snapshot, (
        "the verifier must receive exactly the release policy's identity"
    )


def test_no_github_upload_survives_a_refused_gate(tmp_path: pathlib.Path) -> None:
    """A refused gate leaves the GitHub Release without the new bytes."""
    release = fake_release(tmp_path)
    (release.pypi / WHEEL).write_bytes(b"unattested")
    cwd, env = ready_to_verify(release)

    assert_gate_refuses(release, cwd, env)

    assert WHEEL not in holdings(release.github), "nothing reaches the release"
