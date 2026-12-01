"""The distribution gate is wired into CI and the default suite skips it."""

import pathlib
import tomllib
import typing as typ

import yaml

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


def _ci_steps() -> list[dict[str, object]]:
    """Return the steps of the CI validation job.

    Returns
    -------
    list[dict[str, object]]
        Every step declared by the ``lint-test`` job.
    """
    document = yaml.safe_load(
        (_REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    )
    return typ.cast("list[dict[str, object]]", document["jobs"]["lint-test"]["steps"])


def _step_named(name: str) -> dict[str, object]:
    """Return the CI step called ``name``.

    Returns
    -------
    dict[str, object]
        The matching step declaration.
    """
    return next(step for step in _ci_steps() if step.get("name") == name)


def _pyproject() -> dict[str, object]:
    """Return the parsed project configuration.

    Returns
    -------
    dict[str, object]
        The decoded ``pyproject.toml``.
    """
    return tomllib.loads((_REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def _dev_dependencies() -> list[str]:
    """Return the parsed development dependency group.

    Returns
    -------
    list[str]
        Every requirement in the ``dev`` group.
    """
    groups = typ.cast("dict[str, object]", _pyproject()["dependency-groups"])
    return typ.cast("list[str]", groups["dev"])


def test_ci_builds_the_frontend_before_verifying_distributions() -> None:
    """The installed-artefact gate runs after the bundle exists."""
    names = [step.get("name") for step in _ci_steps()]
    built = names.index("Build browser interface")
    verified = names.index("Build and verify distributions")
    assert built < verified, "The distributions must be built after the frontend."
    assert _step_named("Build and verify distributions")["run"] == "make test-dist", (
        "CI must use the repository's distribution target."
    )


def test_the_default_suite_deselects_distribution_tests() -> None:
    """A checkout without built distributions still runs the default suite."""
    tools = typ.cast("dict[str, object]", _pyproject()["tool"])
    options = typ.cast("dict[str, object]", tools["pytest"])
    ini = typ.cast("dict[str, object]", options["ini_options"])
    addopts = typ.cast("str", ini["addopts"])
    assert "not distribution" in addopts, (
        "The default suite must deselect distribution tests."
    )
    markers = typ.cast("list[object]", ini["markers"])
    assert any(str(marker).startswith("distribution:") for marker in markers), (
        "The distribution marker must be registered by name."
    )


def test_the_packaging_oracle_is_available_to_the_version_properties() -> None:
    """The pre-release classifier is compared against ``packaging``."""
    dependencies = _dev_dependencies()
    assert any(requirement.startswith("packaging==") for requirement in dependencies), (
        "The release version property tests require the packaging oracle."
    )


def test_the_release_build_reuses_the_prepared_frontend_and_inspects_it() -> None:
    """The local release target cannot bypass the browser build or inspection."""
    makefile = (_REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    required = [
        "dist: build-web",
        "-m scripts.release_dist_inspect dist",
        "build-release: dist",
        "test-dist: build $(VENV_TOOLS) dist",
    ]
    missing = [fragment for fragment in required if fragment not in makefile]
    assert not missing, f"The release targets must keep: {missing}"
