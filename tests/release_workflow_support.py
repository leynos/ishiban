"""Read and execute workflow step scripts in a scratch directory.

The release tests run the checked-in ``run`` bodies of ``release.yml`` rather
than restating them, so the contract is what a tag push actually executes.
Steps that call ``scripts/`` see the repository's copy through
:func:`link_scripts`, and :func:`fake_release` routes ``gh`` and ``curl`` to
``tests/release_fake_tools.py``, whose directories stand in for the GitHub
Release and PyPI.
"""

import dataclasses as dc
import hashlib
import json
import os
import pathlib
import shutil
import stat
import subprocess  # ruff: ignore[suspicious-subprocess-import] - executes checked-in workflow code.
import sys
import typing as typ

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW = "release.yml"
_FAKE_TOOLS = pathlib.Path(__file__).with_name("release_fake_tools.py")
_DEFAULT_TAG = "v1.2.3"
_DEFAULT_REPOSITORY = "leynos/ishiban"
_DEFAULT_SIGNER_WORKFLOW = f"{_DEFAULT_REPOSITORY}/.github/workflows/release.yml"
#: The commit the fake tag names. ``finalize`` pins this value with
#: ``--source-digest``, so only bytes attested for this commit qualify.
_DEFAULT_SHA = "a" * 40
_DEFAULT_PREDICATE = "https://slsa.dev/provenance/v1"


def _require(*, condition: bool, message: str) -> None:
    """Raise a contract failure when ``condition`` does not hold.

    Raises
    ------
    AssertionError
        When the operation cannot proceed.
    """
    if not condition:
        raise AssertionError(message)


def _workflow(workflow_name: str = WORKFLOW) -> dict[str, object]:
    """Parse one workflow file into a mapping.

    Returns
    -------
    dict[str, object]
        The mapped values.
    """
    text = (ROOT / ".github" / "workflows" / workflow_name).read_text(encoding="utf-8")
    document = yaml.safe_load(text)
    _require(
        condition=isinstance(document, dict),
        message=f"{workflow_name} must parse as a mapping",
    )
    return typ.cast("dict[str, object]", document)


def jobs(workflow_name: str = WORKFLOW) -> dict[str, dict[str, object]]:
    """Return one workflow's jobs mapping.

    Returns
    -------
    dict[str, dict[str, object]]
        The mapped values.
    """
    document = _workflow(workflow_name).get("jobs")
    _require(
        condition=isinstance(document, dict),
        message=f"{workflow_name} must declare jobs",
    )
    return typ.cast("dict[str, dict[str, object]]", document)


def job(workflow_name: str, job_name: str) -> dict[str, object]:
    """Return one named job from a workflow.

    Returns
    -------
    dict[str, object]
        The mapped values.
    """
    declared = jobs(workflow_name).get(job_name)
    _require(condition=declared is not None, message=f"{job_name} must exist")
    return typ.cast("dict[str, object]", declared)


def steps(workflow_name: str, job_name: str) -> list[dict[str, object]]:
    """Return the validated steps for one workflow job.

    Returns
    -------
    list[dict[str, object]]
        The requested values.
    """
    declared = job(workflow_name, job_name).get("steps")
    _require(
        condition=isinstance(declared, list),
        message=f"{workflow_name}:{job_name} must declare steps",
    )
    return typ.cast("list[dict[str, object]]", declared)


def step(job_name: str, name: str, *, workflow: str = WORKFLOW) -> dict[str, object]:
    """Return the step called ``name`` in one job of ``workflow``.

    Returns
    -------
    dict[str, object]
        The mapped values.
    """
    found = next(
        (item for item in steps(workflow, job_name) if item.get("name") == name),
        None,
    )
    _require(
        condition=found is not None,
        message=f"{workflow} job {job_name!r} must have step {name!r}",
    )
    return typ.cast("dict[str, object]", found)


def step_script(job_name: str, name: str, *, workflow: str = WORKFLOW) -> str:
    """Return the ``run`` script of one step in one job of ``workflow``.

    Returns
    -------
    str
        The resolved string.
    """
    script = step(job_name, name, workflow=workflow).get("run")
    _require(
        condition=isinstance(script, str), message=f"step {name!r} must run a script"
    )
    return typ.cast("str", script)


