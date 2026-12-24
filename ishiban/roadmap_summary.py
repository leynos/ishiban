"""Project cached roadmap evidence into picker totals and actionable anchors."""

import typing as typ

import msgspec

if typ.TYPE_CHECKING:
    import collections.abc as cabc


class _Node(msgspec.Struct):
    """Decode only the prerequisites and source state needed for readiness."""

    number: str | None = None
    state: str = "open"
    requires: tuple[str, ...] = ()
    external_requires: tuple[object, ...] = ()
    details: tuple[_Node, ...] = ()
    tasks: tuple[_Node, ...] = ()
    steps: tuple[_Node, ...] = ()


class Publication(msgspec.Struct):
    """Ignore prose, which can be large and never enters the picker."""

    phases: tuple[_Node, ...]


def decode_publication(raw: str | None) -> Publication | None:
    """Read a stored export, which an older exporter may have written.

    Returns
    -------
    Publication or None
        None without an export, or for one that has no readable phases.
    """
    if not raw:
        return None
    try:
        return msgspec.json.decode(raw, type=Publication)
    except msgspec.DecodeError:
        return None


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


def _progress(tasks: list[_Node]) -> str:
    """Format completion like the browser, rounding a half up.

    Returns
    -------
    str
        For example, one task of eight is ``1/8 · 13%``.
    """
    done = sum(task.state == "done" for task in tasks)
    total = len(tasks)
    percent = (200 * done + total) // (2 * total) if total else 0
    return f"{done}/{total} · {percent}%"


def roadmap_summary(
    publication: Publication | None, fallback: str | None
) -> dict[str, object]:
    """Summarize one accessible publication without requesting remote data.

    Returns
    -------
    dict
        For example, one independent open task yields a ready anchor.
        Unknown upstream revisions remain unverified until the ledger opens.
    """
    if publication is None:
        return {"roadmapProgress": fallback, "roadmapReady": []}
    complete: set[str] = set()
    tasks = _tasks(publication.phases, complete)
    for task in tasks:
        complete.update(_completed(task))
    candidates = [
        t for t in tasks if t.state == "open" and complete.issuperset(t.requires)
    ]
    return {
        "roadmapProgress": _progress(tasks),
        "roadmapReady": [
            t.number for t in candidates if t.number and not t.external_requires
        ],
        "roadmapUnverified": any(t.external_requires for t in candidates),
    }
