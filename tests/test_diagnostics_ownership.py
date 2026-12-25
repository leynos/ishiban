"""Require every Ishiban logger to come from the owned diagnostics boundary."""

import ast
import pathlib

import pytest

from ishiban import diagnostics

_PACKAGE = pathlib.Path(diagnostics.__file__).parent
_MODULES = sorted(_PACKAGE.rglob("*.py"))


def _module_name(path: pathlib.Path) -> str:
    """Name a package file as Python imports it.

    Returns
    -------
    str
        For example, ``"ishiban.storage.remote_cache"``.
    """
    return ".".join(path.relative_to(_PACKAGE.parent).with_suffix("").parts)


def _imported_modules(tree: ast.AST) -> set[str]:
    """Collect the modules that one file imports anywhere, even for typing.

    Returns
    -------
    set of str
        Dotted names, for example ``{"logging.handlers"}``.
    """
    names = set()
    for node in ast.walk(tree):
        match node:
            case ast.Import(names=aliases):
                names.update(alias.name for alias in aliases)
            case ast.ImportFrom(module=module):
                names.add(module or "")
    return names


def _acquired_loggers(tree: ast.AST, module: str) -> set[str]:
    """Resolve the name in each ``diagnostics.get_logger`` call.

    Returns
    -------
    set of str
        Logger names. An argument of any other form is returned as source, so
        that the policy check rejects it.
    """
    known = {"__name__": module, "diagnostics.COLLECTOR": diagnostics.COLLECTOR}
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and ast.unparse(node.func) == (
            "diagnostics.get_logger"
        ):
            argument = node.args[0]
            source = ast.unparse(argument)
            is_literal = isinstance(argument, ast.Constant)
            names.add(str(argument.value) if is_literal else known.get(source, source))
    return names


@pytest.mark.parametrize("path", _MODULES, ids=_module_name)
def test_module_uses_only_governed_loggers(path: pathlib.Path) -> None:
    """A standard-library or unnamed logger would escape the level policy."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported = {name.partition(".")[0] for name in _imported_modules(tree)}
    assert "logging" not in imported, "Acquire the logger through diagnostics."
    if path.name != "diagnostics.py":
        assert "femtologging" not in imported, "Only the boundary imports this."
    acquired = _acquired_loggers(tree, _module_name(path))
    assert acquired <= set(diagnostics.known_logger_names()), (
        "Name every logger in the level policy."
    )


def test_level_policy_names_each_logger_once() -> None:
    """A name in both level groups would take whichever is applied last."""
    names = diagnostics.known_logger_names()
    assert len(names) == len(set(names)), "Give each logger one level."
