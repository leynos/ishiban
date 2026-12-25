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


def _hidden_acquisitions(tree: ast.AST) -> list[str]:
    """Find each route to ``get_logger`` that the policy check cannot read.

    Only a direct ``diagnostics.get_logger(...)`` call is readable. A renamed
    module, an imported function or a stored reference could supply a logger
    whose name this file never sees.

    Returns
    -------
    list of str
        The offending source, for example ``"from ishiban import diagnostics as d"``.
    """
    calls = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    hidden = []
    for node in ast.walk(tree):
        match node:
            case ast.Import(names=names) | ast.ImportFrom(names=names):
                is_hidden = any(_hides_boundary(node, alias) for alias in names)
            case ast.Attribute(attr="get_logger"):
                is_direct = ast.unparse(node) == "diagnostics.get_logger"
                is_hidden = not (is_direct and id(node) in calls)
            case _:
                is_hidden = False
        if is_hidden:
            hidden.append(ast.unparse(node))
    return hidden


def _hides_boundary(node: ast.Import | ast.ImportFrom, alias: ast.alias) -> bool:
    """Decide whether one import gives the boundary or its factory another name.

    Returns
    -------
    bool
        For example, ``True`` for ``from ishiban.diagnostics import get_logger``.
    """
    if isinstance(node, ast.Import):
        return alias.name == "ishiban.diagnostics"
    is_module = alias.name == "diagnostics" and alias.asname is not None
    return is_module or alias.name in {"get_logger", "*"}


@pytest.mark.parametrize(
    "source",
    [
        "from ishiban.diagnostics import get_logger",
        "from ishiban.diagnostics import get_logger as make",
        "from ishiban.diagnostics import *",
        "from ishiban import diagnostics as reports",
        "import ishiban.diagnostics",
        "import ishiban.diagnostics as reports",
        "make = diagnostics.get_logger",
        "LOGGER = reports.get_logger(__name__)",
    ],
)
def test_hidden_acquisitions_are_rejected(source: str) -> None:
    """Each form would otherwise supply a logger that the policy never checks."""
    assert _hidden_acquisitions(ast.parse(source)), "Reject this route."


def test_direct_acquisition_is_readable() -> None:
    """The one supported form is checked by its name instead."""
    tree = ast.parse(
        "from ishiban import diagnostics\n"
        "from ishiban.diagnostics import LoggerSink\n"
        "LOGGER = diagnostics.get_logger('ishiban.unlisted')\n"
    )
    assert not _hidden_acquisitions(tree), "Accept the supported form."
    assert _acquired_loggers(tree, "ishiban.example") == {"ishiban.unlisted"}, (
        "Read the name so that the policy check can reject it."
    )


@pytest.mark.parametrize("path", _MODULES, ids=_module_name)
def test_module_uses_only_governed_loggers(path: pathlib.Path) -> None:
    """A standard-library or unnamed logger would escape the level policy."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported = {name.partition(".")[0] for name in _imported_modules(tree)}
    assert "logging" not in imported, "Acquire the logger through diagnostics."
    if path.name != "diagnostics.py":
        assert "femtologging" not in imported, "Only the boundary imports this."
        assert not _hidden_acquisitions(tree), "Call diagnostics.get_logger directly."
    acquired = _acquired_loggers(tree, _module_name(path))
    if path.name == "command_diagnostics.py":
        # The handler's owner flushes the root logger, and never logs to it.
        acquired.discard("root")
    assert acquired <= set(diagnostics.known_logger_names()), (
        "Name every logger in the level policy."
    )


def test_level_policy_names_each_logger_once() -> None:
    """A name in both level groups would take whichever is applied last."""
    names = diagnostics.known_logger_names()
    assert len(names) == len(set(names)), "Give each logger one level."
