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
        counts = _phase_counts(phase, len(tasks), node_count)
        if counts is None:
            return None
        _, node_count = counts
        tasks.extend(task for step in phase.steps for task in step.tasks)
    return tuple(tasks), node_count


def _phase_counts(
    phase: RoadmapNode, task_count: int, node_count: int
) -> tuple[int, int] | None:
    """Validate one phase and return updated task and graph counts.

    Returns
    -------
    tuple or None
        Cumulative task and node counts, or None when a phase exceeds a bound.
    """
    if _anchor_is_long(phase.number):
        return None
    if len(phase.steps) > MAX_GRAPH_ITEMS - node_count:
        return None
    node_count += len(phase.steps)
    for step in phase.steps:
        added_tasks = _bounded_step_task_count(step, task_count, node_count)
        if added_tasks is None:
            return None
        task_count += added_tasks
        node_count += added_tasks
    return task_count, node_count


def _bounded_step_task_count(
    step: RoadmapNode, task_count: int, node_count: int
) -> int | None:
    """Validate one step's anchor, task count and graph node budget.

    Returns
    -------
    int or None
        Number of tasks in the step, or None when a bound is exceeded.
    """
    if _anchor_is_long(step.number):
        return None
    task_total = len(step.tasks)
    if task_total > MAX_GRAPH_TASKS - task_count:
        return None
    if task_total > MAX_GRAPH_ITEMS - node_count:
        return None
    return task_total


def _details_are_bounded(tasks: tuple[RoadmapNode, ...], base_nodes: int) -> bool:
    """Limit detail depth and total items using an explicit traversal stack.

    Returns
    -------
    bool
        Whether nested details fit the item and depth limits.
    """
    stack = _initial_detail_stack(tasks, base_nodes)
    if stack is None:
        return False
    node_count = base_nodes
    while stack:
        detail, depth = stack.pop()
        node_count += 1
        if not _detail_fits(detail, depth, node_count, len(stack)):
            return False
        stack.extend((child, depth + 1) for child in detail.details)
    return True


def _initial_detail_stack(
    tasks: tuple[RoadmapNode, ...], base_nodes: int
) -> list[tuple[RoadmapNode, int]] | None:
    """Seed detail traversal after checking each task's immediate children.

    Returns
    -------
    list or None
        Depth-tagged detail stack, or None when immediate children exceed the
        graph item budget.
    """
    stack: list[tuple[RoadmapNode, int]] = []
    for task in tasks:
        if base_nodes + len(stack) + len(task.details) > MAX_GRAPH_ITEMS:
            return None
        stack.extend((detail, 1) for detail in task.details)
    return stack


def _detail_fits(
    detail: RoadmapNode, depth: int, node_count: int, pending: int
) -> bool:
    """Check one detail's depth, identifiers and remaining item capacity.

    Returns
    -------
    bool
        Whether this detail and its children fit the validated graph limits.
    """
    return (
        depth <= MAX_EXPORT_DEPTH
        and node_count <= MAX_GRAPH_ITEMS
        and _publication_node_is_bounded(detail)
        and node_count + pending + len(detail.details) <= MAX_GRAPH_ITEMS
    )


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
        if not _add_phase_groups(groups, phase):
            return None
    return groups


def _add_phase_groups(groups: dict[str, tuple[str, ...]], phase: RoadmapNode) -> bool:
    """Add one phase and its contained step and task groups.

    Returns
    -------
    bool
        Whether every group in the phase has a unique anchor.
    """
    phase_tasks = (task for step in phase.steps for task in step.tasks)
    if phase.number and not _add_group(
        groups, phase.number, _task_numbers(phase_tasks)
    ):
        return False
    return all(_add_step_groups(groups, step) for step in phase.steps)


def _add_step_groups(groups: dict[str, tuple[str, ...]], step: RoadmapNode) -> bool:
    """Add one step group followed by the task groups it contains.

    Returns
    -------
    bool
        Whether every group in the step has a unique anchor.
    """
    if step.number and not _add_group(groups, step.number, _task_numbers(step.tasks)):
        return False
    return all(_add_task_group(groups, task) for task in step.tasks)


def _add_task_group(groups: dict[str, tuple[str, ...]], task: RoadmapNode) -> bool:
    """Add one numbered task as a group address.

    Returns
    -------
    bool
        Whether an optional task anchor was added without collision.
    """
    return task.number is None or _add_group(groups, task.number, (task.number,))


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
    for task in _top_level_tasks(publication):
        if task.number is None:
            continue
        yield Anchor(task.number, task.state)
        yield from _details(task.details, task.number)


def _top_level_tasks(publication: Publication) -> cabc.Iterator[RoadmapNode]:
    """Yield top-level tasks in their original phase and step order.

    Yields
    ------
    RoadmapNode
        Every task node before nested details are expanded.
    """
    for phase in publication.phases:
        for step in phase.steps:
            yield from step.tasks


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
