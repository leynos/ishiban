"""Exercise the repository policy with the Hecate CLI pinned by make architecture."""

import json
import os
import pathlib
import shutil

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("ISHIBAN_TEST_HECATE") != "1",
    reason="make architecture supplies the pinned Hecate CLI",
)

_POLICY = pathlib.Path(__file__).resolve().parents[1] / "architecture.toml"


@pytest.fixture
def package(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """Isolate a miniature package without changing the gate's classification rules.

    Returns
    -------
    pathlib.Path
        The temporary package where a test can add, for example, workflow.py.
    """
    shutil.copyfile(_POLICY, tmp_path / _POLICY.name)
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "ishiban"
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
        ("workflow", "turn_fields"),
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
        ("studio_api", "studio_roadmap_github"),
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
