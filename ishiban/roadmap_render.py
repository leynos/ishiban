"""Render portable Markdown prompts from plain data and a restricted Jinja grammar."""

import re
import typing as typ

import msgspec
import yaml
from jinja2 import StrictUndefined, nodes
from jinja2.filters import do_default
from jinja2.sandbox import ImmutableSandboxedEnvironment

from ishiban.roadmap_context import Task, facts, slugify

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_MAX_YAML = 32768
_MAX_SOURCE = 65536
_OXFORD_MIN = 3
_LIMIT = 131072
_MAX_FIELDS = 256
_MAX_BRANCH = 200
_BRANCH = re.compile(r"[^\s\x00-\x1f\x7f~^:?*\[\\]+")
_ALLOWED = (
    nodes.Template,
    nodes.Output,
    nodes.TemplateData,
    nodes.Const,
    nodes.Name,
    nodes.Getattr,
    nodes.If,
    nodes.For,
    nodes.Filter,
    nodes.Concat,
    nodes.Or,
    nodes.And,
    nodes.Not,
    nodes.Compare,
    nodes.Operand,
    nodes.Test,
    nodes.Getitem,
)


class Preview(msgspec.Struct, forbid_unknown_fields=True):
    """Editable template and project settings, with selected source facts."""

    source: str
    options: str
    references: list[str] | None
    task: Task
    template: str = ""
    branch: str = ""


def problem(message: str) -> typ.Never:
    """Reject an unsupported option, for example an alias.

    Raises
    ------
    ValueError
        With an operator-facing explanation.
    """
    raise ValueError(message)


def options(text: str) -> dict[str, object]:
    """Accept simple YAML settings, for example 'skills: [rust-router]'.

    Returns
    -------
    dict
        Scalars and lists of strings, with nested defaults flattened.
    """
    if len(text.encode()) > _MAX_YAML or any(
        isinstance(t, yaml.tokens.AliasToken) for t in yaml.scan(text)
    ):
        problem("Keep YAML under 32 KiB and omit aliases.")
    raw = yaml.safe_load(text)
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        problem("Use a YAML mapping for defaults.")
    defaults = raw.pop("defaults", {})
    if not isinstance(defaults, dict):
        problem("Expected a mapping under defaults.")
    merged = {**defaults, **raw}
    _validate_fields(merged)
    return merged


def _validate_fields(merged: dict[str, object]) -> None:
    """Only flat data is available to templates."""
    for key, value in merged.items():
        if not isinstance(key, str) or not key.isidentifier():
            problem("Use variable names as option keys.")
        if isinstance(value, list) and all(isinstance(i, str) for i in value):
            continue
        if not isinstance(value, str | int | float | bool | type(None)):
            problem("Options must be scalars or lists of strings.")


def split_document(source: str) -> tuple[dict[str, object], str]:
    """Separate optional YAML from Markdown, preserving the profile body.

    Returns
    -------
    tuple
        Settings and the remaining Markdown.
    """
    text = source.replace("\r\n", "\n")
    if not text.startswith("---\n"):
        return {}, text
    end = re.search(r"(?m)^---[ \t]*(?:\n|$)", text[4:])
    if not end:
        problem("Close the YAML header with --- on its own line.")
    return options(text[4 : 4 + end.start()]), text[4 + end.end() :]


def _each(value: object, prefix: str = "", suffix: str = "") -> str | list[str]:
    """Format a scalar or a list, limiting expansion before allocating.

    Returns
    -------
    str or list
        Values with the requested affixes.
    """
    items = value if isinstance(value, list) else [value]
    if sum(len(str(x)) + len(prefix) + len(suffix) for x in items) > _LIMIT:
        problem("Filter output is too long.")
    parts = [f"{prefix}{x}{suffix}" for x in items]
    return parts if isinstance(value, list) else parts[0]


def _join(value: object, conjunction: str = "and") -> str:
    """Join lists with an Oxford comma for three or more members.

    Returns
    -------
    str
        A readable enumeration.
    """
    items = list(map(str, value)) if isinstance(value, list) else [str(value)]
    if sum(map(len, items)) + len(conjunction) > _LIMIT:
        problem("Joined text is too long.")
    if len(items) < _OXFORD_MIN:
        return f" {conjunction} ".join(items)
    return f"{', '.join(items[:-1])}, {conjunction} {items[-1]}"


def _environment() -> ImmutableSandboxedEnvironment:
    """Expose the six vault filters and default without a loader or globals.

    Returns
    -------
    ImmutableSandboxedEnvironment
        A fresh renderer without shared variables.
    """
    env = ImmutableSandboxedEnvironment(autoescape=False, undefined=StrictUndefined)
    env.globals.clear()
    env.filters.clear()
    env.filters.update({
        "default": do_default,
        "prefix": _each,
        "suffix": lambda v, p: _each(v, suffix=p),
        "code": lambda v: _each(v, "`", "`"),
        "sentence_join": _join,
        "shq": lambda v: "'" + str(v).replace("'", "'\\''") + "'",
        "slugify": lambda v: slugify(str(v)),
    })
    return env


