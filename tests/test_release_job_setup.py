"""Toolchain and incomplete-asset setup for the release workflow jobs.

Every job that runs the standard-library release scripts must select the
pinned Python 3.14, because the scripts use 3.14 syntax. Interrupted GitHub
uploads can also leave an open or zero-byte asset occupying an expected
filename; each reconciliation job removes only those incomplete expected
assets before it snapshots or lists the release.
"""

import dataclasses as dc
import json
import sys
import typing as typ

import pytest

from scripts.release_assets import ReleaseAssetError, incomplete_assets
from tests.release_asset_provenance import sha256_hex
from tests.release_fake_release import FakeRelease, fake_release

if typ.TYPE_CHECKING:
    import pathlib
    import subprocess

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
_WHEEL = "ishiban-1.2.3-py3-none-any.whl"
_BUNDLE = "ishiban-v1.2.3-run7-1.sigstore.json"


@dc.dataclass(frozen=True, slots=True)
class _CleanupFiles:
    """The files a cleanup scenario stages before running the step."""

    publish: tuple[str, ...] = ()
    github: dict[str, bytes] = dc.field(default_factory=dict)
    bundles: dict[str, bytes] = dc.field(default_factory=dict)


_CLEANUP_NEXT_STEP = {
    "draft-release": "Snapshot the release assets",
    "github-assets": "List the release assets",
}

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="The release workflow's steps run under Bash on Linux.",
)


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
            "--bundles dist/attestations",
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
        "gh --version | python3 scripts/release_gh_version.py",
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


def _cleanup_workspace(
    path: pathlib.Path,
    files: _CleanupFiles,
    environment: dict[str, str] | None = None,
) -> tuple[FakeRelease, subprocess.CompletedProcess[str]]:
    """Stage assets and run the cleanup step.

    Returns
    -------
    tuple[FakeRelease, subprocess.CompletedProcess[str]]
        The fake destinations and the completed cleanup step.
    """
    fake = fake_release(path)
    link_scripts(path)
    directory = path / "dist" / "publish"
    directory.mkdir(parents=True)
    for name in files.publish:
        (directory / name).write_bytes(b"rebuilt")
    for name, content in files.github.items():
        (fake.github / name).write_bytes(content)
    if files.bundles:
        bundle_directory = path / "dist" / "attestations"
        bundle_directory.mkdir(parents=True)
        for name, content in files.bundles.items():
            (bundle_directory / name).write_bytes(content)
    completed = run_bash(
        step_script("draft-release", "Remove incomplete release assets"),
        path,
        fake.env(**(environment or {})),
    )
    return fake, completed


def test_incomplete_release_assets_are_removed_before_snapshot(
    tmp_path: pathlib.Path,
) -> None:
    """An open or zero-byte asset occupying an expected name is removed by ID."""
    fake, completed = _cleanup_workspace(
        tmp_path,
        _CleanupFiles(publish=(_ASSET,), github={_ASSET: b""}),
        {"FAKE_GITHUB_INCOMPLETE": _ASSET},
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


def _asset_listing(path: pathlib.Path, **overrides: object) -> pathlib.Path:
    """Write one gh-shaped asset listing for an incomplete expected asset.

    Returns
    -------
    pathlib.Path
        The written listing.
    """
    record: dict[str, object] = {
        "id": "RA_kwDOExample",
        "apiUrl": "https://api.github.com/repos/leynos/ishiban/releases/assets/41",
        "name": _ASSET,
        "size": 0,
        "state": "open",
    }
    record.update(overrides)
    listing = path / "assets.json"
    listing.write_text(json.dumps({"assets": [record]}), encoding="utf-8")
    return listing


def _incomplete_listing(
    path: pathlib.Path, **overrides: object
) -> tuple[pathlib.Path, pathlib.Path]:
    """Create the publish file and its gh-shaped asset listing.

    Returns
    -------
    tuple[pathlib.Path, pathlib.Path]
        The publish directory and the written listing.
    """
    publish = path / "publish"
    publish.mkdir()
    (publish / _ASSET).write_bytes(b"rebuilt")
    return publish, _asset_listing(path, **overrides)


def test_incomplete_assets_take_the_rest_id_from_the_api_url(
    tmp_path: pathlib.Path,
) -> None:
    """The GraphQL node ID must never reach the REST deletion endpoint."""
    publish, listing = _incomplete_listing(tmp_path)

    assert incomplete_assets(publish, listing) == [(41, _ASSET)], (
        "only the numeric REST ID may reach the deletion endpoint"
    )


def test_incomplete_assets_reject_a_record_without_a_rest_url(
    tmp_path: pathlib.Path,
) -> None:
    """A record that cannot name its REST asset fails rather than guessing."""
    publish, listing = _incomplete_listing(tmp_path, apiUrl=None)

    with pytest.raises(ReleaseAssetError, match="no REST API URL"):
        incomplete_assets(publish, listing)


def _bundle_listing(path: pathlib.Path, content: bytes) -> pathlib.Path:
    """Write a completed bundle record whose digest covers ``content``.

    Returns
    -------
    pathlib.Path
        The written listing.
    """
    return _asset_listing(
        path,
        name=_BUNDLE,
        size=len(content),
        state="uploaded",
        digest=f"sha256:{sha256_hex(content)}",
    )


def test_incomplete_assets_include_only_a_stale_bundle(
    tmp_path: pathlib.Path,
) -> None:
    """A completed bundle stays only when its digest matches the staged one."""
    publish = tmp_path / "publish"
    publish.mkdir()
    (publish / _ASSET).write_bytes(b"rebuilt")
    bundles = tmp_path / "bundles"
    bundles.mkdir()
    (bundles / _BUNDLE).write_bytes(b"bundle")

    stale = _bundle_listing(tmp_path, b"stale")
    assert incomplete_assets(publish, stale, bundles) == [(41, _BUNDLE)], (
        "a differing completed bundle must be replaced"
    )
    current = _bundle_listing(tmp_path, b"bundle")
    assert incomplete_assets(publish, current, bundles) == [], (
        "a matching completed bundle must be kept"
    )


def test_two_incomplete_assets_are_deleted_from_one_listing(
    tmp_path: pathlib.Path,
) -> None:
    """Each deletion keeps the other assets' stable GitHub IDs."""
    fake, completed = _cleanup_workspace(
        tmp_path,
        _CleanupFiles(
            publish=(_ASSET, _WHEEL),
            github={_ASSET: b"", _WHEEL: b""},
        ),
        {"FAKE_GITHUB_INCOMPLETE": f"{_ASSET},{_WHEEL}"},
    )

    assert completed.returncode == 0, completed.stderr
    assert not any((fake.github / name).exists() for name in (_ASSET, _WHEEL)), (
        "both incomplete assets must be removed"
    )
    deleted = [
        call for call in fake.calls("gh") if call[:3] == ["api", "--method", "DELETE"]
    ]
    assert len(deleted) == 2, "one listing must drive both deletions"


def test_a_stale_bundle_is_removed_before_reconciliation(
    tmp_path: pathlib.Path,
) -> None:
    """A completed but differing bundle must not block this run's bundle."""
    fake, completed = _cleanup_workspace(
        tmp_path,
        _CleanupFiles(
            publish=(_ASSET,),
            github={_BUNDLE: b"stale"},
            bundles={_BUNDLE: b"bundle"},
        ),
    )

    assert completed.returncode == 0, completed.stderr
    assert not (fake.github / _BUNDLE).exists(), (
        "the stale bundle must be removed before staging"
    )
    assert "Removed incomplete asset" in completed.stdout, (
        "the cleanup must report the removal"
    )
