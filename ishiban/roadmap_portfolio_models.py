"""Value objects and fixed work bounds for roadmap portfolio evidence."""

import dataclasses as dc
import typing as typ

if typ.TYPE_CHECKING:
    from ishiban.roadmap_summary import RoadmapVertex

MAX_GRAPH_TASKS = 512
MAX_GRAPH_ITEMS = 8192
MAX_GROUPS = 2048
MAX_GROUP_MEMBERSHIPS = 8192
MAX_GRAPH_EDGES = 8192
MAX_ANCHOR_LENGTH = 128
MAX_PROJECT_LENGTH = 256
MAX_EXPORT_VALUES = 16384
MAX_EXPORT_DEPTH = 32


@dc.dataclass(frozen=True, slots=True)
class Anchor:
    """One task or numbered detail in roadmap source order."""

    number: str
    state: str
    owner: str | None = None


@dc.dataclass(frozen=True, slots=True)
class Graph:
    """Retain task dependencies, section membership and numbered detail order."""

    tasks: tuple[RoadmapVertex, ...]
    groups: dict[str, tuple[str, ...]]
    items: tuple[Anchor, ...]
