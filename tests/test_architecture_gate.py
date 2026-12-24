"""Exercise the repository policy with the Hecate CLI pinned by make architecture."""

import contextlib
import json
import os
import pathlib
import shutil
import typing as typ

import pytest

if typ.TYPE_CHECKING:
    import collections.abc as cabc

pytestmark = pytest.mark.skipif(
    os.environ.get("ISHIBAN_TEST_HECATE") != "1",
    reason="make architecture supplies the pinned Hecate CLI",
)

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_POLICY = _ROOT / "architecture.toml"
# Assertions and obligations name real modules, which a miniature package lacks.
_FIRST_ASSERTION = "[[tool.hecate.assertions]]"
# This stands in for a removed step, both as a statement and after `with`.
_INERT_STEP = "contextlib.nullcontext()"


@pytest.fixture
def workdir(tmp_path: pathlib.Path) -> cabc.Iterator[pathlib.Path]:
    """Run the gate in an empty directory, away from the checkout.

    Yields
    ------
    pathlib.Path
        The working directory, where a test can write architecture.toml.
    """
    with contextlib.chdir(tmp_path):
        yield tmp_path


@pytest.fixture
def package(workdir: pathlib.Path) -> pathlib.Path:
    """Isolate a miniature package without changing the gate's classification rules.

    Returns
    -------
    pathlib.Path
        The temporary package where a test can add, for example, workflow.py.
    """
    groups, _, _ = _POLICY.read_text(encoding="utf-8").partition(_FIRST_ASSERTION)
    (workdir / _POLICY.name).write_text(groups, encoding="utf-8")
    root = workdir / "ishiban"
    (root / "storage").mkdir(parents=True)
    for module in ("__init__.py", "domain.py", "lody.py"):
        (root / module).touch()
    (root / "storage" / "__init__.py").write_text(
        "from .store import Store\n", encoding="utf-8"
    )
    (root / "storage" / "collector_boundary.py").touch()
    (root / "storage" / "store.py").write_text("class Store: pass\n", encoding="utf-8")
    return root


def _check() -> int:
    """Run Hecate in-process so ordinary test collection never installs a tool.

    Returns
    -------
    int
        The CLI exit code, for example 1 for an architecture violation.
    """
    try:
        cli = pytest.importorskip("hecate.cli")
    except pytest.skip.Exception:
        pytest.fail("make architecture must supply the pinned Hecate CLI")
    return cli.main(["check", "--config", _POLICY.name, "--format", "json"])


def _forbidden_edges(
    capsys: pytest.CaptureFixture[str],
) -> set[tuple[str, str, str, str]]:
    """Identify the precise import violations in the captured Hecate report.

    Returns
    -------
    set
        For example, an unclassified module alone yields no forbidden edges.
    """
    violations = json.loads(capsys.readouterr().out)["violations"]
    return {
        (edge["rule_id"], edge["importer"], edge["imported"], edge["state"])
        for edge in violations
    }


