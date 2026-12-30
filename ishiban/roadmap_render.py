"""Render portable Markdown prompts from plain data and a restricted Jinja grammar.

``roadmap_context`` supplies task or step facts, ``roadmap_documents`` splits the
YAML header from the body and ``roadmap_profile`` merges the settings.
``roadmap_prompt_api`` previews with ``render``, and ``roadmap_bank`` checks a
template with ``validate_template`` before saving it. Every operation that can
grow text checks its size first, so a small template cannot exhaust memory.
"""

import contextlib
import re
import typing as typ

import msgspec
from jinja2 import StrictUndefined, meta, nodes
from jinja2.filters import do_default
from jinja2.sandbox import ImmutableSandboxedEnvironment
from jinja2.visitor import NodeTransformer

from ishiban.roadmap_context import (
    Step,
    Task,
    facts,
    operator_branch,
    slugify,
    step_facts,
)
from ishiban.roadmap_documents import options, split_document
from ishiban.roadmap_profile import effective_settings, problem

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from jinja2 import Template

_MAX_SOURCE = 65536
_OXFORD_MIN = 3
_LIMIT = 131072
_MAX_FIELDS = 256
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
    task: Task | None = None
    step: Step | None = None
    template: str = ""
    branch: str = ""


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


def _shell_quote(value: object) -> str:
    """Quote a value for a POSIX shell, limiting expansion before allocating.

    Returns
    -------
    str
        One shell word that restores the exact text.
    """
    text = str(value)
    # Each apostrophe gains three characters, so a chain of filters would
    # otherwise grow exponentially before the prompt limit applies.
    if len(text) + 3 * text.count("'") + 2 > _LIMIT:
        problem("Shell-quoted text is too long.")
    return "'" + text.replace("'", "'\\''") + "'"


def _concat(*values: object) -> str:
    """Join values as text, stopping before the result outgrows a prompt.

    The limit counts characters and applies in conditions too. A finished prompt
    is measured in UTF-8 bytes, so one that fits never contains a refused join.

    Returns
    -------
    str
        The values in order, for example ``"Plan 2"`` for ``"Plan "`` and 2.
    """
    parts = []
    size = 0
    for value in values:
        text = str(value)
        size += len(text)
        if size > _LIMIT:
            problem("Concatenated text is too long.")
        parts.append(text)
    return "".join(parts)


class _BoundConcatenation(NodeTransformer):
    """Replace Jinja's ``~``, which joins every operand before any size check."""

    def visit(self, node: nodes.Node) -> nodes.Node:
        """Rewrite ``a ~ b`` as ``_concat`` filter calls, innermost first.

        Returns
        -------
        nodes.Node
            The same node, or a call that templates cannot name themselves.
        """
        self.generic_visit(node)
        if not isinstance(node, nodes.Concat):
            return node
        return self._join(node, node.nodes)

    def _join(self, node: nodes.Concat, operands: list[nodes.Expr]) -> nodes.Expr:
        """Join halves in turn, so each check precedes the next evaluation.

        A left-to-right chain would nest once per operand, and Python refuses
        to compile more than 200 nested calls. Halving nests only
        logarithmically, and an oversized half still stops the rest.

        Returns
        -------
        jinja2.nodes.Expr
            The only operand, or a call with two operands.
        """
        if len(operands) == 1:
            return operands[0]
        middle = len(operands) // 2
        return nodes.Filter(
            self._join(node, operands[:middle]),
            _CONCAT,
            [self._join(node, operands[middle:])],
            [],
            None,
            None,
            lineno=node.lineno,
            environment=node.environment,
        )


# ``_validate`` runs first and refuses this name, because it is not in _FILTERS.
_CONCAT = "_concat"
_FILTERS: dict[str, cabc.Callable[..., object]] = {
    "default": do_default,
    "prefix": _each,
    "suffix": lambda v, p: _each(v, suffix=p),
    "code": lambda v: _each(v, "`", "`"),
    "sentence_join": _join,
    "shq": _shell_quote,
    "slugify": lambda v: slugify(str(v)),
}


