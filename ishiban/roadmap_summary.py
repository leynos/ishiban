"""Decide how far a roadmap has progressed and which of its tasks can start.

The functions take and return plain values. ``roadmap_picker`` decodes a stored
export into them and formats the result for the browser.
"""

import dataclasses as dc
import itertools
import re
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

type RoadmapState = typ.Literal["open", "done"]

# The browser decodes every project's graph in one response and requires the same
# form, so one malformed number would hide them all.
_ANCHOR = re.compile(r"[0-9]+(?:\.[0-9]+)*")
_MALFORMED = "A roadmap anchor is not a dotted number."


@dc.dataclass(frozen=True, slots=True)
class ExternalSelector:
    """Retain only the project and inclusive external selector endpoints."""

    project: str
    start: str
    end: str | None = None


@dc.dataclass(frozen=True, slots=True)
class RoadmapNode:
    """Hold only the prerequisites and source state needed for readiness."""

    number: str | None = None
    state: RoadmapState = "open"
    requires: tuple[str, ...] = ()
    external_requires: tuple[ExternalSelector, ...] = ()
    details: tuple[RoadmapNode, ...] = ()
    tasks: tuple[RoadmapNode, ...] = ()
    steps: tuple[RoadmapNode, ...] = ()

    def __post_init__(self) -> None:
        """Refuse a number, requirement or selector end that is not a dotted number.

        Raises
        ------
        ValueError
            For example, for the requirement ``soon``.
        """
        ends = itertools.chain.from_iterable(
            (selector.start, selector.end) for selector in self.external_requires
        )
        names = {self.number, *self.requires, *ends} - {None}
        if not all(map(_ANCHOR.fullmatch, typ.cast("set[str]", names))):
            raise ValueError(_MALFORMED)


@dc.dataclass(frozen=True, slots=True)
class Publication:
    """Leave out the prose, which can be large and never affects readiness."""

    phases: tuple[RoadmapNode, ...]


@dc.dataclass(frozen=True, slots=True)
class RoadmapVertex:
    """One task and the dependencies that nothing in its roadmap satisfies."""

    number: str
    state: RoadmapState
    requires: tuple[str, ...]
    external_requires: tuple[ExternalSelector, ...]


@dc.dataclass(frozen=True, slots=True)
class RoadmapGraph:
    """Keep task order for ranges and section membership for group blockers.

    For example, ``groups`` maps ``1`` and ``1.1`` to the tasks they contain.
    """

    groups: dict[str, tuple[str, ...]]
    tasks: tuple[RoadmapVertex, ...]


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


def _step_tasks(steps: cabc.Iterable[RoadmapNode]) -> list[RoadmapNode]:
    """Flatten the top-level tasks of some steps.

    Returns
    -------
    list
        Tasks in source order.
    """
    return [task for step in steps for task in step.tasks]


def _sections(phases: tuple[RoadmapNode, ...]) -> dict[str, list[RoadmapNode]]:
    """Index the tasks of each numbered phase and step.

    Returns
    -------
    dict
        For example, keys ``1`` and ``1.1``, so ``Requires 1.1`` can name a step.
    """
    sections = {phase.number: _step_tasks(phase.steps) for phase in phases}
    for phase in phases:
        sections |= {step.number: list(step.tasks) for step in phase.steps}
    return {number: tasks for number, tasks in sections.items() if number}


def _complete(
    tasks: cabc.Iterable[RoadmapNode], sections: dict[str, list[RoadmapNode]]
) -> set[str]:
    """Collect every anchor that satisfies a dependency.

    Returns
    -------
    set
        Finished sections, tasks and details.
    """
    complete = {number for number, members in sections.items() if _finished(members)}
    for task in tasks:
        complete.update(_completed(task))
    return complete


def _numbers(tasks: cabc.Iterable[RoadmapNode]) -> tuple[str, ...]:
    """List the tasks that a dependency can name.

    Returns
    -------
    tuple of str
        Task numbers in source order.
    """
    return tuple(task.number for task in tasks if task.number)


def _graph(
    tasks: list[RoadmapNode], sections: dict[str, list[RoadmapNode]], complete: set[str]
) -> RoadmapGraph:
    """Reduce each numbered task to its unresolved dependencies.

    Returns
    -------
    RoadmapGraph
        For example, a completed detail drops out of its consumer's
        requirements without becoming a vertex.
    """
    return RoadmapGraph(
        groups={number: _numbers(group) for number, group in sections.items()},
        tasks=tuple(
            RoadmapVertex(
                number=task.number,
                state=task.state,
                requires=tuple(n for n in task.requires if n not in complete),
                external_requires=task.external_requires,
            )
            for task in tasks
            if task.number
        ),
    )


def summarize_roadmap(publication: Publication) -> tuple[RoadmapStanding, RoadmapGraph]:
    """Judge one publication without requesting remote data.

    Returns
    -------
    tuple[RoadmapStanding, RoadmapGraph]
        Progress and the dependency graph share one completion calculation.
        For example, an independent open task is ready and has no graph edges.
    """
    sections = _sections(publication.phases)
    tasks = [task for phase in publication.phases for task in _step_tasks(phase.steps)]
    complete = _complete(tasks, sections)
    candidates = [
        t for t in tasks if t.state == "open" and complete.issuperset(t.requires)
    ]
    standing = RoadmapStanding(
        done=sum(task.state == "done" for task in tasks),
        total=len(tasks),
        ready=_numbers(t for t in candidates if not t.external_requires),
        is_unverified=any(t.external_requires for t in candidates),
    )
    return standing, _graph(tasks, sections, complete)
