"""Contract checks for the reusable distribution build workflow.

``build-wheels.yml`` must prove the published distributions before the release
workflow attests them: the Bun version matches ``package.json``, the browser
bundle is prepared, the archives are built from a fixed source timestamp,
inspected and installed, and exactly one wheel and one sdist are handed on.
"""

import json
import pathlib
import re
import typing as typ

import pytest
import yaml

from tests.release_workflow_support import ROOT

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_WORKFLOW = "build-wheels.yml"
_JOB = "build"
_PINNED = re.compile(r"@[0-9a-f]{40}$")


def _workflow() -> dict[str, object]:
    """Return the parsed build workflow.

    Returns
    -------
    dict[str, object]
        The decoded workflow document.
    """
    text = (ROOT / ".github" / "workflows" / _WORKFLOW).read_text(encoding="utf-8")
    return typ.cast("dict[str, object]", yaml.safe_load(text))


def _steps() -> list[dict[str, object]]:
    """Return the build job's steps.

    Returns
    -------
    list[dict[str, object]]
        Every step declared by the build job.
    """
    job = typ.cast("dict[str, object]", _workflow()["jobs"])[_JOB]
    return typ.cast(
        "list[dict[str, object]]", typ.cast("dict[str, object]", job)["steps"]
    )


def _step(name: str) -> dict[str, object]:
    """Return one named build step.

    Returns
    -------
    dict[str, object]
        The matching step.
    """
    return next(step for step in _steps() if step.get("name") == name)


def _uses(prefix: str) -> dict[str, object]:
    """Return the single pinned step that uses ``prefix``.

    Returns
    -------
    dict[str, object]
        The matching step.
    """
    found = [
        step for step in _steps() if str(step.get("uses", "")).startswith(f"{prefix}@")
    ]
    assert len(found) == 1, f"{_WORKFLOW} must use {prefix} exactly once"
    assert _PINNED.search(str(found[0]["uses"])), f"{prefix} must be pinned by SHA"
    return found[0]


def test_the_build_is_a_reusable_read_only_workflow() -> None:
    """The release caller supplies the Python version; the build cannot write."""
    document = typ.cast("dict[object, object]", _workflow())
    workflow_call = typ.cast("dict[str, object]", document[True])["workflow_call"]
    assert workflow_call == {
        "inputs": {"python-version": {"type": "string", "required": True}}
    }, "The build is a reusable read only workflow"
    assert document["permissions"] == {"contents": "read"}, (
        "The build is a reusable read only workflow"
    )


def test_bun_matches_the_package_manager_declaration() -> None:
    """The bundle is built with exactly the version package.json pins."""
    setup = _uses("oven-sh/setup-bun")
    setup_inputs = typ.cast("dict[str, object]", setup["with"])
    assert setup_inputs == {"bun-version": "1.4.3"}, (
        "Bun matches the package manager declaration"
    )
    package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    assert setup_inputs["bun-version"] == package["packageManager"].removeprefix(
        "bun@"
    ), "the workflow must use the declared Bun release"
    script = str(_step("Verify the Bun version matches package.json")["run"])
    for fragment in (
        "package.json",
        'found="bun@$(bun --version)"',
        "::error title=bun-version::",
    ):
        assert fragment in script, f"the Bun check must include {fragment!r}"


def test_the_frontend_precedes_the_timestamp_and_the_archives() -> None:
    """The bundle is prepared, then stamped, built, inspected and uploaded."""
    names = [step.get("name") for step in _steps()]
    order = [
        "Verify the Bun version matches package.json",
        "Build the browser bundle",
        "Set the reproducible source timestamp",
        "Build and verify the distributions",
        "Inspect the distribution contract",
        "Upload the distributions",
    ]
    positions = [names.index(name) for name in order]
    assert positions == sorted(positions), f"the build order must be {order}"
    assert names.index("Upload the distributions") < len(names) - 1, (
        "telemetry must come last"
    )


def test_the_timestamp_uses_the_commit_time() -> None:
    """A fixed source epoch makes a rebuild of the same commit reproducible."""
    script = str(_step("Set the reproducible source timestamp")["run"])
    assert "SOURCE_DATE_EPOCH=$(git log -1 --format=%ct)" in script, (
        "The timestamp uses the commit time"
    )


