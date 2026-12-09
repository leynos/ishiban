"""Behaviour of the release workflow's version check, collection, and PyPI steps.

The steps run their checked-in scripts in a scratch directory, with ``curl``
replaced by a stand-in serving scripted index responses, so the contract is
what the release actually executes: the tag must equal the declared version,
exactly one wheel and one sdist travel together, the index lookup retries
transient failures and counts them, and files already on PyPI are skipped by
name, with nothing left meaning no upload at all.
"""

import json
import sys
import typing as typ

import pytest

from tests.release_fake_release import (
    FakeRelease,
    fake_release,
)
from tests.release_workflow_support import (
    link_scripts,
    outputs,
    run_bash,
    run_version_check,
    step_script,
)

if typ.TYPE_CHECKING:
    import pathlib
    import subprocess

_COLLECT_STEP = ("attest", "Collect release artefacts")
_INDEX_STEP = ("publish-pypi", "Fetch the PyPI index")
_SKIP_STEP = ("publish-pypi", "Skip artefacts already on PyPI")
_ARTEFACTS = ("ishiban-1-py3-none-any.whl", "ishiban-1.tar.gz")
_WHEEL, _SDIST = _ARTEFACTS

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="The release workflow's steps run under Bash on Linux.",
)


def _touch(directory: pathlib.Path, *names: str) -> None:
    """Create artefact files named ``names`` under ``directory``."""
    directory.mkdir(parents=True, exist_ok=True)
    for name in names:
        (directory / name).write_bytes(name.encode())


@pytest.mark.parametrize(
    ("version", "expected_prerelease"),
    [
        ("0.2.0-beta1", "true"),
        ("0.2.0b1", "true"),
        ("1.0.0-rc.2", "true"),
        ("1.0.0a3", "true"),
        ("1.0.0.post1.dev2", "true"),
        ("1.2.3", "false"),
        ("1.2.3.post1", "false"),
        ("10.20.30", "false"),
    ],
)
def test_a_matching_tag_passes_and_reports_its_prerelease_status(
    tmp_path: pathlib.Path, version: str, expected_prerelease: str
) -> None:
    """The tag-derived version must equal the declared one, in either spelling."""
    completed, written = run_version_check(tmp_path, version, version)

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert written == {"prerelease": expected_prerelease}, (
        f"{version} must be reported as prerelease={expected_prerelease}"
    )


def test_a_local_version_label_is_rejected(tmp_path: pathlib.Path) -> None:
    """PyPI does not accept a local version label on a published release."""
    completed, written = run_version_check(tmp_path, "1.2.3+rc1", "1.2.3+rc1")

    assert completed.returncode != 0, "a local version must fail the release"
    assert "::error file=pyproject.toml,title=Local version::" in completed.stdout, (
        "the failure must identify the unsupported local label"
    )
    assert not written, "a failed check must not report a prerelease status"


@pytest.mark.parametrize(
    ("declared", "tag_version"),
    [("1.2.2", "1.2.3"), ("0.2.0-beta1", "0.2.0b1"), ("0.2.0-beta1", "0.2.0")],
    ids=["older-manifest", "respelled-prerelease", "dropped-prerelease"],
)
def test_a_mismatched_tag_fails_before_anything_is_published(
    tmp_path: pathlib.Path, declared: str, tag_version: str
) -> None:
    """A tag naming another version stops the release with an annotation."""
    completed, written = run_version_check(tmp_path, declared, tag_version)

    assert completed.returncode != 0, "a mismatched tag must fail the release"
    assert "::error file=pyproject.toml,title=Tag/pyproject.toml mismatch::" in (
        completed.stdout
    ), "A mismatched tag fails before anything is published"
    assert not written, "a failed check must not report a prerelease status"


def test_collection_gathers_the_sdist_with_the_wheel(tmp_path: pathlib.Path) -> None:
    """The one wheel and one sdist are staged together for attestation."""
    _touch(tmp_path / "dist" / "distributions", *_ARTEFACTS)

    completed = run_bash(step_script(*_COLLECT_STEP), tmp_path)

    assert completed.returncode == 0, completed.stderr
    collected = sorted(path.name for path in (tmp_path / "dist" / "publish").iterdir())
    assert collected == list(_ARTEFACTS), "the wheel and sdist must be staged"


@pytest.mark.parametrize(
    "names",
    [
        (_WHEEL,),
        (_SDIST,),
        (_SDIST, _WHEEL, "ishiban-2-py3-none-any.whl"),
        (_WHEEL, _SDIST, "ishiban-2.tar.gz"),
    ],
    ids=["no-sdist", "no-wheel", "two-wheels", "two-sdists"],
)
def test_collection_fails_without_exactly_one_of_each(
    tmp_path: pathlib.Path, names: tuple[str, ...]
) -> None:
    """A release that lost a distribution, or gained a second, fails first."""
    _touch(tmp_path / "dist" / "distributions", *names)

    completed = run_bash(step_script(*_COLLECT_STEP), tmp_path)

    assert completed.returncode != 0, "collection needs exactly one of each"
    assert "Expected exactly one wheel and one source distribution." in (
        completed.stderr
    ), "Collection fails without exactly one of each"


