"""Resolve local and external requirements over bounded portfolio graphs."""

import re
import typing as typ

from ishiban.roadmap_portfolio_cached import graph_from_payload
from ishiban.roadmap_portfolio_models import Anchor, Graph, export_is_bounded
from ishiban.roadmap_portfolio_publication import graph_from_publication

if typ.TYPE_CHECKING:
    from ishiban.roadmap_summary import RoadmapVertex

__all__ = [
    "Anchor",
    "Graph",
    "binding",
    "export_is_bounded",
    "graph_from_payload",
    "graph_from_publication",
    "local_waiting",
    "open_range",
]


def local_waiting(graph: Graph, required: tuple[str, ...]) -> tuple[set[str], bool]:
    """Expand unresolved local group requirements into open task identities.

    Returns
    -------
    tuple[set[str], bool]
        Open members and whether a requirement lacks graph evidence.
    """
    by_number = {task.number: task for task in graph.tasks}
    waiting: set[str] = set()
    is_unverified = False
    for anchor in required:
        local, missing = _local_requirement(anchor, graph.groups, by_number)
        waiting.update(local)
        is_unverified |= missing
    return waiting, is_unverified


def _local_requirement(
    anchor: str,
    groups: dict[str, tuple[str, ...]],
    by_number: dict[str, RoadmapVertex],
) -> tuple[set[str], bool]:
    """Collect open members and report whether any member lacks evidence.

    Returns
    -------
    tuple[set[str], bool]
        Qualified open task numbers and a missing-evidence flag.
    """
    members = groups.get(anchor)
    if not members:
        return set(), True
    waiting: set[str] = set()
    is_unverified = False
    for number in members:
        task = by_number.get(number)
        is_unverified |= task is None
        if task is not None and task.state == "open":
            waiting.add(number)
    return waiting, is_unverified


def binding(project: str, repository: str, options: tuple[str, ...]) -> str | None:
    """Resolve a selector only when exactly one linked repository matches.

    Returns
    -------
    str or None
        The unique linked repository, or None for missing or ambiguous evidence.
    """
    wanted = _normal(project)
    matches = tuple(
        name
        for name in options
        if name != repository and _normal(name.rsplit("/", 1)[-1]) == wanted
    )
    return matches[0] if len(matches) == 1 else None


def open_range(graph: Graph, start: str, end: str | None) -> tuple[str, ...] | None:
    """Resolve an inclusive task or detail range in original source order.

    Returns
    -------
    tuple or None
        Open task and detail IDs, or None when an endpoint is not established.
    """
    left = _position(graph, start, first=True)
    right = _position(graph, end or start, first=False)
    if left is None or right is None:
        return None
    if right < left:
        return None
    return _open_range_items(graph.items[left : right + 1])


def _open_range_items(span: tuple[Anchor, ...]) -> tuple[str, ...]:
    """Keep open tasks and detail endpoints in source order.

    Returns
    -------
    tuple[str, ...]
        Numbered open tasks and detail IDs covered by an inclusive range.
    """
    covered = {item.number for item in span if item.owner is None}
    last_index = len(span) - 1
    return tuple(
        item.number
        for index, item in enumerate(span)
        if _is_open_range_item(item, index, last_index, covered)
    )


def _is_open_range_item(
    item: Anchor, index: int, last_index: int, covered: set[str]
) -> bool:
    """Identify an open task or included detail endpoint.

    Returns
    -------
    bool
        Whether the item belongs in the resolved open range.
    """
    return item.state == "open" and (
        index in {0, last_index} or item.owner not in covered
    )


def _position(graph: Graph, anchor: str, *, first: bool) -> int | None:
    """Find a group boundary before looking for a numbered detail.

    Returns
    -------
    int or None
        The ordered item index or None when the anchor is not present.
    """
    members = graph.groups.get(anchor)
    if members:
        member = members[0] if first else members[-1]
        return next(
            (index for index, item in enumerate(graph.items) if item.number == member),
            None,
        )
    return next(
        (
            index
            for index, item in enumerate(graph.items)
            if item.owner is not None and item.number == anchor
        ),
        None,
    )


def _normal(name: str) -> str:
    """Normalize repository separators the way the GIST picker does.

    Returns
    -------
    str
        Lowercase project name without common separators.
    """
    return re.sub(r"[-_.]", "", name.lower())
