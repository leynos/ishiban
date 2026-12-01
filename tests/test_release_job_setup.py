"""Toolchain and incomplete-asset setup for the release workflow jobs.

Every job that runs the standard-library release scripts must select the
pinned Python 3.14, because the scripts use 3.14 syntax. Interrupted GitHub
uploads can also leave an open or zero-byte asset occupying an expected
filename; each reconciliation job removes only those incomplete expected
assets before it snapshots or lists the release.
"""

import typing as typ

from tests.release_fake_release import fake_release

if typ.TYPE_CHECKING:
    import pathlib

from tests.release_workflow_support import (
    WORKFLOW,
    job,
    link_scripts,
    run_bash,
    step_script,
    telemetry_inputs,
    uses,
)

_SCRIPT_JOBS = (
    "version",
    "attest",
    "draft-release",
    "publish-pypi",
    "github-assets",
    "finalize",
)
_CLEANUP_JOBS = ("draft-release", "github-assets")
_ASSET = "ishiban-1.2.3.tar.gz"
_CLEANUP_NEXT_STEP = {
    "draft-release": "Snapshot the release assets",
    "github-assets": "List the release assets",
}


def _step_names(job_name: str) -> list[object]:
    """Return one job's step names in order.

    Returns
    -------
    list[object]
        The declared ``name`` of each step.
    """
    return [
        item.get("name")
        for item in typ.cast(
            "list[dict[str, object]]", job(WORKFLOW, job_name)["steps"]
        )
    ]


def test_every_script_job_sets_up_the_pinned_python() -> None:
    """No release script may run under a runner's default interpreter."""
    for name in _SCRIPT_JOBS:
        setup = uses(name, "actions/setup-python")
        assert setup["with"] == {"python-version": "3.14"}, (
            f"{name} must run the release scripts under Python 3.14"
        )


def test_incomplete_github_assets_are_removed_before_reconciliation() -> None:
    """Only incomplete expected assets are deleted, by asset ID."""
    for name in _CLEANUP_JOBS:
        script = step_script(name, "Remove incomplete release assets")
        for fragment in (
            "drop-incomplete",
            "incomplete-assets.tsv",
            (
                'gh api --method DELETE "repos/${GITHUB_REPOSITORY}/'
                'releases/assets/${asset_id}"'
            ),
            "Removed incomplete asset",
        ):
            assert fragment in script, f"{name} must include {fragment!r}"
        names = _step_names(name)
        assert names.index("Remove incomplete release assets") < names.index(
            _CLEANUP_NEXT_STEP[name]
        ), f"{name} must clean up before reading the release inventory"


def test_the_publisher_does_not_require_its_new_names_in_the_index() -> None:
    """A first release legitimately uploads names the index does not list yet."""
    publisher = job(WORKFLOW, "publish-pypi")
    environment = typ.cast("dict[str, object]", publisher.get("env", {}))
    assert "REQUIRE_INDEXED" not in environment, (
        "publish-pypi must accept an index that lacks this run's new names"
    )
    for name in ("github-assets", "finalize"):
        declared = typ.cast("dict[str, object]", job(WORKFLOW, name)["env"])
        assert declared["REQUIRE_INDEXED"] == "true", (
            f"{name} must require every local artefact in the index"
        )


def test_the_carried_asset_verifier_binds_the_tagged_commit() -> None:
    """Carried GitHub bytes must be attested for this tag and this commit."""
    verifier = step_script("draft-release", "Verify carried asset provenance")
    required = [
        '--source-ref "${GITHUB_REF}"',
        '--source-digest "${GITHUB_SHA}"',
        "required_version=2.102.0",
    ]
    missing = [fragment for fragment in required if fragment not in verifier]
    assert not missing, f"the carried-asset gate must include: {missing}"


def test_the_cleanup_step_is_recorded_in_telemetry() -> None:
    """The cleanup outcome reaches the phase record rather than being silent."""
    for name in _CLEANUP_JOBS:
        recorded = typ.cast("str", telemetry_inputs(name)["steps"])
        assert "github_api=${{ steps.incomplete.outcome }}" in recorded, (
            f"{name} telemetry must record the cleanup outcome"
        )


def test_incomplete_release_assets_are_removed_before_snapshot(
    tmp_path: pathlib.Path,
) -> None:
    """An open or zero-byte asset occupying an expected name is removed by ID."""
    fake = fake_release(tmp_path)
    link_scripts(tmp_path)
    publish = tmp_path / "dist" / "publish"
    publish.mkdir(parents=True)
    (publish / _ASSET).write_bytes(b"rebuilt")
    (fake.github / _ASSET).write_bytes(b"")
    environment = fake.env(FAKE_GITHUB_INCOMPLETE=_ASSET)

    completed = run_bash(
        step_script("draft-release", "Remove incomplete release assets"),
        tmp_path,
        environment,
    )

    assert completed.returncode == 0, completed.stderr
    assert "Removed incomplete asset" in completed.stdout, (
        "the cleanup must report the removed asset"
    )
    assert not (fake.github / _ASSET).exists(), (
        "the incomplete expected asset must be deleted"
    )
    deleted = [
        "api",
        "--method",
        "DELETE",
        "repos/leynos/ishiban/releases/assets/1",
    ]
    assert deleted in fake.calls("gh"), "the cleanup must delete by asset ID"
