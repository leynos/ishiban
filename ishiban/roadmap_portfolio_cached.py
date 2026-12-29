"""Validate cached linked graphs and bound remote roadmap exports."""

import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

from ishiban.roadmap_portfolio_models import (
    MAX_ANCHOR_LENGTH,
    MAX_EXPORT_DEPTH,
    MAX_EXPORT_VALUES,
    MAX_GRAPH_EDGES,
    MAX_GRAPH_ITEMS,
    MAX_GRAPH_TASKS,
    MAX_GROUP_MEMBERSHIPS,
    MAX_GROUPS,
    MAX_PROJECT_LENGTH,
    Anchor,
    Graph,
)
from ishiban.roadmap_portfolio_publication import _too_many_edges
from ishiban.roadmap_summary import ExternalSelector, RoadmapVertex


def export_is_bounded(value: object) -> bool:
    """Bound one JSON export before converting it to publication dataclasses.

    Returns
    -------
    bool
        Whether its nested values and top-level tasks fit the graph limits.
    """
    if not _json_tree_is_bounded(value) or not isinstance(value, dict):
        return False
    phases = value.get("phases")
    if not isinstance(phases, list) or len(phases) > MAX_GRAPH_TASKS:
        return False
    task_count = 0
    for phase in phases:
        steps = _list_field(phase, "steps")
        if steps is None or len(steps) > MAX_GRAPH_ITEMS:
            return False
        for step in steps:
            tasks = _list_field(step, "tasks")
            if tasks is None:
                return False
            task_count += len(tasks)
            if task_count > MAX_GRAPH_TASKS:
                return False
    return True


def graph_from_payload(value: object) -> Graph | None:
    """Validate a cached graph from the linked repository service.

    Returns
    -------
    Graph or None
        A bounded graph for visible cached evidence, or None for malformed data.
    """
    if not isinstance(value, dict):
        return None
    raw_groups, raw_tasks = value.get("groups"), value.get("tasks")
    if not isinstance(raw_groups, dict) or not isinstance(raw_tasks, list):
        return None
    if len(raw_groups) > MAX_GROUPS or len(raw_tasks) > MAX_GRAPH_TASKS:
        return None
    groups_input = typ.cast("dict[object, object]", raw_groups)
    tasks = _payload_tasks(typ.cast("list[object]", raw_tasks))
    if tasks is None or _too_many_edges(tasks):
        return None
    groups = _payload_groups(groups_input, frozenset(task.number for task in tasks))
    if groups is None:
        return None
    items = tuple(Anchor(task.number, task.state) for task in tasks)
    return Graph(tasks, groups, items)


def _json_tree_is_bounded(value: object) -> bool:
    """Limit JSON container size, string length and nesting depth.

    Returns
    -------
    bool
        Whether the tree fits the input limits.
    """
    pending: list[tuple[object, int]] = [(value, 0)]
    seen = 0
    while pending:
        node, depth = pending.pop()
        seen += 1
        if seen > MAX_EXPORT_VALUES or depth > MAX_EXPORT_DEPTH:
            return False
        children = _json_children(node)
        size = len(node) if isinstance(node, dict | list) else 0
        if seen + len(pending) + size > MAX_EXPORT_VALUES:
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


def _payload_tasks(raw: list[object]) -> tuple[RoadmapVertex, ...] | None:
    """Decode cached task rows or reject their evidence as a whole.

    Returns
    -------
    tuple[RoadmapVertex, ...] or None
        Unique parsed vertices, or None for invalid rows.
    """
    parsed = tuple(_payload_task(row) for row in raw)
    if any(task is None for task in parsed):
        return None
    tasks = typ.cast("tuple[RoadmapVertex, ...]", parsed)
    return tasks if len({task.number for task in tasks}) == len(tasks) else None