def _fetch_and_skip(
    tmp_path: pathlib.Path,
    statuses: str,
    published: tuple[str, ...] = (),
    *,
    required: bool = False,
) -> tuple[FakeRelease, subprocess.CompletedProcess[str], dict[str, str]]:
    """Run the index fetch, then the skip step if the fetch succeeded.

    Returns
    -------
    tuple[FakeRelease, subprocess.CompletedProcess[str], dict[str, str]]
        The requested values.
    """
    fake = fake_release(tmp_path)
    link_scripts(tmp_path)
    _touch(tmp_path / "dist" / "publish", *_ARTEFACTS)
    _touch(fake.pypi, *published)
    (tmp_path / "github-state" / "files").mkdir(parents=True)
    (tmp_path / "github-state" / "assets.json").write_text('{"assets": []}', "utf-8")
    overrides = {"REQUIRE_INDEXED": "true"} if required else {}
    env = fake.env(FAKE_CURL_STATUSES=statuses, **overrides)
    completed = run_bash(step_script(*_INDEX_STEP), tmp_path, env)
    if completed.returncode == 0:
        completed = run_bash(step_script(*_SKIP_STEP), tmp_path, env)
    return fake, completed, outputs(tmp_path / "github-output")


def _remaining(tmp_path: pathlib.Path) -> list[str]:
    """Return the artefact names left for the PyPI upload.

    Returns
    -------
    list[str]
        The requested values.
    """
    return sorted(path.name for path in (tmp_path / "dist" / "publish").iterdir())


@pytest.mark.parametrize(
    ("published", "remaining", "has_remaining"),
    [
        ((_SDIST,), [_WHEEL], "true"),
        (_ARTEFACTS, [], "false"),
    ],
    ids=["uploads-remaining", "nothing-left"],
)
def test_artefacts_already_on_pypi_are_skipped_by_name(
    tmp_path: pathlib.Path,
    published: tuple[str, ...],
    remaining: list[str],
    has_remaining: str,
) -> None:
    """Only unpublished names remain, and the step says whether any do."""
    _, completed, written = _fetch_and_skip(tmp_path, "200", published)

    assert completed.returncode == 0, completed.stderr
    assert _remaining(tmp_path) == remaining, "published names must be dropped"
    assert "::notice::Skipping ishiban-1.tar.gz: already on PyPI" in completed.stdout, (
        "Artefacts already on pypi are skipped by name"
    )
    assert written == {"attempts": "1", "status": "200", "remaining": has_remaining}, (
        "Artefacts already on pypi are skipped by name"
    )


def test_a_project_absent_from_pypi_reads_as_an_empty_index(
    tmp_path: pathlib.Path,
) -> None:
    """A 404 is a first release: nothing is skipped and every file uploads."""
    _, completed, written = _fetch_and_skip(tmp_path, "404")

    assert completed.returncode == 0, completed.stderr
    index = json.loads((tmp_path / "pypi-index.json").read_text(encoding="utf-8"))
    assert index == {"files": []}, "A project absent from pypi reads as an empty index"
    assert _remaining(tmp_path) == list(_ARTEFACTS), (
        "A project absent from pypi reads as an empty index"
    )
    assert written == {"attempts": "1", "status": "404", "remaining": "true"}, (
        "A project absent from pypi reads as an empty index"
    )


def test_a_required_index_retries_and_fails_when_pypi_is_absent(
    tmp_path: pathlib.Path,
) -> None:
    """After publication, a 404 must never become an empty index."""
    fake, completed, written = _fetch_and_skip(tmp_path, "404", required=True)

    assert completed.returncode != 0, "a required index must not accept a 404"
    assert "PyPI index is still absent after publication." in completed.stderr, (
        "the failure must name the absent post-publication index"
    )
    assert written == {"attempts": "6", "status": "404"}, (
        "the failed lookup must still record its final response for telemetry"
    )
    assert (
        json.loads((tmp_path / "pypi-index.json").read_text(encoding="utf-8")) == {}
    ), "the required lookup must not forge an empty index"
    assert len(fake.calls("curl")) == 6, "a 404 is retried within the bounded attempts"


def test_stage_pypi_requires_the_provenance_directory(tmp_path: pathlib.Path) -> None:
    """The CLI cannot stage carried assets without verifier output input."""
    link_scripts(tmp_path)
    _touch(tmp_path / "dist" / "publish", *_ARTEFACTS)
    (tmp_path / "assets.json").write_text('{"assets": []}', encoding="utf-8")
    (tmp_path / "pypi-index.json").write_text('{"files": []}', encoding="utf-8")
    completed = run_bash(
        "python3 -m scripts.release_assets_cli stage-pypi "
        "--publish dist/publish --assets assets.json --index pypi-index.json "
        "--github-files github-files",
        tmp_path,
    )

    assert completed.returncode == 1, "stage-pypi must reject a missing provenance path"
    assert "::error title=release-assets::--provenance is required for stage-pypi" in (
        completed.stderr
    ), "the CLI must explain that stage-pypi requires provenance records"


