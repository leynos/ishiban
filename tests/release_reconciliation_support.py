"""Run the release workflow's reconciliation steps against fake destinations.

The helpers stage one job's workspace with this run's artefacts and bundle,
execute the checked-in ``run`` bodies, and model the one action that cannot
run locally (pypa's upload) as a non-overwriting copy into the fake PyPI.
"""

import shutil
import typing as typ

from tests.release_fake_release import (
    FakeRelease,
    fake_release,
)
from tests.release_workflow_support import (
    link_scripts,
    outputs,
    run_bash,
    step_script,
)

if typ.TYPE_CHECKING:
    import pathlib
    import subprocess

TAG = "v1.2.3"
BUNDLE = "ishiban-v1.2.3-run7-1.sigstore.json"
WHEEL = "ishiban-1.2.3-py3-none-any.whl"
SDIST = "ishiban-1.2.3.tar.gz"
ARTEFACTS = (WHEEL, SDIST)
PROVENANCE_STEP = "Verify provenance of PyPI bytes"
UPLOAD_STEP = "Upload the assets the release lacks"
PREDICATE_TYPE = "https://slsa.dev/provenance/v1"
PRE_PROVENANCE = (
    "Fetch the PyPI index",
    "List the release assets",
    "Stage the assets the release lacks",
    "Check the fetched PyPI bytes",
)


def local(name: str) -> bytes:
    """Return the bytes this run's build produced for ``name``.

    Returns
    -------
    bytes
        The rebuilt artefact bytes.
    """
    return f"rebuilt {name}".encode()


def job_path(fake: FakeRelease, job: str) -> pathlib.Path:
    """Return one job's scratch workspace, away from the fake destinations.

    Returns
    -------
    pathlib.Path
        The job workspace path.
    """
    return fake.root / "jobs" / job


def job_directory(fake: FakeRelease, job: str) -> tuple[pathlib.Path, dict[str, str]]:
    """Stage one job's workspace with this run's artefacts and bundle.

    Returns
    -------
    tuple[pathlib.Path, dict[str, str]]
        The workspace and the fake environment.
    """
    cwd = job_path(fake, job)
    (cwd / "dist" / "publish").mkdir(parents=True, exist_ok=True)
    for name in ARTEFACTS:
        (cwd / "dist" / "publish" / name).write_bytes(local(name))
    (cwd / "dist" / "attestations").mkdir(parents=True, exist_ok=True)
    (cwd / "dist" / "attestations" / BUNDLE).write_bytes(b"bundle")
    link_scripts(cwd)
    return cwd, fake.env(GITHUB_REF_NAME=TAG, GITHUB_OUTPUT=str(cwd / "output"))


def step(job: str, name: str, cwd: pathlib.Path, env: dict[str, str]) -> None:
    """Run one step and require it to succeed.

    Raises
    ------
    AssertionError
        If the step exits non-zero.
    """
    completed = run_bash(step_script(job, name), cwd, env)
    if completed.returncode != 0:
        message = f"{job}/{name}: {completed.stderr}"
        raise AssertionError(message)


def draft_and_publish_pypi(fake: FakeRelease) -> None:
    """Run the snapshot, the PyPI staging, and the modelled PyPI upload.

    Raises
    ------
    AssertionError
        If a step fails or the modelled PyPI upload would overwrite a file.
    """
    draft, env = job_directory(fake, "draft-release")
    step("draft-release", "Remove incomplete release assets", draft, env)
    step("draft-release", "Snapshot the release assets", draft, env)
    step("draft-release", "Verify carried asset provenance", draft, env)
    pypi, env = job_directory(fake, "publish-pypi")
    shutil.copytree(
        job_path(fake, "draft-release") / "github-state",
        pypi / "github-state",
        dirs_exist_ok=True,
    )
    step("publish-pypi", "Fetch the PyPI index", pypi, env)
    step("publish-pypi", "Skip artefacts already on PyPI", pypi, env)
    if outputs(pypi / "output")["remaining"] == "true":
        for staged in (pypi / "dist" / "publish").iterdir():
            if (fake.pypi / staged.name).exists():
                message = "PyPI never overwrites"
                raise AssertionError(message)
            shutil.copyfile(staged, fake.pypi / staged.name)
            # `attest` attested these bytes before the PyPI upload, so the
            # release job can verify the copy PyPI now serves back.
            fake.attest_approved(fake.pypi / staged.name)


