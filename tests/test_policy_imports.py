"""Protect the direct dependencies of policy and read-only ports.

Direct import allowlists for policy, facts, ports, journal and identity reject even
frameworks that Hecate does not classify. The coverage test reads the Hecate
groups in architecture.toml and fails if their protected prefixes diverge
from the modules in _ALLOWED.
"""

import ast
import pathlib
import tomllib

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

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
    "event_log": _RECORDS,
    "github_facts": {"dataclasses", "typing"},
    "history_time": {"datetime", "re"},
    "issue_prompt": {"html", "re"},
    "log_wording": {"ishiban.event_log", "typing"},
    "observation": _RECORDS | {"contextlib"},
    "observation_journal": {
        "ishiban.domain",
        "ishiban.observation",
        "ishiban.source_health",
        "typing",
    },
    "pr_identity": {"re"},
    "pr_inference": {"collections.abc", "typing"},
    "primary_pr": _DOMAIN,
    "pure": frozenset(),
    "refresh_policy": {"dataclasses", "typing"},
    "repository_access": {"collections.abc", "dataclasses", "enum", "typing"},
    "roadmap_collection": _RECORDS,
    "roadmap_document_policy": {"fnmatch"},
    "roadmap_context": {"msgspec", "re", "unicodedata"},
    "roadmap_examples": frozenset(),
    "roadmap_plans": {"collections.abc", "re", "typing"},
    "roadmap_profile": _RECORDS
    | {"enum", "hashlib", "json", "msgspec", "pathlib", "re"},
    "roadmap_resolution": _RECORDS | {"enum", "ishiban.roadmap_collection"},
    "roadmap_step_excerpt": {"dataclasses", "re"},
    "roadmap_summary": _RECORDS | {"itertools", "re"},
    "roadmap_unlocks": {"collections", "dataclasses", "typing"},
    "session_identity": {"re"},
    "session_read_ports": _DOMAIN | {"ishiban.session_registry"},
    "session_registry": _DOMAIN,
    "source_health": _RECORDS,
    "source_policy": {"ishiban.session_registry", "typing"},
    "stale_active_read": {"dataclasses", "ishiban.domain", "typing"},
    "studio_lody_rows": {"dataclasses"},
    "task_annotation_policy": {"dataclasses", "ishiban.session_identity", "typing"},
    "workflow": _DOMAIN,
    "workspace_identity": {"dataclasses"},
}

_DIRECT_GROUPS = frozenset({
    "catalogue_facts",
    "github_facts",
    "issue_text",
    "journal",
    "log_facts",
    "policy",
    "ports",
    "roadmap_facts",
    "workspace_identity",
})


def test_policy_coverage_matches_hecate() -> None:
    """Require a direct allowlist even for frameworks unknown to Hecate."""
    with (_ROOT / "architecture.toml").open("rb") as policy:
        groups = tomllib.load(policy)["tool"]["hecate"]["groups"]
    protected = {
        prefix
        for group in groups
        if group["name"] in _DIRECT_GROUPS
        for prefix in group["prefixes"]
    }
    assert protected == {f"ishiban.{name}" for name in _ALLOWED}, (
        "Keep the explicit allowlists aligned with the protected modules."
    )


def _module_source(module: str) -> str:
    """Read one Ishiban module as text.

    Returns
    -------
    str
        The source that the import checks parse without running it.
    """
    return (_ROOT / "ishiban" / f"{module}.py").read_text(encoding="utf-8")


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
            case ast.ImportFrom(level=1, module=str() as target):
                # All checked modules are direct children of ishiban.
                modules.add(f"ishiban.{target}")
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
    violations = _forbidden_imports(_module_source(module), module)
    assert not violations, f"{module} imports forbidden dependencies: {violations}"


_IMPORT_EXAMPLES = [
    ("import typing, falcon as web", "falcon"),
    ("def load():\n    from ishiban.storage import Store", "ishiban.storage"),
    ("from .lody import read_catalogue", "ishiban.lody"),
    ("from ishiban import commands", "ishiban.commands"),
    ("from . import storage as db", "ishiban.storage"),
    ("from .storage import Store", "ishiban.storage"),
]


@pytest.mark.parametrize(("source", "forbidden"), _IMPORT_EXAMPLES)
def test_detect_adapter_imports(source: str, forbidden: str) -> None:
    """Demonstrate that aliasing or deferring an import cannot hide it."""
    assert _forbidden_imports(source, "workflow") == {forbidden}, (
        f"Expected to reject {source!r}"
    )


@st.composite
def _adapter_imports(draw: st.DrawFn) -> tuple[str, str]:
    """Generate one forbidden dependency and the syntax that names it.

    Returns
    -------
    tuple[str, str]
        For example, an aliased import inside a class and its original target.
    """
    name = draw(st.sampled_from(["storage", "lody", "commands", "api"]))
    external = draw(st.sampled_from(["falcon", "fastapi", "sqlalchemy.orm"]))
    level = draw(st.integers(min_value=1, max_value=3))
    relative = "." * level + name
    local = f"ishiban.{name}"
    statement, target = draw(
        st.sampled_from([
            (f"import {external}", external),
            (f"from {external} import Client", external),
            (f"import {local}", local),
            (f"from ishiban import {name}", local),
            (f"from . import {name}", local),
            (f"from {relative} import Client", local if level == 1 else relative),
        ])
    )
    alias = draw(st.sampled_from(["", " as adapter", " as domain"]))
    scope = draw(
        st.sampled_from([
            "",
            "def load():\n    ",
            "class Adapter:\n    ",
            "if TYPE_CHECKING:\n    ",
        ])
    )
    return f"{scope}{statement}{alias}", target