@pytest.mark.parametrize(
    "command",
    [
        "stage-pypi",
        "stage-github",
        "check-fetched",
        "check-provenance",
        "require-indexed",
    ],
)
def test_the_index_dependent_commands_require_the_index(
    tmp_path: pathlib.Path, command: str
) -> None:
    """Without the index each command would consider no PyPI file at all."""
    link_scripts(tmp_path)
    _touch(tmp_path / "dist" / "publish", *_ARTEFACTS)
    (tmp_path / "assets.json").write_text('{"assets": []}', encoding="utf-8")
    completed = run_bash(
        f"python3 -m scripts.release_assets_cli {command} "
        "--publish dist/publish --assets assets.json --output github-upload "
        "--bundles dist/attestations --provenance pypi-provenance",
        tmp_path,
    )

    assert completed.returncode == 1, f"{command} must reject a missing index"
    assert f"--index is required for {command}" in completed.stderr, (
        "the CLI must explain that the command needs the PyPI index"
    )


def _github_assets_index(
    tmp_path: pathlib.Path, published: tuple[str, ...]
) -> tuple[FakeRelease, dict[str, str]]:
    """Set up the github-assets index fetch with the given PyPI holdings.

    Returns
    -------
    tuple[FakeRelease, dict[str, str]]
        The fake destinations and the fetch environment.
    """
    fake = fake_release(tmp_path)
    link_scripts(tmp_path)
    _touch(tmp_path / "dist" / "publish", *_ARTEFACTS)
    _touch(fake.pypi, *published)
    return fake, fake.env(FAKE_CURL_STATUSES="200", REQUIRE_INDEXED="true")


def test_an_indexed_release_passes_the_freshness_gate(
    tmp_path: pathlib.Path,
) -> None:
    """A 200 index that lists every local artefact needs one fetch."""
    fake, env = _github_assets_index(tmp_path, _ARTEFACTS)

    completed = run_bash(
        step_script("github-assets", "Fetch the PyPI index"), tmp_path, env
    )

    assert completed.returncode == 0, completed.stderr
    assert len(fake.calls("curl")) == 1, "an indexed release needs one fetch"
    assert outputs(tmp_path / "github-output")["attempts"] == "1", (
        "the successful first attempt must be recorded"
    )


def test_a_stale_index_that_omits_a_local_artefact_fails_bounded(
    tmp_path: pathlib.Path,
) -> None:
    """A 200 index missing a published name is retried and then refused."""
    fake, env = _github_assets_index(tmp_path, (_SDIST,))

    completed = run_bash(
        step_script("github-assets", "Fetch the PyPI index"), tmp_path, env
    )

    assert completed.returncode != 0, "a stale index must fail the phase"
    assert "PyPI index does not list every release artefact." in completed.stderr, (
        "the failure must name the stale index"
    )
    written = outputs(tmp_path / "github-output")
    assert written == {"attempts": "6", "status": "200"}, (
        "the stale lookup must still record its final response for telemetry"
    )
    assert len(fake.calls("curl")) == 6, "the freshness check must stay bounded"


def test_a_transient_failure_is_retried_and_counted(tmp_path: pathlib.Path) -> None:
    """A 503 then a 429 then a 200 succeeds on the third attempt."""
    fake, completed, written = _fetch_and_skip(tmp_path, "503,429,200")

    assert completed.returncode == 0, completed.stderr
    assert written["attempts"] == "3", "telemetry must see every attempt"
    assert written["status"] == "200", "A transient failure is retried and counted"
    assert len(fake.calls("curl")) == 3, "A transient failure is retried and counted"


@pytest.mark.parametrize(
    ("statuses", "attempts"),
    [("500", "6"), ("000", "6"), ("403", "1")],
    ids=["server-error", "network-error", "client-error"],
)
def test_a_failed_index_lookup_stops_the_upload(
    tmp_path: pathlib.Path, statuses: str, attempts: str
) -> None:
    """A persistent 5xx or network error, or any other 4xx, fails the job."""
    fake, completed, written = _fetch_and_skip(tmp_path, statuses)

    assert completed.returncode != 0, f"HTTP {statuses} must fail the lookup"
    assert f"PyPI simple index returned HTTP {statuses}." in completed.stderr, (
        "A failed index lookup stops the upload"
    )
    assert written == {"attempts": attempts, "status": statuses}, (
        "A failed index lookup stops the upload"
    )
    assert len(fake.calls("curl")) == int(attempts), "the loop must stay bounded"
    assert _remaining(tmp_path) == list(_ARTEFACTS), "nothing may be skipped"
