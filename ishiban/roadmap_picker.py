"""Translate a stored roadmap export into the browser's picker fields."""

import dataclasses as dc

import msgspec

from ishiban.roadmap_summary import (
    Publication,
    RoadmapGraph,
    RoadmapStanding,
    roadmap_standing,
)


def decode_publication(raw: str | None) -> Publication | None:
    """Read a stored export, which an older exporter may have written.

    Returns
    -------
    Publication or None
        None without an export, or for one that a roadmap value refuses, such
        as a task whose state is neither open nor done.
    """
    if not raw:
        return None
    try:
        return msgspec.json.decode(raw, type=Publication)
    except msgspec.DecodeError:
        return None


def _progress(standing: RoadmapStanding) -> str:
    """Format completion like the browser, rounding a half up.

    Returns
    -------
    str
        For example, one task of eight is ``1/8 · 13%``.
    """
    done, total = standing.done, standing.total
    percent = (200 * done + total) // (2 * total) if total else 0
    return f"{done}/{total} · {percent}%"


def _graph_fields(graph: RoadmapGraph) -> dict[str, object]:
    """Write the graph as ``RoadmapGraph`` in ``studio-contracts.ts`` reads it.

    Returns
    -------
    dict
        For example, ``{"groups": {"1": ["1.1.1"]}, "tasks": [...]}``.
    """
    return {
        "groups": {number: list(tasks) for number, tasks in graph.groups.items()},
        "tasks": [
            {
                "number": task.number,
                "state": task.state,
                "requires": list(task.requires),
                "external_requires": [dc.asdict(s) for s in task.external_requires],
            }
            for task in graph.tasks
        ],
    }


def picker_fields(
    publication: Publication | None, fallback: str | None
) -> dict[str, object]:
    """Describe one accessible roadmap with the keys that the picker decodes.

    Returns
    -------
    dict
        For example, one independent open task yields a ready anchor.
        Unknown upstream revisions remain unverified until the ledger opens.
    """
    if publication is None:
        return {"roadmapProgress": fallback, "roadmapReady": []}
    standing = roadmap_standing(publication)
    return {
        "roadmapGraph": _graph_fields(standing.graph),
        "roadmapProgress": _progress(standing),
        "roadmapReady": list(standing.ready),
        "roadmapUnverified": standing.is_unverified,
    }