@pytest.mark.parametrize(
    ("caller", "dependency"),
    [
        ("board_queries", "dashboard_families"),
        ("board_queries", "lody_links"),
        ("board_queries", "public_projection"),
        ("board_queries", "health_projection"),
        ("public_projection", "lody_links"),
        ("board_presentation", "storage.store"),
        ("board_queries", "session_reads"),
        ("dashboard_destinations", "board_queries"),
        ("board_navigation", "lody_links"),
        ("board_health", "health_projection"),
        ("dashboard_dump", "board_api"),
        ("dashboard_dump", "storage.store"),
        ("session_reads", "storage.store"),
        ("observation_journal", "storage.store"),
        ("source_health", "storage.store"),
        ("collector_retry", "collector_health"),
        ("collector_health", "collector_wiring"),
        ("refresh_policy", "observer_diagnostics"),
        ("workspace_identity", "workspace_state"),
        ("source_supervision", "storage.store"),
        ("source_supervision", "task_ownership"),
        ("source_refresh", "storage.store"),
        ("session_reads", "session_read_diagnostics"),
        ("provider_sweep", "diagnostics"),
        ("provider_enrichment", "diagnostics"),
        ("provider_enrichment", "session_read_diagnostics"),
        ("provider_enrichment", "storage.store"),
        ("session_read_fence", "storage.store"),
        ("provider_sweep", "storage.store"),
        ("native_sweep_batch", "storage.store"),
        ("board_queries", "api_readers"),
    ],
)
def test_dependency_direction(
    package: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    caller: str,
    dependency: str,
) -> None:
    """Keep query and export decisions independent of outer adapters."""
    if dependency != "storage.store":
        (package / f"{dependency}.py").touch()
    (package / f"{caller}.py").write_text(
        f"import ishiban.{dependency}\n", encoding="utf-8"
    )
    assert _check() == 1, "Reject dependencies pointing back towards adapters."
    expected = ("HEC001", f"ishiban.{caller}", f"ishiban.{dependency}", "forbidden")
    assert expected in _forbidden_edges(capsys), "Require the intended dependency rule."