def _environment() -> ImmutableSandboxedEnvironment:
    """Expose the six vault filters and default without a loader or globals.

    Returns
    -------
    ImmutableSandboxedEnvironment
        A fresh renderer without shared variables.
    """
    # Constant folding retries every filter below each one, so a chain of 190
    # took over a second to compile. It never changes the rendered text.
    env = ImmutableSandboxedEnvironment(
        autoescape=False, undefined=StrictUndefined, optimized=False
    )
    env.globals.clear()
    env.filters.clear()
    env.filters.update(_FILTERS, **{_CONCAT: _concat})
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
    """Allow known filters, with variable fallbacks only for default.

    Jinja reports an unknown filter inside a condition only when that branch
    runs, which is too late for a saved template.
    """
    if node.name not in _FILTERS:
        problem("Use one of the documented template filters.")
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
    with _explains_nesting():
        tree = env.parse(body)
        _validate(tree)
        _BoundConcatenation().visit(tree)
    return defaults, tree, env


@contextlib.contextmanager
def _explains_nesting() -> cabc.Iterator[None]:
    """Refuse a template that Jinja or Python cannot process for its depth.

    Jinja recurses into each nested expression or block. Python also limits
    nested calls to 200, and each filter in a chain adds one. For example, 400
    chained filters are refused and do not fail the request.

    Yields
    ------
    None
        Control while one compilation stage runs.
    """
    try:
        yield
    except RecursionError, SyntaxError:
        problem("The template nests too deeply. Use fewer chained filters or blocks.")


def _load(env: ImmutableSandboxedEnvironment, tree: nodes.Template) -> Template:
    """Compile a checked tree to Python.

    Returns
    -------
    jinja2.Template
        The template, ready to generate text.
    """
    with _explains_nesting():
        return env.from_string(tree)


def validate_template(source: str) -> None:
    """Check a template before saving, including unknown filter names."""
    _, tree, env = _compile(source)
    _load(env, tree)


def _target(
    repo: str, request: Preview, tree: nodes.Template
) -> tuple[str, dict[str, object]]:
    """Choose exactly one source target and reject free task facts in step mode.

    Returns
    -------
    tuple[str, dict[str, object]]
        Source path and immutable target facts for the renderer.
    """
    if (request.task is None) == (request.step is None):
        problem("Select exactly one roadmap task or step.")
    if request.task is not None:
        return request.task.path, facts(repo, request.task)
    if request.step is None:
        problem("Select exactly one roadmap task or step.")
    if "task" in meta.find_undeclared_variables(tree):
        problem(
            "This is a task template. Choose a step template or edit it for step facts."
        )
    return request.step.path, step_facts(repo, request.step)


def render(repo: str, request: Preview) -> dict[str, object]:
    """Render a task or step with template defaults, then project settings, then facts.

    Returns
    -------
    dict
        The same branch used in the prompt and the command preview.
    """
    defaults, tree, env = _compile(request.source)
    source_path, target_facts = _target(repo, request, tree)
    config = effective_settings(defaults, options(request.options), request.references)
    config["template"] = request.template
    config.setdefault("roadmap_path", source_path)
    name = config.get("project_name") or repo.partition("/")[2]
    config.update(
        project_name=name,
        project={**config, "name": name, "path": f"projects/{repo}.proj.md"},
    )
    config.update(target_facts)
    if request.branch:
        config["branch"] = operator_branch(request.branch)
    for loop in tree.find_all(nodes.For):
        if isinstance(loop.iter, nodes.Name):
            values = config.get(loop.iter.name)
            if not isinstance(values, list) or len(values) > _MAX_FIELDS:
                problem("Loops need a named list of at most 256 items.")
    prompt = _bounded(_load(env, tree).generate(config))
    return {"prompt": prompt, "branch": config["branch"]}


def _check_size(size: int) -> None:
    """Refuse a prompt of more bytes than the limit."""
    if size > _LIMIT:
        problem("Rendered prompt exceeds 128 KiB.")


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
        _check_size(size)
        parts.append(piece)
    prompt = re.sub(r"\n{3,}", "\n\n", "".join(parts)).strip()
    if not prompt:
        problem("The template produced an empty prompt.")
    prompt += "\n"
    # Counting again includes the final newline, which the template did not write.
    _check_size(len(prompt.encode("utf-8")))
    return prompt
