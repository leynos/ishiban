"""Build source-ordered task and detail graphs from roadmap publications."""

import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

from ishiban.roadmap_portfolio_models import (
    MAX_ANCHOR_LENGTH,
    MAX_EXPORT_DEPTH,
    MAX_GRAPH_EDGES,
    MAX_GRAPH_ITEMS,
    MAX_GRAPH_TASKS,
    MAX_GROUPS,
    MAX_PROJECT_LENGTH,
    Anchor,
    Graph,
)
from ishiban.roadmap_summary import (
    ExternalSelector,
    Publication,
    RoadmapNode,
    RoadmapVertex,
    summarize_roadmap,
)


def graph_from_publication(publication: Publication) -> Graph | None:
    """Build dependency facts, groups and detail ranges from one publication.

    Returns
    -------
    Graph or None
        The evidence graph, or None for ambiguous or oversized source data.
    """
    if not _publication_is_bounded(publication):
        return None
    _, summary = summarize_roadmap(publication)
    groups = _publication_groups(publication)
    items = tuple(_publication_items(publication))
    if groups is None or not _anchors_are_unique(summary.tasks, items, groups):
        return None
    return Graph(summary.tasks, groups, items)


def _publication_is_bounded(publication: Publication) -> bool:
    """Bound phases, tasks, details and dependency work before summarizing.

    Returns
    -------
    bool
        Whether graph construction stays within all source limits.
    """
    if len(publication.phases) > MAX_GRAPH_TASKS:
        return False
    counts = _publication_counts(publication)
    if counts is None:
        return False
    tasks, node_count = counts
    if not all(_publication_node_is_bounded(task) for task in tasks):
        return False
    if not _details_are_bounded(tasks, node_count):
        return False
    return not _too_many_edges(tasks)


def _publication_counts(
    publication: Publication,
) -> tuple[tuple[RoadmapNode, ...], int] | None:
    """Collect top-level tasks while applying phase and step limits.

    Returns
    -------
    tuple or None
        Task nodes and base count, or None when the source is oversized.
    """
    tasks: list[RoadmapNode] = []
    node_count = 0
    for phase in publication.phases:
        if (
            _anchor_is_long(phase.number)
            or len(phase.steps) > MAX_GRAPH_ITEMS - node_count
        ):
            return None
        node_count += len(phase.steps)
        for step in phase.steps:
            if _anchor_is_long(step.number):
                return None
            if len(step.tasks) > MAX_GRAPH_TASKS - len(tasks):
                return None
            tasks.extend(step.tasks)
            node_count += len(step.tasks)
            if node_count > MAX_GRAPH_ITEMS:
                return None
    return tuple(tasks), node_count


def _details_are_bounded(tasks: tuple[RoadmapNode, ...], base_nodes: int) -> bool:
    """Limit detail depth and total items using an explicit traversal stack.

    Returns
    -------
    bool
        Whether nested details fit the item and depth limits.
    """
    stack: list[tuple[RoadmapNode, int]] = []
    for task in tasks:
        if base_nodes + len(stack) + len(task.details) > MAX_GRAPH_ITEMS:
            return False
        stack.extend((detail, 1) for detail in task.details)
    node_count = base_nodes
    while stack:
        detail, depth = stack.pop()
        node_count += 1
        if depth > MAX_EXPORT_DEPTH or node_count > MAX_GRAPH_ITEMS:
            return False
        if not _publication_node_is_bounded(detail):
            return False
        if node_count + len(stack) + len(detail.details) > MAX_GRAPH_ITEMS:
            return False
        stack.extend((child, depth + 1) for child in detail.details)
    return True


def _publication_node_is_bounded(node: RoadmapNode) -> bool:
    """Bound one publication task's identifiers and selectors.

    Returns
    -------
    bool
        Whether all task requirements and anchors fit their fixed limits.
    """
    if _anchor_is_long(node.number):
        return False
    if not all(not _anchor_is_long(anchor) for anchor in node.requires):
        return False
    return all(
        _publication_selector_is_bounded(item) for item in node.external_requires
    )


