"""Expose UI-equivalent evidence-derived roadmap portfolio rankings."""

import asyncio
import dataclasses as dc
import typing as typ
from http import HTTPStatus

import msgspec

from ishiban.mcp_contract import Frame, Tool, ToolError
from ishiban.mcp_portfolio_pages import (
    CURSOR_LENGTH,
    MAX_PAGE_SIZE,
    PortfolioPages,
    page_size,
)
from ishiban.mcp_portfolio_policy import (
    Evidence,
    PortfolioRequest,
    direct_projects,
    rank_result,
    request_from_frame,
    resolve_upstream_bindings,
)
from ishiban.roadmap_portfolio import (
    Graph,
    export_is_bounded,
    graph_from_payload,
    graph_from_publication,
)
from ishiban.roadmap_resolution import RoadmapRevision
from ishiban.roadmap_summary import Publication
from ishiban.roadmap_unlocks import MAX_PORTFOLIO_TASKS
from ishiban.studio_service import StudioResponse

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.studio_roadmap import RoadmapRead
    from ishiban.studio_service import StudioService

_MAX_REPOSITORIES = 128
_MAX_UPSTREAM_READS = 32
_MAX_CONCURRENT_READS = 4
_MAX_REPOSITORY_NAME_LENGTH = 256
_TOOL_SCHEMA: Frame = {
    "type": "object",
    "additionalProperties": False,
    "required": ["workspaceId", "repository"],
    "properties": {
        "workspaceId": {"type": "string", "minLength": 1, "maxLength": 256},
        "repository": {"type": "string", "minLength": 3, "maxLength": 256},
        "revision": {"enum": ["head", "main", "release"]},
        "upstreamRevisions": {
            "type": "object",
            "maxProperties": _MAX_UPSTREAM_READS,
            "additionalProperties": {"enum": ["main", "release"]},
        },
        "pageSize": {"type": "integer", "minimum": 1, "maximum": MAX_PAGE_SIZE},
        "cursor": {
            "type": "string",
            "minLength": CURSOR_LENGTH,
            "maxLength": CURSOR_LENGTH,
        },
        "outlook": {"enum": ["Immediate", "Ambitious", "Ikarean"]},
    },
}


def portfolio_tool(studio: StudioService) -> Tool:
    """Bind one evidence-derived ranking to the shared roadmap service.

    Returns
    -------
    Tool
        A scoped read operation that never forces a roadmap refresh.
    """
    pages = PortfolioPages()
    return Tool(
        "roadmap_portfolio",
        "Rank linked roadmaps globally. Set pageSize to 1-128 and repeat the same "
        "arguments with cursor=nextCursor until null. Pages expire in five minutes.",
        _TOOL_SCHEMA,
        lambda args: _rank_portfolio(studio, args, pages),
        writes=True,
    )


async def _rank_portfolio(
    studio: StudioService, args: Frame, pages: PortfolioPages
) -> Frame:
    """Read bounded linked graphs and rank them with browser evidence rules.

    Returns
    -------
    Frame
        Scores, leaders, source coverage and unverified tasks.
    """
    request = request_from_frame(args)
    size = page_size(args)
    if "cursor" in args:
        return pages.resume(request, size, args["cursor"])
    inventory = await _inventory(studio, request)
    current = await _current_graph(studio, request, inventory.current)
    evidence = await _evidence(studio, request, inventory, current)
    result = await rank_result(request, evidence)
    return await pages.start(request, size, result)


async def _inventory(studio: StudioService, request: PortfolioRequest) -> _Inventory:
    """Load accessible repositories and their cached default graphs.

    Returns
    -------
    _Inventory
        Validated linked names and cached graph evidence.

    Raises
    ------
    ToolError
        If the workspace changed or the selected repository is hidden.
    """
    response = await _repository_response(studio)
    if response.payload.get("workspaceId") != request.workspace:
        raise ToolError(HTTPStatus.CONFLICT, "Workspace selection changed.")
    rows = response.payload.get("repositories")
    if not isinstance(rows, list) or len(rows) > _MAX_REPOSITORIES:
        raise ToolError(
            HTTPStatus.SERVICE_UNAVAILABLE, "Repository inventory is unavailable."
        )
    accessible = _accessible(rows)
    current = _selected_repository(accessible, request.repository)
    options = tuple(typ.cast("str", row["repository"]) for row in accessible)
    cached = _cached_graphs(accessible)
    return _Inventory(current, options, cached)


@dc.dataclass(frozen=True, slots=True)
class _Inventory:
    """Accessible cached graphs and the selected repository identity."""

    current: str
    options: tuple[str, ...]
    cached: dict[str, Graph | None]


async def _repository_response(studio: StudioService) -> StudioResponse:
    """Read linked repositories without forcing a cache refresh.

    Returns
    -------
    StudioResponse
        Available repository payload for the workspace.

    Raises
    ------
    ToolError
        If the service cannot provide a repository inventory.
    """
    response = await studio.get_repositories()
    if not isinstance(response, StudioResponse) or response.result == "unavailable":
        raise ToolError(
            HTTPStatus.SERVICE_UNAVAILABLE, "Repository evidence is unavailable."
        )
    return response