@pytest.mark.parametrize("module", sorted(_ALLOWED))
@given(cases=st.lists(_adapter_imports(), min_size=1, max_size=6))
@example(cases=_IMPORT_EXAMPLES)
def test_import_syntax_preserves_forbidden_targets(
    module: str,
    cases: list[tuple[str, str]],
) -> None:
    """Every protected module rejects all adapters regardless of local spelling."""
    source = "\n".join(statement for statement, _ in cases)
    expected = {target for _, target in cases}
    assert expected <= _forbidden_imports(source, module), source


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
        "native_probe",
        "activity_resolution",
        "session_read_results",
    ],
)
def test_session_reads_do_not_import_storage(module: str) -> None:
    """Owner reads consume projections through ports even inside type guards."""
    imports = _imported_modules(_module_source(module))
    forbidden = {
        name
        for name in imports
        if name in {"ishiban.storage", "sqlalchemy"}
        or name.startswith(("ishiban.storage.", "sqlalchemy."))
    }
    assert not forbidden, f"{module} imports storage directly: {forbidden}"


def _runtime_source(source: str) -> str:
    """Drop the blocks that only a type checker reads.

    Returns
    -------
    str
        The module as it runs, for ``_imported_modules`` to inspect.
    """

    class DropTypeOnly(ast.NodeTransformer):
        """Replace each type-checking guard with its runtime alternative."""

        def visit_If(self, node: ast.If) -> ast.AST | list[ast.stmt]:
            """Keep only what runs when ``TYPE_CHECKING`` is false.

            Returns
            -------
            ast.AST or list
                The ``else`` branch of a guard, or any other statement whole.
            """
            if ast.unparse(node.test) in {
                "TYPE_CHECKING",
                "typ.TYPE_CHECKING",
                "typing.TYPE_CHECKING",
            }:
                self.generic_visit(node)
                return node.orelse
            return self.generic_visit(node)

    return ast.unparse(DropTypeOnly().visit(ast.parse(source)))


def _roadmap_adapters(source: str) -> set[str]:
    """Find the adapters that roadmap coordination must receive instead.

    Returns
    -------
    set[str]
        The GitHub reads or stored exports named anywhere, and every GitHub
        module imported at run time except the one that defines its errors.
    """
    composed = {
        "ishiban.storage.remote_cache_roadmaps",
        "ishiban.studio_roadmap_reads",
    }
    github = {
        name
        for name in _imported_modules(_runtime_source(source))
        if name.startswith("ishiban.github_")
    }
    return (_imported_modules(source) & composed) | (
        github - {"ishiban.github_app_config"}
    )


@pytest.mark.parametrize("module", ["studio_roadmap", "studio_roadmap_results"])
def test_roadmap_coordination_does_not_import_adapters(module: str) -> None:
    """Roadmap reuse and locking receive GitHub and publications from composition.

    A type-only import of a transport is allowed, because the service passes the
    transport to its ports without calling it.
    """
    adapters = _roadmap_adapters(_module_source(module))
    assert not adapters, f"Compose {adapters} in studio_config."


@pytest.mark.parametrize(
    ("statement", "is_type_only", "expected"),
    [
        ("from ishiban.github_app_transport import A", False, True),
        ("from ishiban.github_app_transport import A", True, False),
        ("from ishiban.github_transport import B", False, True),
        ("from .github_transport import B", False, True),
        ("from .storage.remote_cache_roadmaps import R", True, True),
        ("from ishiban import github_transport", False, True),
        ("from ishiban.github_app_config import E", False, False),
        ("from ishiban.studio_roadmap_reads import R", True, True),
    ],
)
def test_only_types_may_name_a_transport(
    statement: str, *, is_type_only: bool, expected: bool
) -> None:
    """The roadmap rule rejects a transport that the service could call."""
    guard = "typ.TYPE_CHECKING" if is_type_only else "enabled"
    source = f"if {guard}:\n    {statement}"
    assert bool(_roadmap_adapters(source)) is expected, source


@pytest.mark.parametrize(
    "condition",
    ["not typ.TYPE_CHECKING", "OTHER_TYPE_CHECKING", "enabled or typ.TYPE_CHECKING"],
)
def test_runtime_conditions_keep_transport_imports(condition: str) -> None:
    """A condition containing the guard can still run the import."""
    source = f"if {condition}:\n    import ishiban.github_transport"
    assert _roadmap_adapters(source) == {"ishiban.github_transport"}, source


def test_open_pr_catalogue_cannot_import_studio_orchestration() -> None:
    """The catalogue can construct responses without depending on its caller."""
    with (_ROOT / "architecture.toml").open("rb") as policy:
        groups = tomllib.load(policy)["tool"]["hecate"]["groups"]
    allowed = {group["name"]: group["allowed"] for group in groups}
    assert "studio" not in allowed["studio_pr_catalogue"], (
        "The catalogue must not depend on the service that composes it."
    )
