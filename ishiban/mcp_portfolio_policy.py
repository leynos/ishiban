"""Validate portfolio selections and apply UI dependency-ranking rules."""

import dataclasses as dc
import typing as typ
from http import HTTPStatus

from ishiban.mcp_contract import Frame, ToolError
from ishiban.mcp_portfolio_response import (
    MAX_OUTPUT_BYTES,
    PortfolioResult,
    encoded_result_size,
    result_frame,
)
from ishiban.mcp_unlocks import rank_for_tool
from ishiban.roadmap_portfolio import Graph, binding, local_waiting, open_range
from ishiban.roadmap_resolution import RoadmapRevision
from ishiban.roadmap_unlocks import OpenTask, Outlook, portfolio_edge_limit

if typ.TYPE_CHECKING:
    from ishiban.roadmap_summary import ExternalSelector, RoadmapVertex

_MAX_UPSTREAMS = 32
_MAX_INPUT_STRING = 256


@dc.dataclass(frozen=True, slots=True)
class PortfolioRequest:
    """Validated workspace, repository and ranking selections."""

    workspace: str
    repository: str
    revision: RoadmapRevision
    outlook: Outlook
    upstream_revisions: dict[str, str]


@dc.dataclass(frozen=True, slots=True)
class Evidence:
    """Cached portfolio graphs and selected direct-upstream evidence."""

    current: str
    options: tuple[str, ...]
    sources: dict[str, Graph]
    bindings: dict[str, tuple[str, str]]
    selected: dict[str, Graph | None]


def request_from_frame(args: Frame) -> PortfolioRequest:
    """Validate user selections before making service calls.

    Returns
    -------
    PortfolioRequest
        Closed workspace, repository, revision and outlook selections.
    """
    return PortfolioRequest(
        _string(args, "workspaceId"),
        _string(args, "repository"),
        _revision(args.get("revision", "head")),
        _outlook(args.get("outlook", "Immediate")),
        _upstream_revisions(args.get("upstreamRevisions", {})),
    )


def direct_projects(graph: Graph) -> tuple[str, ...]:
    """Return first-seen external project names from the selected roadmap.

    Returns
    -------
    tuple[str, ...]
        Unique direct project selectors in source order.
    """
    return tuple(
        dict.fromkeys(
            selector.project
            for task in graph.tasks
            for selector in task.external_requires
        )
    )


def resolve_upstream_bindings(
    projects: tuple[str, ...],
    current: str,
    options: tuple[str, ...],
    selections: dict[str, str],
) -> dict[str, tuple[str, str]]:
    """Bind project names and reject explicit choices outside this portfolio.

    Returns
    -------
    dict[str, tuple[str, str]]
        Each uniquely bound project, repository and selected revision.

    Raises
    ------
    ToolError
        If a revision choice does not refer to a unique direct dependency.
    """
    resolved: dict[str, tuple[str, str]] = {}
    used_repositories: set[str] = set()
    for project in projects:
        repository = binding(project, current, options)
        if repository is None:
            continue
        used_repositories.add(repository)
        resolved[project] = (repository, selections.get(repository, "main"))
    if set(selections) - used_repositories:
        raise ToolError(
            HTTPStatus.BAD_REQUEST,
            "An upstream revision does not match a unique linked dependency.",
        )
    return resolved


async def rank_result(request: PortfolioRequest, evidence: Evidence) -> Frame:
    """Rank the task-limited inventory and bound the response size.

    Returns
    -------
    Frame
        UI-equivalent scores, leaders, coverage and unverified tasks.

    Raises
    ------
    ToolError
        If the graph is too large or contains duplicate task identities.
    """
    sources = [
        (repository, graph, task)
        for repository, graph in evidence.sources.items()
        for task in graph.tasks
        if task.state != "done"
    ]
    edge_limit = portfolio_edge_limit(len(sources))
    tasks = _expand(sources, evidence, edge_limit)
    scored = await rank_for_tool(tasks, request.outlook, edge_limit=edge_limit)
    output = PortfolioResult(
        request.workspace,
        evidence.current,
        request.revision.value,
        request.outlook,
        len(evidence.sources),
        tasks,
        scored,
    )
    if encoded_result_size(output) > MAX_OUTPUT_BYTES:
        message = "Roadmap portfolio output exceeds its size limit."
        raise ToolError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, message)
    return result_frame(output)


def _expand(
    sources: list[tuple[str, Graph, RoadmapVertex]], evidence: Evidence, edge_limit: int
) -> list[OpenTask]:
    """Stop group expansion before retaining an oversized graph.

    Returns
    -------
    list[OpenTask]
        Qualified tasks with local and external gates resolved.

    Raises
    ------
    ToolError
        If expanded dependencies exceed the traversal budget.
    """
    tasks = []
    for repository, graph, task in sources:
        opened = _open_task(repository, graph, task, evidence)
        edge_limit -= len(opened.waiting)
        if edge_limit < 0:
            message = "Too many roadmap dependency edges."
            raise ToolError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, message)
        tasks.append(opened)
    return tasks


def _open_task(
    repository: str, graph: Graph, task: RoadmapVertex, evidence: Evidence
) -> OpenTask:
    """Collect local and external prerequisites for one open task.

    Returns
    -------
    OpenTask
        Qualified task with known blockers and its verification state.
    """
    local, is_unverified = local_waiting(graph, task.requires)
    waiting = {f"{repository}/{number}" for number in local}
    for selector in task.external_requires:
        is_unverified |= _add_external_waiting(waiting, selector, repository, evidence)
    return OpenTask(f"{repository}/{task.number}", frozenset(waiting), is_unverified)


