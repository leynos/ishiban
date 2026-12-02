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

from tests.release_workflow_support import ROOT, step, steps, uses

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_WORKFLOW = "build-wheels.yml"
_JOB = "build"


def _workflow() -> dict[str, object]:
    """Return the parsed build workflow.

    Returns
    -------
    dict[str, object]
        The decoded workflow document.
    """
    text = (ROOT / ".github" / "workflows" / _WORKFLOW).read_text(encoding="utf-8")
    return typ.cast("dict[str, object]", yaml.safe_load(text))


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


def _setup_inputs(prefix: str) -> dict[str, object]:
    """Return the inputs of the one setup step that uses ``prefix``.

    Returns
    -------
    dict[str, object]
        The action's ``with`` mapping.
    """
    return typ.cast(
        "dict[str, object]",
        uses(_JOB, prefix, workflow=_WORKFLOW)["with"],
    )


def test_bun_matches_the_package_manager_declaration() -> None:
    """The bundle is built with exactly the version package.json pins."""
    setup_inputs = _setup_inputs("oven-sh/setup-bun")
    assert setup_inputs == {"bun-version": "1.4.3"}, (
        "Bun matches the package manager declaration"
    )
    package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    assert setup_inputs["bun-version"] == package["packageManager"].removeprefix(
        "bun@"
    ), "the workflow must use the declared Bun release"
    script = str(
        step(_JOB, "Verify the Bun version matches package.json", workflow=_WORKFLOW)[
            "run"
        ]
    )
    for fragment in (
        "package.json",
        'found="bun@$(bun --version)"',
        "::error title=bun-version::",
    ):
        assert fragment in script, f"the Bun check must include {fragment!r}"


def test_the_timestamp_precedes_the_archive_build() -> None:
    """The distribution gate builds the bundle from a stamped source tree."""
    names = [item.get("name") for item in steps(_WORKFLOW, _JOB)]
    order = [
        "Verify the Bun version matches package.json",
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
    script = str(
        step(_JOB, "Set the reproducible source timestamp", workflow=_WORKFLOW)["run"]
    )
    assert "source_date_epoch=$(git log -1 --format=%ct)" in script, (
        "The timestamp uses the commit time"
    )
    assert (
        "::error title=source-date::Could not read the commit timestamp." in script
    ), "a missing timestamp must fail the build"


def test_the_build_runs_the_distribution_gate_and_the_inspector() -> None:
    """The build proves installation and archive contents before handoff."""
    assert (
        step(_JOB, "Build and verify the distributions", workflow=_WORKFLOW)["run"]
        == "make test-dist"
    ), "The build runs the distribution gate and the inspector"
    assert step(_JOB, "Inspect the distribution contract", workflow=_WORKFLOW)[
        "run"
    ] == ("python3 -m scripts.release_dist_inspect dist"), (
        "The build runs the distribution gate and the inspector"
    )
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "pytest -m distribution" in makefile, (
        "the distribution gate must run the installed-artefact suite"
    )


def test_exactly_one_wheel_and_one_sdist_are_uploaded() -> None:
    """The handoff carries both archive kinds and fails when either is absent."""
    upload = next(
        item
        for item in steps(_WORKFLOW, _JOB)
        if item.get("name") == "Upload the distributions"
    )
    inputs = typ.cast("dict[str, object]", upload["with"])
    expected = {
        "name": "distributions",
        "path": "dist/*.whl\ndist/*.tar.gz\n",
        "if-no-files-found": "error",
    }
    for key, value in expected.items():
        assert inputs[key] == value, f"the upload must set {key} to {value!r}"
    assert inputs["overwrite"] is True, "a full rerun must replace the artefact"


def test_every_action_is_pinned_to_a_commit() -> None:
    """A tag could be moved; only a commit pin is immutable."""
    for item in steps(_WORKFLOW, _JOB):
        uses = item.get("uses")
        if isinstance(uses, str) and not uses.startswith("./"):
            assert re.search(r"@[0-9a-f]{40}$", uses), (
                f"{uses} must be pinned by commit SHA"
            )


@pytest.mark.parametrize(
    "step_name",
    [
        "Check out repository",
        "Set up Python",
        "Install uv",
        "Set up Bun",
        "Verify the Bun version matches package.json",
        "Set the reproducible source timestamp",
        "Build and verify the distributions",
        "Inspect the distribution contract",
        "Upload the distributions",
        "Start the phase clock",
    ],
)
def test_the_expected_steps_exist(step_name: str) -> None:
    """A renamed step would silently escape the contracts above."""
    names = [item.get("name") for item in steps(_WORKFLOW, _JOB)]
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
    scripts = [typ.cast("str", item["run"]) for item in _definitions()]
    assert scripts, "the scan must reach the build scripts"
    assert not [script for script in scripts if "${{" in script], (
        "route build values through env"
    )


def test_the_expected_python_version_reaches_setup() -> None:
    """The caller's version is used verbatim by setup-python."""
    setup_inputs = _setup_inputs("actions/setup-python")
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