def test_the_build_runs_the_distribution_gate_and_the_inspector() -> None:
    """The build proves installation and archive contents before handoff."""
    assert _step("Build and verify the distributions")["run"] == "make test-dist", (
        "The build runs the distribution gate and the inspector"
    )
    assert _step("Inspect the distribution contract")["run"] == (
        "python3 -m scripts.release_dist_inspect dist"
    ), "The build runs the distribution gate and the inspector"
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "pytest -m distribution" in makefile, (
        "the distribution gate must run the installed-artefact suite"
    )


def test_exactly_one_wheel_and_one_sdist_are_uploaded() -> None:
    """The handoff carries both archive kinds and fails when either is absent."""
    upload = _uses("actions/upload-artifact")
    assert upload["with"] == {
        "name": "distributions",
        "path": "dist/*.whl\ndist/*.tar.gz\n",
        "if-no-files-found": "error",
    }, "Exactly one wheel and one sdist are uploaded"


def test_every_action_is_pinned_to_a_commit() -> None:
    """A tag could be moved; only a commit pin is immutable."""
    for step in _steps():
        uses = step.get("uses")
        if isinstance(uses, str) and not uses.startswith("./"):
            assert _PINNED.search(uses), f"{uses} must be pinned by commit SHA"


@pytest.mark.parametrize(
    "step_name",
    [
        "Check out repository",
        "Set up Python",
        "Install uv",
        "Set up Bun",
        "Verify the Bun version matches package.json",
        "Build the browser bundle",
        "Set the reproducible source timestamp",
        "Build and verify the distributions",
        "Inspect the distribution contract",
        "Upload the distributions",
        "Start the phase clock",
    ],
)
def test_the_expected_steps_exist(step_name: str) -> None:
    """A renamed step would silently escape the contracts above."""
    names = [step.get("name") for step in _steps()]
    assert step_name in names, f"{_WORKFLOW} must keep the step {step_name!r}"


def test_an_unknown_extension_is_not_needed() -> None:
    """The build is pure Python: no cross-platform matrix or native toolchain."""
    document = _workflow()
    serialized = json.dumps(document)
    for forbidden in ("cibuildwheel", "maturin", "Cargo.toml", "matrix"):
        assert forbidden not in serialized, f"the pure build must not use {forbidden!r}"


def _definitions() -> cabc.Iterator[dict[str, object]]:
    """Yield every step mapping that declares a ``run`` script.

    Yields
    ------
    cabc.Iterator[dict[str, object]]
        Each produced value.
    """
    pending: list[object] = [_workflow()]
    while pending:
        match pending.pop():
            case dict() as node:
                if isinstance(node.get("run"), str):
                    yield typ.cast("dict[str, object]", node)
                pending.extend(node.values())
            case list() as items:
                pending.extend(items)
            case _:
                continue


def test_no_build_script_expands_a_template_expression() -> None:
    """Values reach the shell through ``env`` or the runner context."""
    scripts = [typ.cast("str", step["run"]) for step in _definitions()]
    assert scripts, "the scan must reach the build scripts"
    assert not [script for script in scripts if "${{" in script], (
        "route build values through env"
    )


def test_the_expected_python_version_reaches_setup() -> None:
    """The caller's version is used verbatim by setup-python."""
    setup = _uses("actions/setup-python")
    setup_inputs = typ.cast("dict[str, object]", setup["with"])
    assert setup_inputs == {"python-version": "${{ inputs['python-version'] }}"}, (
        "The expected python version reaches setup"
    )


def test_the_build_workflow_file_is_the_only_definition() -> None:
    """The retired composite actions are not referenced anywhere."""
    paths = list((ROOT / ".github" / "actions").glob("*/action.yml"))
    names = {path.parent.name for path in paths}
    assert "build-wheels" not in names, "the cibuildwheel action must be gone"
    assert "pure-python-wheel" not in names, "the pure-wheel action must be gone"
    assert pathlib.Path(ROOT / ".github" / "workflows" / _WORKFLOW).is_file(), (
        "The build workflow file is the only definition"
    )
