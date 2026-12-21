"""Protect the direct dependencies of workflow, PR policy and session reads."""

import ast
import pathlib

import pytest

_ALLOWED = frozenset({"collections.abc", "dataclasses", "typing", "ishiban.domain"})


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


def _forbidden_imports(source: str) -> set[str]:
    """Find unapproved modules even inside functions and type guards.

    Returns
    -------
    set[str]
        Dependencies outside the policy allowlist.

    Examples
    --------
    >>> _forbidden_imports("import falcon as web")
    {'falcon'}
    """
    return _imported_modules(source) - _ALLOWED


@pytest.mark.parametrize(
    ("module", "allowed"),
    [
        ("workflow", _ALLOWED),
        ("primary_pr", _ALLOWED),
        ("refresh_policy", frozenset({"dataclasses", "typing"})),
        ("workspace_identity", frozenset({"dataclasses"})),
    ],
)
def test_policy_dependencies(module: str, allowed: frozenset[str]) -> None:
    """Keep workflow decisions independent of transports and storage."""
    path = pathlib.Path(__file__).resolve().parents[1] / "ishiban" / f"{module}.py"
    violations = _imported_modules(path.read_text(encoding="utf-8")) - allowed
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
    assert _forbidden_imports(source) == {forbidden}, f"Expected to reject {source!r}"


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
