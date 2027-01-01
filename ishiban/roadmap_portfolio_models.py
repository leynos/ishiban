"""Value objects and fixed work bounds for roadmap portfolio evidence."""

import dataclasses as dc
import typing as typ

from ishiban.roadmap_unlocks import MAX_GRAPH_EDGES as MAX_GRAPH_EDGES

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.roadmap_summary import RoadmapVertex

MAX_GRAPH_TASKS = 512
MAX_GRAPH_ITEMS = 8192
MAX_GROUPS = 2048
MAX_GROUP_MEMBERSHIPS = 8192
MAX_ANCHOR_LENGTH = 128
MAX_PROJECT_LENGTH = 256
MAX_EXPORT_VALUES = 16384
MAX_EXPORT_DEPTH = 32


@dc.dataclass(frozen=True, slots=True)
class Anchor:
    """One task or numbered detail in roadmap source order."""

    number: str
    state: str
    owner: str | None = None


@dc.dataclass(frozen=True, slots=True)
class Graph:
    """Retain task dependencies, section membership and numbered detail order."""

    tasks: tuple[RoadmapVertex, ...]
    groups: dict[str, tuple[str, ...]]
    items: tuple[Anchor, ...]


def _json_node_fits(node: object, depth: int, seen: int, pending: int) -> bool:
    """Check one JSON container against the shared traversal bounds.

    Returns
    -------
    bool
        Whether the node fits size and depth limits. Depth 33 fails.
    """
    if seen > MAX_EXPORT_VALUES or depth > MAX_EXPORT_DEPTH:
        return False
    size = len(node) if isinstance(node, dict | list) else 0
    return seen + pending + size <= MAX_EXPORT_VALUES


def json_tree_is_bounded(value: object) -> bool:
    """Limit JSON container size and nesting depth.

    Returns
    -------
    bool
        Whether the tree fits. A scalar value passes.
    """
    pending: list[tuple[object, int]] = [(value, 0)]
    seen = 0
    while pending:
        node, depth = pending.pop()
        seen += 1
        children = _json_children(node)
        if not _json_node_fits(node, depth, seen, len(pending)):
            return False
        pending.extend((child, depth + 1) for child in children)
    return True


def _json_children(value: object) -> cabc.Iterable[object]:
    """Visit only children that can occur in a JSON-shaped export.

    Returns
    -------
    Iterable[object]
        Nested values or an empty iterable for leaves.
    """
    match value:
        case dict():
            return value.values()
        case list():
            return value
        case _:
            return ()


def export_is_bounded(value: object) -> bool:
    """Bound export JSON before converting it to publication dataclasses.

    Returns
    -------
    bool
        Whether the graph fits. An empty ``phases`` list passes.
    """
    if not json_tree_is_bounded(value) or not isinstance(value, dict):
        return False
    phases = _list_field(value, "phases")
    if not isinstance(phases, list) or len(phases) > MAX_GRAPH_TASKS:
        return False
    task_count = 0
    for phase in phases:
        phase_count = _export_phase_task_count(phase)
        if phase_count is None:
            return False
        task_count += phase_count
        if task_count > MAX_GRAPH_TASKS:
            return False
    return True


def _export_phase_task_count(phase: object) -> int | None:
    """Validate phase step arrays and count their task rows.

    Returns
    -------
    int or None
        Task count. An empty phase returns zero.
    """
    steps = _list_field(phase, "steps")
    if steps is None or len(steps) > MAX_GRAPH_ITEMS:
        return None
    counts = tuple(_export_step_task_count(step) for step in steps)
    if any(count is None for count in counts):
        return None
    return sum(typ.cast("tuple[int, ...]", counts))


def _export_step_task_count(step: object) -> int | None:
    """Read the task row count for one export step.

    Returns
    -------
    int or None
        Count, or None when ``tasks`` is absent. An empty list is zero.
    """
    tasks = _list_field(step, "tasks")
    return len(tasks) if tasks is not None else None


def _list_field(value: object, name: str) -> list[object] | None:
    """Read one array field from a JSON object without coercion.

    Returns
    -------
    list[object] or None
        The list field or None when the object or field is not an array.
    """
    if not isinstance(value, dict):
        return None
    field = value.get(name)
    return typ.cast("list[object]", field) if isinstance(field, list) else None
