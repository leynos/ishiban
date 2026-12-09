"""Read and execute workflow step scripts in a scratch directory.

The release tests run the checked-in ``run`` bodies of ``release.yml`` rather
than restating them, so the contract is what a tag push actually executes.
Steps that call ``scripts/`` see the repository's copy through
:func:`link_scripts`, and :func:`fake_release` routes ``gh`` and ``curl`` to
``tests/release_fake_tools.py``, whose directories stand in for the GitHub
Release and PyPI.
"""

import os
import pathlib
import re
import shutil
import stat
import subprocess  # ruff: ignore[suspicious-subprocess-import] - executes checked-in workflow code.
import typing as typ

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW = "release.yml"
FAKE_TOOLS = pathlib.Path(__file__).with_name("release_fake_tools.py")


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


def telemetry_inputs(job_name: str, *, workflow: str = WORKFLOW) -> dict[str, object]:
    """Return one job's telemetry step inputs.

    Returns
    -------
    dict[str, object]
        The ``with`` mapping of the job's release-telemetry step.
    """
    found = [
        item
        for item in steps(workflow, job_name)
        if item.get("uses") == "./.github/actions/release-telemetry"
    ]
    _require(condition=bool(found), message=f"{job_name} must record its phase")
    return typ.cast("dict[str, object]", found[-1]["with"])


def uses(job_name: str, prefix: str, *, workflow: str = WORKFLOW) -> dict[str, object]:
    """Return the single step of ``job_name`` that uses action ``prefix``.

    Returns
    -------
    dict[str, object]
        The one matching step, whose ``uses`` is pinned by commit SHA.
    """
    found = [
        item
        for item in steps(workflow, job_name)
        if str(item.get("uses", "")).startswith(f"{prefix}@")
    ]
    _require(
        condition=len(found) == 1,
        message=f"{job_name} must use {prefix} exactly once",
    )
    match = re.search(r"@[0-9a-f]{40}$", str(found[0]["uses"]))
    _require(condition=match is not None, message=f"{prefix} must be pinned by SHA")
    return found[0]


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
        [typ.cast("str", bash), "-e", "-c", script],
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
