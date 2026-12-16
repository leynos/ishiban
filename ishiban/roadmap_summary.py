"""Project cached roadmap evidence into picker totals and actionable anchors."""

import typing as typ

import msgspec

if typ.TYPE_CHECKING:
    import collections.abc as cabc


class _Selector(msgspec.Struct):
    """Retain only the project and inclusive external selector endpoints."""

    project: str
    start: str
    end: str | None = None


class _Node(msgspec.Struct):
    """Decode only the prerequisites and source state needed for readiness."""

    number: str | None = None
    state: str = "open"
    requires: tuple[str, ...] = ()
    external_requires: tuple[_Selector, ...] = ()
    details: tuple[_Node, ...] = ()
    tasks: tuple[_Node, ...] = ()
    steps: tuple[_Node, ...] = ()


class _Export(msgspec.Struct):
    """Ignore prose, which can be large and never enters the picker."""

    phases: tuple[_Node, ...]


def _completed(node: _Node) -> cabc.Iterator[str]:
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


def _finished(group: cabc.Sequence[_Node]) -> bool:
    """Check a step or phase, excluding empty groups.

    Returns
    -------
    bool
        True only for non-empty groups of finished tasks.
    """
    return bool(group) and all(t.state == "done" for t in group)


def _tasks(phases: tuple[_Node, ...], complete: set[str]) -> list[_Node]:
    """Index finished groups for dependencies such as Requires 1.2.

    Returns
    -------
    list
        Top-level tasks in source order.
    """
    tasks: list[_Node] = []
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


def _graph(
    phases: tuple[_Node, ...], tasks: list[_Node], complete: set[str]
) -> dict[str, object]:
    """Keep task order for ranges and section membership for group blockers.

    Returns
    -------
    dict
        Minimal dependency evidence. For example a completed detail drops
        out of its consumer's requirements without becoming a graph vertex.
    """
    groups: dict[str, list[str]] = {}
    for phase in phases:
        members: list[str] = []
        for step in phase.steps:
            numbers = [task.number for task in step.tasks if task.number]
            members.extend(numbers)
            if step.number:
                groups[step.number] = numbers
        if phase.number:
            groups[phase.number] = members
    return {
        "groups": groups,
        "tasks": [
            {
                "number": task.number,
                "state": task.state,
                "requires": [n for n in task.requires if n not in complete],
                "external_requires": [
                    {
                        "project": selector.project,
                        "start": selector.start,
                        "end": selector.end,
                    }
                    for selector in task.external_requires
                ],
            }
            for task in tasks
            if task.number
        ],
    }


def roadmap_summary(raw: str | None, fallback: str | None) -> dict[str, object]:
    """Summarize one accessible publication without requesting remote data.

    Returns
    -------
    dict
        For example, one independent open task yields a ready anchor.
        Unknown upstream revisions remain unverified until the ledger opens.
    """
    empty = {"roadmapProgress": fallback, "roadmapReady": []}
    if not raw:
        return empty
    try:
        publication = msgspec.json.decode(raw, type=_Export)
    except msgspec.DecodeError:
        return empty
    complete: set[str] = set()
    tasks = _tasks(publication.phases, complete)
    for task in tasks:
        complete.update(_completed(task))
    done = sum(t.state == "done" for t in tasks)
    total = len(tasks)
    percent = (200 * done + total) // (2 * total) if total else 0
    candidates = [
        t for t in tasks if t.state == "open" and complete.issuperset(t.requires)
    ]
    return {
        "roadmapGraph": _graph(publication.phases, tasks, complete),
        "roadmapProgress": f"{done}/{total} · {percent}%",
        "roadmapReady": [
            t.number for t in candidates if t.number and not t.external_requires
        ],
        "roadmapUnverified": any(t.external_requires for t in candidates),
    }