def upload_github_assets(fake: FakeRelease) -> pathlib.Path:
    """Run ``github-assets`` through its upload.

    Returns
    -------
    pathlib.Path
        The job workspace.
    """
    cwd, env = job_directory(fake, "github-assets")
    shutil.copytree(
        job_path(fake, "draft-release") / "github-state",
        cwd / "github-state",
        dirs_exist_ok=True,
    )
    for name in PRE_PROVENANCE:
        step("github-assets", name, cwd, env)
    step("github-assets", PROVENANCE_STEP, cwd, env)
    if outputs(cwd / "output")["pending"] == "true":
        step("github-assets", UPLOAD_STEP, cwd, env)
    return cwd


def finalize(fake: FakeRelease, *, publish: bool = True) -> pathlib.Path:
    """Run ``finalize``.

    Returns
    -------
    pathlib.Path
        The job workspace.

    Raises
    ------
    AssertionError
        If a step or the publication edit fails.
    """
    cwd, env = job_directory(fake, "finalize")
    step("finalize", "Fetch the PyPI index", cwd, env)
    step("finalize", "List the release assets", cwd, env)
    step("finalize", "Check both destinations hold the same bytes", cwd, env)
    step("finalize", "Recheck the live release assets", cwd, env)
    step("finalize", "Verify provenance of GitHub-held PyPI assets", cwd, env)
    if publish:
        completed = run_bash(
            step_script("finalize", "Publish the GitHub Release"),
            cwd,
            {**env, "IS_PRERELEASE": "false"},
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr)
    return cwd


def holdings(directory: pathlib.Path) -> dict[str, bytes]:
    """Return each file's bytes in one destination.

    Returns
    -------
    dict[str, bytes]
        The destination's files keyed by name.
    """
    return {path.name: path.read_bytes() for path in directory.iterdir()}


def seeded(root: pathlib.Path) -> FakeRelease:
    """Return destinations holding PyPI's wheel and GitHub's sdist.

    Returns
    -------
    FakeRelease
        The seeded fake destinations.
    """
    release = fake_release(root)
    (release.pypi / WHEEL).write_bytes(b"pypi")
    release.attest_approved(release.pypi / WHEEL)
    (release.github / SDIST).write_bytes(b"github")
    release.attest_approved(release.github / SDIST)
    return release


def ready_to_verify(fake: FakeRelease) -> tuple[pathlib.Path, dict[str, str]]:
    """Run ``github-assets`` up to, but not including, the provenance gate.

    Returns
    -------
    tuple[pathlib.Path, dict[str, str]]
        The job's workspace and the environment its steps run with.
    """
    draft_and_publish_pypi(fake)
    cwd, env = job_directory(fake, "github-assets")
    shutil.copytree(
        job_path(fake, "draft-release") / "github-state",
        cwd / "github-state",
        dirs_exist_ok=True,
    )
    for name in PRE_PROVENANCE:
        step("github-assets", name, cwd, env)
    return cwd, env


def no_github_upload(fake: FakeRelease) -> None:
    """Require that no asset reached the GitHub Release.

    Raises
    ------
    AssertionError
        If any release upload was attempted.
    """
    uploads = [call for call in fake.calls("gh") if call[:2] == ["release", "upload"]]
    if uploads:
        message = "a failed provenance gate must not upload anything"
        raise AssertionError(message)


def assert_gate_refuses(
    fake: FakeRelease, cwd: pathlib.Path, env: dict[str, str], *, named: str = WHEEL
) -> subprocess.CompletedProcess[str]:
    """Run the provenance gate and require it to refuse and upload nothing.

    Returns
    -------
    subprocess.CompletedProcess[str]
        The failed gate process.

    Raises
    ------
    AssertionError
        If the gate succeeds, does not name the file, or uploads anything.
    """
    completed = run_bash(step_script("github-assets", PROVENANCE_STEP), cwd, env)
    if completed.returncode == 0:
        message = "the provenance gate must refuse"
        raise AssertionError(message)
    if named not in completed.stderr:
        message = "the failure must name the file"
        raise AssertionError(message)
    if WHEEL in holdings(fake.github):
        message = "nothing may reach the release"
        raise AssertionError(message)
    no_github_upload(fake)
    return completed