def _publication_selector_is_bounded(selector: ExternalSelector) -> bool:
    """Bound one selector before it is matched or ranged.

    Returns
    -------
    bool
        Whether project and range names fit their comparison limits.
    """
    project = 0 < len(selector.project) <= MAX_PROJECT_LENGTH
    start = len(selector.start) <= MAX_ANCHOR_LENGTH
    end = selector.end is None or len(selector.end) <= MAX_ANCHOR_LENGTH
    return project and start and end


def _anchor_is_long(value: str | None) -> bool:
    """Check an optional anchor against the shared output limit.

    Returns
    -------
    bool
        Whether the anchor exceeds the limit.
    """
    return value is not None and len(value) > MAX_ANCHOR_LENGTH


def _too_many_edges(tasks: cabc.Iterable[RoadmapVertex | RoadmapNode]) -> bool:
    """Reject graphs whose dependency selector count exceeds its fixed limit.

    Returns
    -------
    bool
        Whether the aggregate number of dependencies is too large.
    """
    edge_count = 0
    for task in tasks:
        edge_count += len(task.requires) + len(task.external_requires)
        if edge_count > MAX_GRAPH_EDGES:
            return True
    return False


def _publication_groups(publication: Publication) -> dict[str, tuple[str, ...]] | None:
    """Build phase, step and task memberships in their original hierarchy.

    Returns
    -------
    dict or None
        Unique source groups, or None when group anchors collide.
    """
    groups: dict[str, tuple[str, ...]] = {}
    for phase in publication.phases:
        phase_tasks = (task for step in phase.steps for task in step.tasks)
        if phase.number and not _add_group(
            groups, phase.number, _task_numbers(phase_tasks)
        ):
            return None
        for step in phase.steps:
            if step.number and not _add_group(
                groups, step.number, _task_numbers(step.tasks)
            ):
                return None
            for task in step.tasks:
                if task.number and not _add_group(groups, task.number, (task.number,)):
                    return None
    return groups


def _task_numbers(tasks: cabc.Iterable[RoadmapNode]) -> tuple[str, ...]:
    """Return addressable task numbers in the order they appear.

    Returns
    -------
    tuple[str, ...]
        Numbered task anchors; unnumbered nodes remain unaddressed.
    """
    return tuple(task.number for task in tasks if task.number is not None)


def _publication_items(publication: Publication) -> cabc.Iterator[Anchor]:
    """Yield tasks and details in depth-first source order.

    Yields
    ------
    Anchor
        One numbered task or detail with its owning task, if any.
    """
    for phase in publication.phases:
        for step in phase.steps:
            for task in step.tasks:
                if task.number is None:
                    continue
                yield Anchor(task.number, task.state)
                yield from _details(task.details, task.number)


def _details(details: cabc.Iterable[RoadmapNode], owner: str) -> cabc.Iterator[Anchor]:
    """Yield numbered detail anchors with their owning task.

    Yields
    ------
    Anchor
        Each numbered detail in depth-first source order.
    """
    for detail in details:
        if detail.number is not None:
            yield Anchor(detail.number, detail.state, owner)
        yield from _details(detail.details, owner)


def _add_group(
    groups: dict[str, tuple[str, ...]], key: str, members: tuple[str, ...]
) -> bool:
    """Add one group only when its anchor and membership are unambiguous.

    Returns
    -------
    bool
        Whether the group was added without collisions.
    """
    if key in groups or len(groups) >= MAX_GROUPS:
        return False
    if len(members) != len(set(members)):
        return False
    groups[key] = members
    return True


def _anchors_are_unique(
    tasks: tuple[RoadmapVertex, ...],
    items: tuple[Anchor, ...],
    groups: dict[str, tuple[str, ...]],
) -> bool:
    """Reject duplicate task, detail or group endpoints before range lookup.

    Returns
    -------
    bool
        Whether all range endpoint identities are unique.
    """
    task_numbers = tuple(task.number for task in tasks)
    item_numbers = tuple(item.number for item in items)
    detail_numbers = {item.number for item in items if item.owner is not None}
    return (
        len(set(task_numbers)) == len(task_numbers)
        and len(set(item_numbers)) == len(item_numbers)
        and not detail_numbers.intersection(groups)
    )
