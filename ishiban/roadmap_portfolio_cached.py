"""Validate cached dependency graphs from the linked repository picker."""

import typing as typ

from ishiban.roadmap_portfolio_models import (
    MAX_ANCHOR_LENGTH,
    MAX_GRAPH_EDGES,
    MAX_GRAPH_TASKS,
    MAX_GROUP_MEMBERSHIPS,
    MAX_GROUPS,
    MAX_PROJECT_LENGTH,
    Anchor,
    Graph,
)
from ishiban.roadmap_summary import ExternalSelector, RoadmapVertex


def graph_from_payload(value: object) -> Graph | None:
    """Build a bounded graph from cached linked-repository evidence.

    Returns
    -------
    Graph or None
        Parsed graph. Malformed ``groups`` returns None.
    """
    collections = _payload_collections(value)
    if collections is None:
        return None
    raw_groups, raw_tasks = collections
    if not _payload_collections_are_bounded(raw_groups, raw_tasks):
        return None
    tasks = _payload_tasks(raw_tasks)
    if tasks is None:
        return None
    groups = _payload_groups(raw_groups, frozenset(task.number for task in tasks))
    if groups is None:
        return None
    items = tuple(Anchor(task.number, task.state) for task in tasks)
    return Graph(tasks, groups, items)


def _payload_collections_are_bounded(
    groups: dict[object, object], tasks: list[object]
) -> bool:
    """Check cache graph cardinalities before decoding rows.

    Returns
    -------
    bool
        Whether both counts fit limits. Two tasks pass at limit two.
    """
    if len(groups) > MAX_GROUPS or len(tasks) > MAX_GRAPH_TASKS:
        return False
    return sum(_edge_count(row) for row in tasks) <= MAX_GRAPH_EDGES


def _edge_count(row: object) -> int:
    """Count cached selectors without traversing either dependency list.

    Returns
    -------
    int
        The combined length or an over-budget count for a malformed row.
    """
    if not isinstance(row, dict):
        return MAX_GRAPH_EDGES + 1
    local, external = row.get("requires"), row.get("external_requires")
    if not isinstance(local, list) or not isinstance(external, list):
        return MAX_GRAPH_EDGES + 1
    return len(local) + len(external)


def _payload_collections(
    value: object,
) -> tuple[dict[object, object], list[object]] | None:
    """Read task and group containers from one cached graph frame.

    Returns
    -------
    tuple or None
        Group and task rows. Absent ``tasks`` returns None.
    """
    if not isinstance(value, dict):
        return None
    raw_groups, raw_tasks = value.get("groups"), value.get("tasks")
    if not isinstance(raw_groups, dict) or not isinstance(raw_tasks, list):
        return None
    return (
        typ.cast("dict[object, object]", raw_groups),
        typ.cast("list[object]", raw_tasks),
    )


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
    return tasks if _task_numbers_are_unique(tasks) else None


def _task_numbers_are_unique(tasks: tuple[RoadmapVertex, ...]) -> bool:
    """Reject duplicate identities before a cache graph is exposed.

    Returns
    -------
    bool
        Whether task numbers are unique. Duplicate ``1`` rows fail.

    """
    return len({task.number for task in tasks}) == len(tasks)


def _payload_task(value: object) -> RoadmapVertex | None:
    """Decode one cached row when local and external dependencies are shaped.

    Returns
    -------
    RoadmapVertex or None
        Parsed vertex, or None when any field is invalid.
    """
    fields = _payload_task_fields(value)
    if fields is None:
        return None
    number, state, requires, external = fields
    selectors = _payload_selectors(typ.cast("list[object]", external))
    if selectors is None:
        return None
    return RoadmapVertex(
        typ.cast("str", number),
        typ.cast("typ.Literal['open', 'done']", state),
        tuple(typ.cast("list[str]", requires)),
        selectors,
    )


def _payload_selectors(rows: list[object]) -> tuple[ExternalSelector, ...] | None:
    """Decode external dependency rows as one all-valid collection.

    Returns
    -------
    tuple[ExternalSelector, ...] or None
        Valid selectors. An empty row list returns an empty tuple.
    """
    selectors = tuple(_selector(item) for item in rows)
    if any(selector is None for selector in selectors):
        return None
    return typ.cast("tuple[ExternalSelector, ...]", selectors)


def _payload_task_fields(
    value: object,
) -> tuple[object, object, object, object] | None:
    """Read one cached row only when all task fields satisfy graph bounds.

    Returns
    -------
    tuple or None
        Four task fields. A row without ``number`` returns None.
    """
    if not isinstance(value, dict):
        return None
    number, state = value.get("number"), value.get("state")
    requires, external = value.get("requires"), value.get("external_requires")
    if not _task_fields_are_bounded(number, state, requires, external):
        return None
    return number, state, requires, external


def _task_fields_are_bounded(
    number: object, state: object, requires: object, external: object
) -> bool:
    """Check all bounds for one cached graph vertex.

    Returns
    -------
    bool
        Whether every identity, dependency and state value is bounded.
    """
    valid_identity = _bounded_anchor(number)
    valid_state = isinstance(state, str) and state in {"open", "done"}
    valid_requires = _anchor_list_is_bounded(requires)
    valid_external = isinstance(external, list) and len(external) <= MAX_GRAPH_EDGES
    return valid_identity and valid_state and valid_requires and valid_external


def _bounded_anchor(value: object) -> typ.TypeGuard[str]:
    """Validate a cached identifier before using it as a graph key.

    Returns
    -------
    bool
        Whether the identifier is text within the anchor limit.
    """
    return isinstance(value, str) and len(value) <= MAX_ANCHOR_LENGTH


def _anchor_list_is_bounded(value: object) -> bool:
    """Check local requirement names without accepting non-string values.

    Returns
    -------
    bool
        Whether every anchor fits the local identifier limit.
    """
    return isinstance(value, list) and all(_bounded_anchor(anchor) for anchor in value)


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
    valid_start = _bounded_anchor(start)
    valid_end = end is None or _bounded_anchor(end)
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
        membership_count = _add_bounded_payload_group(
            groups, typ.cast("str", key), members, membership_count
        )
        if membership_count is None:
            return None
    return groups


def _add_bounded_payload_group(
    groups: dict[str, tuple[str, ...]],
    key: str,
    members: tuple[str, ...],
    membership_count: int,
) -> int | None:
    """Add one group only while the cumulative membership bound holds.

    Returns
    -------
    int or None
        Updated count. An empty group leaves it unchanged.
    """
    membership_count += len(members)
    if membership_count > MAX_GROUP_MEMBERSHIPS:
        return None
    groups[key] = members
    return membership_count


def _valid_members(
    key: object, value: object, known: frozenset[str]
) -> tuple[str, ...] | None:
    """Keep one group when every member names a cached task.

    Returns
    -------
    tuple[str, ...] or None
        Valid group members, or None for malformed or duplicate membership.
    """
    if not _bounded_anchor(key):
        return None
    return _known_members(value, known)


def _known_members(value: object, known: frozenset[str]) -> tuple[str, ...] | None:
    """Validate member identities and reject repeated task references.

    Returns
    -------
    tuple[str, ...] or None
        Unique known members. An empty list returns an empty tuple.
    """
    if not isinstance(value, list) or len(value) > MAX_GRAPH_TASKS:
        return None
    if not all(isinstance(member, str) and member in known for member in value):
        return None
    members = tuple(typ.cast("list[str]", value))
    return members if len(set(members)) == len(members) else None