def _accessible(rows: cabc.Sequence[object]) -> list[Frame]:
    """Keep only repository rows whose cached access is confirmed.

    Returns
    -------
    list[Frame]
        Visible repository rows with their original cached fields.
    """
    accessible = []
    for row in rows:
        if isinstance(row, dict) and row.get("accessStatus") == "accessible":
            name = row.get("repository")
            if isinstance(name, str) and len(name) <= _MAX_REPOSITORY_NAME_LENGTH:
                accessible.append(typ.cast("Frame", row))
    return accessible


def _selected_repository(rows: cabc.Sequence[Frame], requested: str) -> str:
    """Find the requested repository only in the accessible inventory.

    Returns
    -------
    str
        Canonical accessible repository name.

    Raises
    ------
    ToolError
        If no visible row matches the requested repository.
    """
    for row in rows:
        if row.get("repository") == requested:
            return typ.cast("str", row["repository"])
    raise ToolError(
        HTTPStatus.NOT_FOUND, "Repository is not available in this workspace."
    )


def _cached_graphs(rows: cabc.Sequence[Frame]) -> dict[str, Graph | None]:
    """Validate visible cached graphs while preserving repository names.

    Returns
    -------
    dict[str, Graph or None]
        Accessible graphs or None for repositories without structured evidence.
    """
    return {
        typ.cast("str", row["repository"]): graph_from_payload(row.get("roadmapGraph"))
        for row in rows
    }


async def _current_graph(
    studio: StudioService, request: PortfolioRequest, repository: str
) -> Graph:
    """Read and decode the selected roadmap revision.

    Returns
    -------
    Graph
        The selected structured roadmap.

    Raises
    ------
    ToolError
        If the selected read fails or has no structured evidence.
    """
    read = await studio.get_roadmap(
        repository, refresh=False, revision=request.revision
    )
    graph = _read_graph(read)
    if graph is None:
        raise ToolError(
            HTTPStatus.SERVICE_UNAVAILABLE,
            "Selected roadmap has no structured evidence.",
        )
    return graph


def _read_graph(read: RoadmapRead) -> Graph | None:
    """Decode only a found, bounded structured roadmap.

    Returns
    -------
    Graph or None
        The source graph, or None when structured evidence is unavailable.
    """
    raw = read.document.get("export")
    if read.status != "found" or not export_is_bounded(raw):
        return None
    try:
        publication = msgspec.convert(raw, type=Publication, strict=True)
    except msgspec.ValidationError, ValueError:
        return None
    return graph_from_publication(publication)


async def _evidence(
    studio: StudioService,
    request: PortfolioRequest,
    inventory: _Inventory,
    current: Graph,
) -> Evidence:
    """Resolve direct upstream documents and combine cached portfolio graphs.

    Returns
    -------
    Evidence
        Selected direct evidence and cached default graphs for linked projects.

    Raises
    ------
    ToolError
        If graph task or direct-upstream read limits are exceeded.
    """
    cached = _other_cached(inventory)
    task_count = sum(len(graph.tasks) for graph in cached.values()) + len(current.tasks)
    if task_count > MAX_PORTFOLIO_TASKS:
        raise ToolError(
            HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            "Roadmap portfolio exceeds its task limit.",
        )
    projects = direct_projects(current)
    if len(projects) > _MAX_UPSTREAM_READS:
        raise ToolError(
            HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            "Roadmap has too many direct dependencies.",
        )
    bindings = resolve_upstream_bindings(
        projects, inventory.current, inventory.options, request.upstream_revisions
    )
    selected = await _read_upstreams(studio, bindings)
    return Evidence(
        inventory.current,
        inventory.options,
        {**cached, inventory.current: current},
        bindings,
        selected,
    )


def _other_cached(inventory: _Inventory) -> dict[str, Graph]:
    """Keep cached default graphs except for the selected document.

    Returns
    -------
    dict[str, Graph]
        Visible graphs with established structured evidence.
    """
    return {
        name: graph
        for name, graph in inventory.cached.items()
        if name != inventory.current and graph is not None
    }


async def _read_upstreams(
    studio: StudioService, bindings: dict[str, tuple[str, str]]
) -> dict[str, Graph | None]:
    """Read selected direct upstreams concurrently within a fixed bound.

    Returns
    -------
    dict[str, Graph or None]
        Selected graphs or None where upstream evidence is unavailable.
    """
    semaphore = asyncio.Semaphore(_MAX_CONCURRENT_READS)

    async def read_one(
        project: str, repository: str, revision: str
    ) -> tuple[str, Graph | None]:
        """Read one selected dependency document.

        Returns
        -------
        tuple[str, Graph or None]
            Project key and its structured graph when available.
        """
        async with semaphore:
            read = await studio.get_roadmap(
                repository,
                refresh=False,
                revision=RoadmapRevision(revision),
            )
            return project, _read_graph(read)

    async with asyncio.TaskGroup() as group:
        tasks = [
            group.create_task(read_one(project, repository, revision))
            for project, (repository, revision) in bindings.items()
        ]
    return dict(task.result() for task in tasks)
