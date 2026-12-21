"""Protect the direct dependencies of policy and read-only ports.

Direct import allowlists for policy, ports and journal modules reject even
frameworks that Hecate does not classify. The coverage test reads the Hecate
groups in architecture.toml and fails if their protected prefixes diverge
from the modules in _ALLOWED.
"""

import ast
import pathlib
import tomllib

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_RECORDS = frozenset({"collections.abc", "dataclasses", "typing"})
_DOMAIN = _RECORDS | {"ishiban.domain"}
_ALLOWED = {
    "background_policy": _RECORDS | {"math"},
    "background_schedule_policy": _RECORDS,
    "board_health": {"dataclasses", "enum", "typing", "ishiban.source_health"},
    "board_navigation": _RECORDS
    | {"ishiban.session_identity", "ishiban.session_registry"},
    "cache_entries": {"collections", "typing"},
    "history_time": {"datetime", "re"},
    "observation": _RECORDS | {"contextlib"},
    "observation_journal": {
        "ishiban.domain",
        "ishiban.observation",
        "ishiban.source_health",
        "typing",
    },
    "pr_identity": {"re"},
    "primary_pr": _DOMAIN,
    "pure": frozenset(),
    "refresh_policy": {"dataclasses", "typing"},
    "session_identity": {"re"},
    "session_read_ports": _DOMAIN | {"ishiban.session_registry"},
    "session_registry": _DOMAIN,
    "source_health": _RECORDS,
    "source_policy": {"ishiban.session_registry", "typing"},
    "stale_active_read": {"dataclasses", "ishiban.domain", "typing"},
    "task_annotation_policy": {"dataclasses", "ishiban.session_identity", "typing"},
    "workflow": _DOMAIN,
    "workspace_identity": {"dataclasses"},
}


def test_policy_coverage_matches_hecate() -> None:
    """Require a direct allowlist even for frameworks unknown to Hecate."""
    with (_ROOT / "architecture.toml").open("rb") as policy:
        groups = tomllib.load(policy)["tool"]["hecate"]["groups"]
    protected = {
        prefix
        for group in groups
        if group["name"] in {"policy", "ports", "journal", "workspace_identity"}
        for prefix in group["prefixes"]
    }
    assert protected == {f"ishiban.{name}" for name in _ALLOWED}, (
        "Keep the explicit allowlists aligned with the protected modules."
    )


def _imported_modules(source: str) -> set[str]:
    """Collect direct dependencies, including local and type-only imports.

    Returns
    -------
    set[str]
        For example, a package import of storage resolves to ishiban.storage.
    """
    modules: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        match node:
            case ast.Import(names=names):
                modules.update(alias.name for alias in names)
            case (
                ast.ImportFrom(level=0, module="ishiban", names=names)
                | ast.ImportFrom(level=1, module=None, names=names)
            ):
                modules.update(f"ishiban.{alias.name}" for alias in names)
            case ast.ImportFrom(level=level, module=target):
                modules.add("." * level + (target or ""))
    return modules


def _forbidden_imports(source: str, module: str) -> set[str]:
    """Find unapproved modules even inside functions and type guards.

    Returns
    -------
    set[str]
        Dependencies outside the policy allowlist.

    Examples
    --------
    >>> _forbidden_imports("import falcon as web", "workflow")
    {'falcon'}
    """
    return _imported_modules(source) - _ALLOWED[module]


@pytest.mark.parametrize("module", sorted(_ALLOWED))
def test_policy_dependencies(module: str) -> None:
    """Keep policy and contracts independent of transports and storage."""
    path = _ROOT / "ishiban" / f"{module}.py"
    violations = _forbidden_imports(path.read_text(encoding="utf-8"), module)
    assert not violations, f"{module} imports forbidden dependencies: {violations}"


@pytest.mark.parametrize(
    ("source", "forbidden"),
    [
        ("import typing, falcon as web", "falcon"),
        ("def load():\n    from ishiban.storage import Store", "ishiban.storage"),
        ("from .lody import read_catalogue", ".lody"),
        ("from ishiban import commands", "ishiban.commands"),
        ("from . import storage as db", "ishiban.storage"),
        ("from .storage import Store", ".storage"),
    ],
)
def test_detect_adapter_imports(source: str, forbidden: str) -> None:
    """Demonstrate that aliasing or deferring an import cannot hide it."""
    assert _forbidden_imports(source, "workflow") == {forbidden}, (
        f"Expected to reject {source!r}"
    )


@pytest.mark.parametrize(
    "module", ["observation", "session_identity", "session_registry"]
)
def test_unlisted_framework_is_rejected(module: str) -> None:
    """An external dependency need not appear in Hecate to violate policy."""
    source = "def attach():\n    from fastapi import FastAPI as Server"
    assert _forbidden_imports(source, module) == {"fastapi"}, (
        "Reject an unclassified framework, including deferred and aliased imports."
    )


@pytest.mark.parametrize(
    "module",
    [
        "session_reads",
        "session_read_fence",
        "provider_sweep",
        "native_sweep_batch",
        "activity_resolution",
        "session_read_results",
    ],
)
def test_session_reads_do_not_import_storage(module: str) -> None:
    """Owner reads consume projections through ports even inside type guards."""
    path = pathlib.Path(__file__).resolve().parents[1] / "ishiban" / f"{module}.py"
    imports = _imported_modules(path.read_text(encoding="utf-8"))
    forbidden = {
        name
        for name in imports
        if name in {"ishiban.storage", ".storage", "sqlalchemy"}
        or name.startswith(("ishiban.storage.", ".storage.", "sqlalchemy."))
    }
    assert not forbidden, f"{module} imports storage directly: {forbidden}"