def _validate(tree: nodes.Template) -> None:
    """Permit interpolation, conditions and single-level loops over lists."""
    for node in tree.find_all(nodes.Node):
        if not isinstance(node, _ALLOWED):
            problem("Use values, filters, conditions and list loops only.")
        if isinstance(node, nodes.For):
            _validate_loop(node)
        if isinstance(node, nodes.Filter):
            _validate_filter(node)
        if isinstance(node, nodes.Test):
            _validate_test(node)


def _validate_loop(node: nodes.For) -> None:
    """Keep iteration limited to a named list and one non-recursive level."""
    if node.recursive or node.find(nodes.For):
        problem("Use one loop level.")
    if not isinstance(node.iter, nodes.Name):
        problem("Iterate over a named list.")


def _validate_test(node: nodes.Test) -> None:
    """Allow only the defined and none predicates in rendered templates."""
    if node.name not in {"defined", "none"}:
        problem("Only defined and none tests are supported.")


def _validate_filter(node: nodes.Filter) -> None:
    """Allow variable fallbacks only for default."""
    if node.name != "default" and any(
        not isinstance(v, nodes.Const) for v in node.args
    ):
        problem("Use literal filter arguments.")


def _compile(
    source: str,
) -> tuple[dict[str, object], nodes.Template, ImmutableSandboxedEnvironment]:
    """Match the plugin's whitespace handling for standalone block tags.

    Returns
    -------
    tuple
        Defaults, validated syntax and renderer.
    """
    defaults, body = split_document(source)
    if not body.strip() or len(source.encode()) > _MAX_SOURCE:
        problem("Supply a non-empty template up to 64 KiB.")
    body = re.sub(
        r"(?m)^[ \t]*(\{%(?:(?!%\}).)*%\}|\{#(?:(?!#\}).)*#\})[ \t]*\n", r"\1", body
    )
    env = _environment()
    tree = env.parse(body)
    _validate(tree)
    return defaults, tree, env


def validate_template(source: str) -> None:
    """Check a template before saving, including unknown filter names."""
    _, tree, env = _compile(source)
    env.from_string(tree)


def references(value: object) -> list[str]:
    """Deduplicate document references while preserving their order.

    Returns
    -------
    list
        Non-empty paths, for example 'docs/design.md'.
    """
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        problem("Expected references to be a list of document names.")
    items = msgspec.convert(value, type=list[str])
    return list(dict.fromkeys(v.strip() for v in items if v.strip()))


def render(repo: str, request: Preview) -> dict[str, object]:
    """Render a task with template defaults, then project settings, then facts.

    Returns
    -------
    dict
        The same branch used in the prompt and the command preview.
    """
    defaults, tree, env = _compile(request.source)
    settings = dict.fromkeys(
        (
            "skills",
            "gates",
            "project_focus",
            "test_profile",
            "project_type",
            "research_skill",
            "lody_owner",
            "formal_verification",
        ),
        "",
    )
    config: dict[str, object] = {**settings, **defaults, **options(request.options)}
    docs = (
        request.references
        if request.references is not None
        else config.get("references", [])
    )
    config["references"] = references(docs)
    config["template"] = request.template
    config.setdefault("roadmap_path", request.task.path)
    name = config.get("project_name") or repo.partition("/")[2]
    config.update(
        project_name=name,
        project={**config, "name": name, "path": f"projects/{repo}.proj.md"},
    )
    config.update(facts(repo, request.task))
    if request.branch:
        config["branch"] = _operator_branch(request.branch)
    for loop in tree.find_all(nodes.For):
        if isinstance(loop.iter, nodes.Name):
            values = config.get(loop.iter.name)
            if not isinstance(values, list) or len(values) > _MAX_FIELDS:
                problem("Loops need a named list of at most 256 items.")
    prompt = _bounded(env.from_string(tree).generate(config))
    return {"prompt": prompt, "branch": config["branch"]}


def _operator_branch(name: str) -> str:
    """Accept a typed branch that Git and a prompt line can both hold.

    Returns
    -------
    str
        The unchanged name, for example ``"feature/2-2-1"``.
    """
    if len(name) > _MAX_BRANCH or not _BRANCH.fullmatch(name):
        problem("Use a branch name of up to 200 characters without spaces.")
    return name


def _bounded(pieces: cabc.Iterable[str]) -> str:
    """Stop collecting at the rendered output limit.

    Returns
    -------
    str
        Normalized prompt with one trailing newline.
    """
    parts = []
    size = 0
    for piece in pieces:
        size += len(piece.encode("utf-8"))
        if size > _LIMIT:
            problem("Rendered prompt exceeds 128 KiB.")
        parts.append(piece)
    prompt = re.sub(r"\n{3,}", "\n\n", "".join(parts)).strip()
    if not prompt:
        problem("The template produced an empty prompt.")
    return prompt + "\n"
