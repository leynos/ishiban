"""Decide how far a roadmap has progressed and which of its tasks can start.

The functions take and return plain values. ``roadmap_picker`` decodes a stored
export into them and formats the result for the browser.
"""

import dataclasses as dc
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc


@dc.dataclass(frozen=True, slots=True)
class RoadmapNode:
    """Hold only the prerequisites and source state needed for readiness."""

    number: str | None = None
    state: str = "open"
    requires: tuple[str, ...] = ()
    external_requires: tuple[object, ...] = ()
    details: tuple[RoadmapNode, ...] = ()
    tasks: tuple[RoadmapNode, ...] = ()
    steps: tuple[RoadmapNode, ...] = ()


@dc.dataclass(frozen=True, slots=True)
class Publication:
    """Leave out the prose, which can be large and never affects readiness."""

    phases: tuple[RoadmapNode, ...]


@dc.dataclass(frozen=True, slots=True)
class RoadmapStanding:
    """What one roadmap proves by itself, for example one ready task of eight.

    ``is_unverified`` means that a task waits only for another project, whose
    state this roadmap cannot show.
    """

    done: int
    total: int
    ready: tuple[str, ...]
    is_unverified: bool


def _completed(node: RoadmapNode) -> cabc.Iterator[str]:
    """Visit checked details independently of their parent.

    Yields
    ------
    str
        Completed anchors, for example 1.2.3.1 under an open task.
    """
    if node.number and node.state == "done":
        yield node.number
    for child in node.details:
        yield from _completed(child)


def _finished(group: cabc.Sequence[RoadmapNode]) -> bool:
    """Check a step or phase, excluding empty groups.

    Returns
    -------
    bool
        True only for non-empty groups of finished tasks.
    """
    return bool(group) and all(t.state == "done" for t in group)


def _tasks(phases: tuple[RoadmapNode, ...], complete: set[str]) -> list[RoadmapNode]:
    """Index finished groups for dependencies such as Requires 1.2.

    Returns
    -------
    list
        Top-level tasks in source order.
    """
    tasks: list[RoadmapNode] = []
    for phase in phases:
        start = len(tasks)
        for step in phase.steps:
            tasks.extend(step.tasks)
            if step.number and _finished(step.tasks):
                complete.add(step.number)
        group = tasks[start:]
        if phase.number and _finished(group):
            complete.add(phase.number)
    return tasks


def roadmap_standing(publication: Publication) -> RoadmapStanding:
    """Judge one publication without requesting remote data.

    Returns
    -------
    RoadmapStanding
        For example, one independent open task is ready.
    """
    complete: set[str] = set()
    tasks = _tasks(publication.phases, complete)
    for task in tasks:
        complete.update(_completed(task))
    candidates = [
        t for t in tasks if t.state == "open" and complete.issuperset(t.requires)
    ]
    return RoadmapStanding(
        done=sum(task.state == "done" for task in tasks),
        total=len(tasks),
        ready=tuple(
            t.number for t in candidates if t.number and not t.external_requires
        ),
        is_unverified=any(t.external_requires for t in candidates),
    )