def run_bash(
    script: str, cwd: pathlib.Path, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run ``script`` under Bash in ``cwd`` with ``env`` layered over ours.

    ``BASH_ENV`` is dropped rather than forwarded. Bash sources the file it
    names for every non-interactive shell, so a developer's copy would run host
    setup ahead of the checked-in step and silently change what the step does.
    GitHub Actions does not set it, so neither does this helper. A caller that
    passes ``BASH_ENV`` in ``env`` still gets it: explicit intent is respected,
    ambient leakage is not.

    Returns
    -------
    subprocess.CompletedProcess[str]
        The completed process, with standard output and error captured as text.
    """
    bash = shutil.which("bash", path=os.defpath)
    _require(condition=bash is not None, message="the release tests require Bash")
    environment: dict[str, str] = dict(os.environ)
    environment.pop("BASH_ENV", None)
    environment.update(env or {})
    return subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - checked-in workflow code.
        [typ.cast("str", bash), "-c", script],
        capture_output=True,
        check=False,
        cwd=cwd,
        env=environment,
        text=True,
    )


def install_tool(tools: pathlib.Path, name: str, body: str) -> None:
    """Write an executable ``/bin/sh`` stand-in called ``name`` into ``tools``."""
    tools.mkdir(exist_ok=True)
    fake = tools / name
    fake.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)


def outputs(path: pathlib.Path) -> dict[str, str]:
    """Parse the ``name=value`` lines a step appended to ``GITHUB_OUTPUT``.

    Returns
    -------
    dict[str, str]
        The mapped values.
    """
    if not path.exists():
        return {}
    lines = path.read_text(encoding="utf-8").splitlines()
    return dict(line.split("=", 1) for line in lines if "=" in line)


def link_scripts(cwd: pathlib.Path) -> None:
    """Make the repository's ``scripts`` visible to steps run in ``cwd``."""
    target = cwd / "scripts"
    if not target.exists():
        target.symlink_to(ROOT / "scripts", target_is_directory=True)


@dc.dataclass(frozen=True, slots=True)
class AttestationOverrides:
    """Optional identity fields that a fake build attestation can override."""

    subject_name: str | None = None
    sha256: str | None = None
    repository: str = _DEFAULT_REPOSITORY
    signer_workflow: str = _DEFAULT_SIGNER_WORKFLOW
    source_ref: str = f"refs/tags/{_DEFAULT_TAG}"
    source_digest: str = _DEFAULT_SHA
    predicate_type: str = _DEFAULT_PREDICATE
    self_hosted: bool = False


@dc.dataclass(frozen=True, slots=True)
class FakeRelease:
    """Fake release state, with metadata overrides separate from asset bytes.

    ``reported_digests`` changes release metadata, not files or attestations.
    """

    root: pathlib.Path
    reported_digests: dict[str, str] = dc.field(default_factory=dict)

    @property
    def github(self) -> pathlib.Path:
        """The directory holding one file per release asset.

        Returns
        -------
        pathlib.Path
            The filesystem path.
        """
        return self.root / "github-assets"

    @property
    def pypi(self) -> pathlib.Path:
        """The directory holding one file per PyPI file.

        Returns
        -------
        pathlib.Path
            The filesystem path.
        """
        return self.root / "pypi-files"

    @property
    def attestations(self) -> pathlib.Path:
        """The JSON file holding the fake repository's build attestations.

        Returns
        -------
        pathlib.Path
            The filesystem path.
        """
        return self.root / "attestations.json"

    def add_attestation(
        self,
        asset: pathlib.Path,
        overrides: AttestationOverrides | None = None,
    ) -> None:
        """Record a fake attestation, defaulting to the approved release identity."""
        overrides = overrides or AttestationOverrides()
        records = json.loads(self.attestations.read_text(encoding="utf-8"))
        records.append({
            "subject_name": overrides.subject_name
            if overrides.subject_name is not None
            else asset.name,
            "sha256": overrides.sha256
            if overrides.sha256 is not None
            else hashlib.sha256(asset.read_bytes()).hexdigest(),
            "repository": overrides.repository,
            "signer_workflow": overrides.signer_workflow,
            "source_ref": overrides.source_ref,
            "source_digest": overrides.source_digest,
            "predicate_type": overrides.predicate_type,
            "self_hosted": overrides.self_hosted,
        })
        self.attestations.write_text(json.dumps(records), encoding="utf-8")

    def attest_approved(self, asset: pathlib.Path) -> None:
        """Record the approved build attestation for ``asset``'s current bytes.

        This is the evidence an earlier run of the same tag stored: the
        repository, ``release.yml``, the tag ref, the triggering commit, and
        the SLSA v1 predicate.
        """
        self.add_attestation(asset, AttestationOverrides())

    def attest_pypi_holdings(self) -> None:
        """Approve every file PyPI holds as this tag's attested build."""
        for path in sorted(self.pypi.iterdir()):
            self.attest_approved(path)

    def env(self, **extra: str) -> dict[str, str]:
        """Return the environment that routes ``gh`` and ``curl`` to the fakes.

        Returns
        -------
        dict[str, str]
            The mapped values.
        """
        python_path = os.pathsep.join(
            filter(None, (str(ROOT), os.environ.get("PYTHONPATH", "")))
        )
        return {
            "PATH": os.pathsep.join((str(self.root / "tools"), os.defpath)),
            "PYTHONPATH": python_path,
            "FAKE_GITHUB_ASSETS": str(self.github),
            "FAKE_GITHUB_DIGEST_OVERRIDES": json.dumps(self.reported_digests),
            "FAKE_PYPI_FILES": str(self.pypi),
            "FAKE_ATTESTATIONS": str(self.attestations),
            "FAKE_ATTEST_FAIL": "",
            "FAKE_ATTEST_FAIL_COUNT": "0",
            "FAKE_GH_VERSION": "2.102.0",
            "FAKE_CALLS": str(self.root / "calls.jsonl"),
            "GITHUB_OUTPUT": str(self.root / "github-output"),
            "GITHUB_REF": f"refs/tags/{_DEFAULT_TAG}",
            "GITHUB_REF_NAME": _DEFAULT_TAG,
            "GITHUB_SHA": _DEFAULT_SHA,
            "GITHUB_REPOSITORY": _DEFAULT_REPOSITORY,
            "GH_REPO": _DEFAULT_REPOSITORY,
            **extra,
        }

    def calls(self, tool: str) -> list[list[str]]:
        """Return the argument vectors ``tool`` was called with, in order.

        Returns
        -------
        list[list[str]]
            The requested values.
        """
        log = self.root / "calls.jsonl"
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return [call[1:] for call in map(json.loads, lines) if call[0] == tool]


def fake_release(root: pathlib.Path) -> FakeRelease:
    """Install ``gh``, ``curl``, ``python3``, and a no-op ``sleep`` under ``root``.

    Returns
    -------
    FakeRelease
        The value produced by this helper.
    """
    tools = root / "tools"
    for tool in ("gh", "curl"):
        install_tool(
            tools, tool, f'exec "{sys.executable}" "{_FAKE_TOOLS}" {tool} "$@"'
        )
    install_tool(tools, "python3", f'exec "{sys.executable}" "$@"')
    install_tool(tools, "sleep", ":")
    fake = FakeRelease(root)
    fake.github.mkdir(parents=True, exist_ok=True)
    fake.pypi.mkdir(parents=True, exist_ok=True)
    fake.attestations.write_text("[]", encoding="utf-8")
    return fake


def run_version_check(
    cwd: pathlib.Path, declared: str, tag_version: str
) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
    """Run ``version``'s pyproject.toml step for one declared version.

    Returns
    -------
    tuple[subprocess.CompletedProcess[str], dict[str, str]]
        The requested values.
    """
    (cwd / "pyproject.toml").write_text(
        f'[project]\nname = "ishiban"\nversion = "{declared}"\n', encoding="utf-8"
    )
    if not (cwd / "scripts").exists():
        link_scripts(cwd)
    github_output = cwd / "github-output"
    github_output.unlink(missing_ok=True)
    completed = run_bash(
        step_script("version", "Check the pyproject.toml version against the tag"),
        cwd,
        {"TAG_VERSION": tag_version, "GITHUB_OUTPUT": str(github_output)},
    )
    return completed, outputs(github_output)
