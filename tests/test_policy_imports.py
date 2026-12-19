"""Protect the direct dependencies of workflow and primary PR policy."""

import ast
import pathlib

import pytest

_ALLOWED = frozenset({"collections.abc", "dataclasses", "typing", "ishiban.domain"})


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
    modules: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        match node:
            case ast.Import(names=names):
                modules.update(alias.name for alias in names)
            case ast.ImportFrom(level=level, module=module):
                modules.add("." * level + (module or ""))
    return modules - _ALLOWED


@pytest.mark.parametrize("module", ["workflow", "primary_pr"])
def test_policy_dependencies(module: str) -> None:
    """Keep workflow decisions independent of transports and storage."""
    path = pathlib.Path(__file__).resolve().parents[1] / "ishiban" / f"{module}.py"
    violations = _forbidden_imports(path.read_text(encoding="utf-8"))
    assert not violations, f"{module} imports forbidden dependencies: {violations}"


@pytest.mark.parametrize(
    ("source", "forbidden"),
    [
        ("import typing, falcon as web", "falcon"),
        ("def load():\n    from ishiban.storage import Store", "ishiban.storage"),
        ("from .lody import read_catalogue", ".lody"),
        ("from ishiban import commands", "ishiban"),
    ],
)
def test_detect_adapter_imports(source: str, forbidden: str) -> None:
    """Demonstrate that aliasing or deferring an import cannot hide it."""
    assert _forbidden_imports(source) == {forbidden}, f"Expected to reject {source!r}"