def _payload_task(value: object) -> RoadmapVertex | None:
    """Decode one cached row when local and external dependencies are shaped.

    Returns
    -------
    RoadmapVertex or None
        Parsed vertex, or None when any field is invalid.
    """
    if not isinstance(value, dict):
        return None
    number, state = value.get("number"), value.get("state")
    requires, external = value.get("requires"), value.get("external_requires")
    if not _task_fields_are_bounded(number, state, requires, external):
        return None
    external_rows = typ.cast("list[object]", external)
    selectors = tuple(_selector(item) for item in external_rows)
    if any(selector is None for selector in selectors):
        return None
    return RoadmapVertex(
        typ.cast("str", number),
        typ.cast("typ.Literal['open', 'done']", state),
        tuple(typ.cast("list[str]", requires)),
        typ.cast("tuple[ExternalSelector, ...]", selectors),
    )


def _task_fields_are_bounded(
    number: object, state: object, requires: object, external: object
) -> bool:
    """Check all bounds for one cached graph vertex.

    Returns
    -------
    bool
        Whether every identity, dependency and state value is bounded.
    """
    valid_identity = isinstance(number, str) and len(number) <= MAX_ANCHOR_LENGTH
    valid_state = isinstance(state, str) and state in {"open", "done"}
    valid_requires = _anchor_list_is_bounded(requires)
    valid_external = isinstance(external, list) and len(external) <= MAX_GRAPH_EDGES
    return valid_identity and valid_state and valid_requires and valid_external


def _anchor_list_is_bounded(value: object) -> bool:
    """Check local requirement names without accepting non-string values.

    Returns
    -------
    bool
        Whether every anchor fits the local identifier limit.
    """
    return isinstance(value, list) and all(
        isinstance(anchor, str) and len(anchor) <= MAX_ANCHOR_LENGTH for anchor in value
    )


def _selector(value: object) -> ExternalSelector | None:
    """Keep only a bounded project-qualified external selector.

    Returns
    -------
    ExternalSelector or None
        The selector, or None when one field is absent or oversized.
    """
    if not isinstance(value, dict):
        return None
    project, start, end = value.get("project"), value.get("start"), value.get("end")
    if not _selector_fields_are_bounded(project, start, end):
        return None
    return ExternalSelector(
        typ.cast("str", project),
        typ.cast("str", start),
        typ.cast("str | None", end),
    )


def _selector_fields_are_bounded(project: object, start: object, end: object) -> bool:
    """Require selector names and anchors to fit their comparison bounds.

    Returns
    -------
    bool
        Whether all selector values fit their comparison limits.
    """
    valid_project = isinstance(project, str) and 0 < len(project) <= MAX_PROJECT_LENGTH
    valid_start = isinstance(start, str) and len(start) <= MAX_ANCHOR_LENGTH
    valid_end = end is None or (isinstance(end, str) and len(end) <= MAX_ANCHOR_LENGTH)
    return valid_project and valid_start and valid_end


def _payload_groups(
    raw: dict[object, object], known: frozenset[str]
) -> dict[str, tuple[str, ...]] | None:
    """Validate cached group membership and its aggregate size.

    Returns
    -------
    dict[str, tuple[str, ...]] or None
        Valid groups, or None when membership is malformed or oversized.
    """
    groups: dict[str, tuple[str, ...]] = {}
    membership_count = 0
    for key, value in raw.items():
        members = _valid_members(key, value, known)
        if members is None:
            return None
        membership_count += len(members)
        if membership_count > MAX_GROUP_MEMBERSHIPS:
            return None
        groups[typ.cast("str", key)] = members
    return groups


def _valid_members(
    key: object, value: object, known: frozenset[str]
) -> tuple[str, ...] | None:
    """Keep one group when every member names a cached task.

    Returns
    -------
    tuple[str, ...] or None
        Valid group members, or None for malformed or duplicate membership.
    """
    if not isinstance(key, str) or len(key) > MAX_ANCHOR_LENGTH:
        return None
    if not isinstance(value, list) or len(value) > MAX_GRAPH_TASKS:
        return None
    if not all(isinstance(member, str) and member in known for member in value):
        return None
    members = tuple(typ.cast("list[str]", value))
    return members if len(set(members)) == len(members) else None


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