def test_domain_import_allowed(
    package: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Policy can depend on domain types without even a warning."""
    (package / "workflow.py").write_text("import ishiban.domain\n", encoding="utf-8")
    assert _check() == 0, "Allow workflow to use domain types."
    report = json.loads(capsys.readouterr().out)
    assert report["ok"], "The policy should accept this package."
    assert not report["warnings"], "Domain facts need no exception."


@pytest.mark.parametrize(
    ("source", "target"),
    [
        ("import falcon as web", "falcon"),
        ('import importlib\nimportlib.import_module("ishiban.lody")', "ishiban.lody"),
        (
            (
                "from importlib import import_module as load\n"
                'def connect():\n    load("ishiban.storage.store")'
            ),
            "ishiban.storage.store",
        ),
        ("def load():\n    import ishiban.lody", "ishiban.lody"),
        (
            "import typing\nif typing.TYPE_CHECKING:\n    import sqlalchemy",
            "sqlalchemy",
        ),
        ("from . import storage", "ishiban.storage"),
        ("from .storage import Store", "ishiban.storage.store.Store"),
    ],
)
def test_policy_import_rejected(
    package: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    source: str,
    target: str,
) -> None:
    """Aliases, import placement and package barrels cannot hide a forbidden edge."""
    (package / "workflow.py").write_text(source, encoding="utf-8")
    assert _check() == 1, "Reject the adapter dependency."
    expected = ("HEC001", "ishiban.workflow", target, "forbidden")
    assert expected in _forbidden_edges(capsys), "Name the target and its importer."


@pytest.mark.parametrize(
    ("module", "target"),
    [
        ("domain", "msgspec"),
        ("observer_diagnostics", "ishiban.storage.collector_boundary"),
    ],
)
def test_existing_dependency_warns(
    package: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    module: str,
    target: str,
) -> None:
    """Each existing exception stays visible without blocking the gate."""
    (package / f"{module}.py").write_text(f"import {target}\n", encoding="utf-8")
    assert _check() == 0, "Keep existing coupling advisory."
    (warning,) = json.loads(capsys.readouterr().out)["warnings"]
    assert warning["rule_id"] == "HEC001", "Use the dependency rule for this edge."
    assert warning["importer"] == f"ishiban.{module}", "Identify the importer."
    assert warning["imported"] == target, "Identify the dependency."
    assert warning["state"] == "warned", "Keep the edge visible."


def test_bare_package_edge_is_advisory(
    package: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A permitted submodule import leaves only the bare package unclassified."""
    (package / "workflow.py").write_text(
        "from ishiban import domain\n", encoding="utf-8"
    )
    assert _check() == 0, "Allow the resolved domain dependency."
    (edge,) = json.loads(capsys.readouterr().out)["coverage"]
    assert edge["importer"] == "ishiban.workflow", "Identify the policy importer."
    assert edge["imported"] == "ishiban", "Only the bare package lacks a group."
    assert edge["state"] == "unclassified", "Preserve explicit module classification."
    assert edge["severity"] == "warning", "Keep the bare edge advisory."


def test_unclassified_module_rejected(
    package: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A new responsibility requires classification even before its first import."""
    (package / "unassigned.py").touch()
    assert _check() == 1, "Fail even when the new module has no imports."
    (finding,) = json.loads(capsys.readouterr().out)["unclassified_modules"]
    identity = (finding["rule_id"], finding["module"], finding["severity"])
    assert identity == ("HEC002", "ishiban.unassigned", "error"), (
        "Identify the unclassified module as a blocking coverage error."
    )


def test_workspace_marker_rejects_cli_framework(
    package: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Keep marker decoding independent of command-line error presentation."""
    (package / "workspace_state.py").write_text("import cyclopts\n", encoding="utf-8")
    assert _check() == 1, "Only the CLI should translate marker failures."
    expected = ("HEC001", "ishiban.workspace_state", "cyclopts", "forbidden")
    assert expected in _forbidden_edges(capsys), "Identify the CLI framework import."


@pytest.fixture
def checkout(workdir: pathlib.Path) -> pathlib.Path:
    """Copy the real package and its whole policy, so a test can break either.

    Returns
    -------
    pathlib.Path
        The directory holding, for example, architecture.toml and ishiban/cli.py.
    """
    shutil.copyfile(_POLICY, workdir / _POLICY.name)
    shutil.copytree(
        _ROOT / "ishiban",
        workdir / "ishiban",
        ignore=lambda _, names: [name for name in names if not _is_scanned(name)],
    )
    return workdir


def _is_scanned(name: str) -> bool:
    """Tell whether Hecate could read a file or directory of this name.

    Returns
    -------
    bool
        True for cli.py and storage, for example, and False for app.js.
    """
    return name != "__pycache__" and pathlib.PurePath(name).suffix in {"", ".py"}


def _replace(path: pathlib.Path, old: str, new: str) -> None:
    """Change one known fragment, and fail if the source no longer has it."""
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1, f"Expected {old!r} exactly once in {path.name}."
    path.write_text(text.replace(old, new), encoding="utf-8")


def test_widened_permission_rejected(
    checkout: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Granting policy modules HTTP access fails before any code imports it."""
    policy_group = 'allowed = ["policy", "domain"]\n\n[[tool.hecate.groups]]'
    _replace(
        checkout / _POLICY.name,
        policy_group,
        policy_group.replace('"domain"]', '"domain", "web"]'),
    )
    assert _check() == 1, "Reject the permission itself."
    report = json.loads(capsys.readouterr().out)
    assert not report["violations"], "No import should be needed to detect it."
    failed = [item["assertion"] for item in report["assertions"] if not item["passed"]]
    assert failed == ["Board policy stays independent of HTTP"], (
        "Name the expectation that the new permission breaks."
    )


@pytest.mark.parametrize(
    ("step", "obligation"),
    [
        ("collector_lock(directory)", "Collection holds the state-directory lock"),
        ("await store.initialize()", "Collection prepares the store"),
        ("await store.close()", "Collection closes the store"),
    ],
)
def test_missing_startup_step_rejected(
    checkout: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    step: str,
    obligation: str,
) -> None:
    """Dropping a step from production fails even if its own tests still pass."""
    _replace(checkout / "ishiban" / "cli.py", step, _INERT_STEP)
    assert _check() == 1, "Reject a collector that skips the step."
    report = json.loads(capsys.readouterr().out)
    unmet = [item["obligation"] for item in report["obligations"] if not item["passed"]]
    assert unmet == [obligation], "Name only the step that was dropped."