def _add_external_waiting(
    waiting: set[str], selector: ExternalSelector, owner: str, evidence: Evidence
) -> bool:
    """Add blockers from one selector and report unknown or pinned-open evidence.

    Returns
    -------
    bool
        Whether the selector is unknown, ambiguous or pinned open at release.
    """
    repository, graph, is_release = _external_source(selector, owner, evidence)
    open_items, is_unverified = _verified_external_range(
        graph, selector, is_release=is_release
    )
    if repository is not None:
        waiting.update(f"{repository}/{number}" for number in open_items)
    return is_unverified


def _verified_external_range(
    graph: Graph | None, selector: ExternalSelector, *, is_release: bool
) -> tuple[tuple[str, ...], bool]:
    """Resolve a range only when its selected revision proves it is open.

    Returns
    -------
    tuple[tuple[str, ...], bool]
        Open task numbers and whether the selector is unverified.
    """
    if graph is None:
        return (), True
    open_items = open_range(graph, selector.start, selector.end)
    if open_items is None:
        return (), True
    if open_items and is_release:
        return (), True
    return open_items, False


def _external_source(
    selector: ExternalSelector, owner: str, evidence: Evidence
) -> tuple[str | None, Graph | None, bool]:
    """Select chosen direct evidence or cached nested default evidence.

    Returns
    -------
    tuple[str or None, Graph or None, bool]
        Repository identity, graph and whether the source is a pinned release.
    """
    if owner == evidence.current:
        selection = evidence.bindings.get(selector.project)
        if selection is None:
            return None, None, False
        repository, revision = selection
        return (
            repository,
            evidence.selected.get(selector.project),
            revision == "release",
        )
    repository = binding(selector.project, owner, evidence.options)
    return repository, evidence.sources.get(repository), False


def _string(args: Frame, key: str) -> str:
    """Read one bounded, nonempty selection.

    Returns
    -------
    str
        The supplied string.

    Raises
    ------
    ToolError
        If the field is absent, empty or too long.
    """
    value = _bounded_selection_string(args.get(key))
    if value is None:
        raise ToolError(HTTPStatus.BAD_REQUEST, f"A valid {key} is required.")
    return value


def _bounded_selection_string(value: object) -> str | None:
    """Return a nonempty input string within the shared field limit.

    Returns
    -------
    str or None
        The selection string, or None when its type or length is invalid.
    """
    if not isinstance(value, str):
        return None
    if not value:
        return None
    if len(value) > _MAX_INPUT_STRING:
        return None
    return value


def _revision(value: object) -> RoadmapRevision:
    """Validate the selected document revision.

    Returns
    -------
    RoadmapRevision
        The requested head, main or release revision.

    Raises
    ------
    ToolError
        If the value is outside the supported revision set.
    """
    if not isinstance(value, str):
        raise ToolError(HTTPStatus.BAD_REQUEST, "Roadmap revision is invalid.")
    try:
        return RoadmapRevision(value)
    except ValueError:
        raise ToolError(
            HTTPStatus.BAD_REQUEST, "Roadmap revision is invalid."
        ) from None


def _outlook(value: object) -> Outlook:
    """Validate one of the roadmap view's ranking choices.

    Returns
    -------
    Outlook
        The selected unlock outlook.

    Raises
    ------
    ToolError
        If the value is outside the supported outlook set.
    """
    if not isinstance(value, str):
        raise ToolError(HTTPStatus.BAD_REQUEST, "Roadmap outlook is invalid.")
    if value not in {"Immediate", "Ambitious", "Ikarean"}:
        raise ToolError(HTTPStatus.BAD_REQUEST, "Roadmap outlook is invalid.")
    return typ.cast("Outlook", value)


def _upstream_revisions(value: object) -> dict[str, str]:
    """Validate bounded per-repository main or release choices.

    Returns
    -------
    dict[str, str]
        Explicit upstream revision selections.

    Raises
    ------
    ToolError
        If the selection map or any selected revision is invalid.
    """
    if not isinstance(value, dict) or len(value) > _MAX_UPSTREAMS:
        raise ToolError(
            HTTPStatus.BAD_REQUEST, "Upstream selections exceed their limit."
        )
    result: dict[str, str] = {}
    for repository, revision in value.items():
        if not _valid_upstream_selection(repository, revision):
            raise ToolError(HTTPStatus.BAD_REQUEST, "An upstream revision is invalid.")
        result[typ.cast("str", repository)] = typ.cast("str", revision)
    return result


def _valid_upstream_selection(repository: object, revision: object) -> bool:
    """Check one external repository and its selected revision.

    Returns
    -------
    bool
        Whether the selection fits the bounded request contract.
    """
    return _repository_name_is_bounded(repository) and _upstream_revision_is_supported(
        revision
    )


def _repository_name_is_bounded(repository: object) -> bool:
    """Check one selected upstream repository name and its input bound.

    Returns
    -------
    bool
        Whether the repository selection is a bounded nonempty string.
    """
    return (
        isinstance(repository, str)
        and bool(repository)
        and len(repository) <= _MAX_INPUT_STRING
    )


def _upstream_revision_is_supported(revision: object) -> bool:
    """Accept only main or release for an explicit upstream selection.

    Returns
    -------
    bool
        Whether the requested upstream revision is supported.
    """
    return isinstance(revision, str) and revision in {"main", "release"}
