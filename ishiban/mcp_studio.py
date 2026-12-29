"""Publish Studio and roadmap prompt use cases as transport-neutral MCP tools.

Each operation calls the application services directly. The adapter does not
call Falcon routes or depend on HTTP request and response objects.
"""

import collections.abc as cabc
import typing as typ
from http import HTTPStatus

from ishiban.mcp_contract import Tool, ToolError
from ishiban.mcp_studio_inputs import required_string
from ishiban.mcp_studio_prompts import prompt_tools
from ishiban.mcp_studio_schemas import (
    STUDIO_ISSUE_DETAIL_SCHEMA,
    STUDIO_ISSUES_SCHEMA,
    STUDIO_LODY_CATALOGUES_SCHEMA,
    STUDIO_PLAN_SCHEMA,
    STUDIO_REPOSITORIES_SCHEMA,
    STUDIO_ROADMAP_SCHEMA,
)
from ishiban.protocol import ProtocolError
from ishiban.roadmap_resolution import RoadmapRevision
from ishiban.studio_roadmap_selection import parse_roadmap_selectors
from ishiban.studio_service import IssueQueryFilters, StudioResponse, StudioService

if typ.TYPE_CHECKING:
    from ishiban.roadmap_bank import BankStore

type AsyncAction[T] = cabc.Callable[[], cabc.Awaitable[T]]

_ROADMAP_RESULTS = {
    "found": "found",
    "missing": "absent",
    "unlinked": "absent",
    "unavailable": "unavailable",
}


def studio_tools(
    studio: StudioService,
    bank: BankStore | None,
    workspace_id: str,
) -> list[Tool]:
    """Build the MCP surface for UI-equivalent Studio operations.

    For example, ``studio_issues`` reads the same service cache and accepts the
    same repository, filter and refresh values as the Studio issues page.

    Returns
    -------
    list[Tool]
        Closed MCP schemas bound to the supplied workspace services.
    """
    tools = [
        Tool(
            "studio_repositories",
            "List linked repositories and their GitHub access status.",
            STUDIO_REPOSITORIES_SCHEMA,
            lambda args: _repositories(studio, args),
        ),
        Tool(
            "studio_issues",
            "List visible issues, optionally filtered by repository, label and text.",
            STUDIO_ISSUES_SCHEMA,
            lambda args: _issues(studio, args),
        ),
        Tool(
            "studio_issue_detail",
            "Read one visible issue with its comments and extracted review prompt.",
            STUDIO_ISSUE_DETAIL_SCHEMA,
            lambda args: _issue_detail(studio, args),
        ),
        Tool(
            "studio_lody_catalogues",
            "Read Lody machine, agent, role, project and MCP catalogues.",
            STUDIO_LODY_CATALOGUES_SCHEMA,
            lambda args: _catalogues(studio, args),
        ),
        Tool(
            "studio_roadmap",
            "Read a visible roadmap with structured or Markdown fallback data.",
            STUDIO_ROADMAP_SCHEMA,
            lambda args: _roadmap(studio, args),
        ),
        Tool(
            "studio_plan",
            "Read one visible roadmap ExecPlan by its dotted task number.",
            STUDIO_PLAN_SCHEMA,
            lambda args: _plan(studio, args),
        ),
    ]
    return [*tools, *prompt_tools(bank, workspace_id)]


async def _repositories(
    studio: StudioService, args: dict[str, object]
) -> dict[str, object]:
    """Read linked repositories with optional cache refresh.

    Returns
    -------
    dict
        UI repository payload with the application result.
    """
    refresh = _optional_bool(args, "refresh", default=False)
    response = await _studio_call(
        lambda: studio.get_repositories(force_refresh=refresh)
    )
    return _studio_frame(response)


async def _issues(studio: StudioService, args: dict[str, object]) -> dict[str, object]:
    """Read visible issues using the UI's repository, label and text filters.

    Returns
    -------
    dict
        Issue payload with the application result.
    """
    filters = IssueQueryFilters(
        label=_optional_string(args, "label"),
        query=_optional_string(args, "q"),
    )
    response = await _studio_call(
        lambda: studio.get_issues(
            repository=_optional_string(args, "repo"),
            filters=filters,
            force_refresh=_optional_bool(args, "refresh", default=False),
        )
    )
    return _studio_frame(response)


async def _issue_detail(
    studio: StudioService, args: dict[str, object]
) -> dict[str, object]:
    """Read one visible issue with comments and extracted review prompt.

    Returns
    -------
    dict
        Issue detail payload with the application result.
    """
    repository = required_string(args, "repo")
    number = _positive_integer(args, "number")
    refresh = _optional_bool(args, "refresh", default=False)
    response = await _studio_call(
        lambda: studio.get_issue_detail(repository, number, force_refresh=refresh)
    )
    return _studio_frame(response)


async def _catalogues(
    studio: StudioService, args: dict[str, object]
) -> dict[str, object]:
    """Read Lody dispatch catalogues and their freshness metadata.

    Returns
    -------
    dict
        Catalogue payload with the application result.
    """
    refresh = _optional_bool(args, "refresh", default=False)
    response = await _studio_call(
        lambda: studio.get_lody_catalogues(force_refresh=refresh)
    )
    return _studio_frame(response)


async def _roadmap(studio: StudioService, args: dict[str, object]) -> dict[str, object]:
    """Read structured roadmap data or its Markdown fallback.

    Returns
    -------
    dict
        Roadmap document with its UI-equivalent result state.
    """
    repository = required_string(args, "repo")
    revision = _revision(args.get("revision", RoadmapRevision.HEAD))
    refresh = _optional_bool(args, "refresh", default=False)
    read = await _studio_call(
        lambda: studio.get_roadmap(repository, refresh=refresh, revision=revision)
    )
    return {**read.document, "result": _ROADMAP_RESULTS[read.status]}


async def _plan(studio: StudioService, args: dict[str, object]) -> dict[str, object]:
    """Read one plan after the same dotted-number validation as the UI.

    Returns
    -------
    dict
        Plan payload with the application result.
    """
    repository = required_string(args, "repo")
    plan = _plan_number(required_string(args, "plan"))
    response = await _studio_call(lambda: studio.get_execplan(repository, plan))
    return _studio_frame(response)


async def _studio_call[T](action: AsyncAction[T]) -> T:
    """Keep provider and storage details out of MCP errors.

    Returns
    -------
    T
        The application operation's typed result.

    Raises
    ------
    ToolError
        If validation or a provider read fails.
    """
    try:
        return await action()
    except (ProtocolError, ValueError, TypeError) as error:
        raise ToolError(HTTPStatus.BAD_REQUEST, "Invalid Studio request.") from error
    except Exception as error:
        raise ToolError(
            HTTPStatus.INTERNAL_SERVER_ERROR, "Studio read failed."
        ) from error


def _studio_frame(response: StudioResponse) -> dict[str, object]:
    """Add the Studio result state while preserving all UI payload fields.

    Returns
    -------
    dict
        The original payload plus its ``result`` field.
    """
    return {**response.payload, "result": response.result}


def _revision(value: object) -> RoadmapRevision:
    """Validate a roadmap revision before calling the service.

    Returns
    -------
    RoadmapRevision
        The selected roadmap revision.

    Raises
    ------
    ToolError
        If the input is not one of the supported revision strings.
    """
    if not isinstance(value, str):
        raise ToolError(HTTPStatus.BAD_REQUEST, "Unknown roadmap revision.")
    try:
        _, revision = parse_roadmap_selectors(None, value)
    except ValueError as error:
        raise ToolError(HTTPStatus.BAD_REQUEST, str(error)) from error
    return revision


def _plan_number(value: str) -> str:
    """Validate one dotted ExecPlan task selector.

    Returns
    -------
    str
        The validated task number.

    Raises
    ------
    ToolError
        If the selector is not a supported dotted task number.
    """
    try:
        plan, _ = parse_roadmap_selectors(value)
    except ValueError as error:
        raise ToolError(HTTPStatus.BAD_REQUEST, str(error)) from error
    if plan is None:
        raise ToolError(HTTPStatus.BAD_REQUEST, "Invalid task number.")
    return plan


def _optional_string(args: dict[str, object], name: str) -> str | None:
    """Read an optional string field from an MCP request.

    Returns
    -------
    str or None
        The supplied value, or ``None`` when omitted.

    Raises
    ------
    ToolError
        If a supplied value is not a string.
    """
    value = args.get(name)
    if value is not None and not isinstance(value, str):
        raise ToolError(HTTPStatus.BAD_REQUEST, f"'{name}' must be a string.")
    return value


def _optional_bool(args: dict[str, object], name: str, *, default: bool) -> bool:
    """Read an optional boolean field from an MCP request.

    Returns
    -------
    bool
        The supplied value, or the declared default.

    Raises
    ------
    ToolError
        If a supplied value is not a boolean.
    """
    value = args.get(name, default)
    if not isinstance(value, bool):
        raise ToolError(HTTPStatus.BAD_REQUEST, f"'{name}' must be a boolean.")
    return value


def _positive_integer(args: dict[str, object], name: str) -> int:
    """Read a positive issue number while excluding booleans.

    Returns
    -------
    int
        The supplied positive number.

    Raises
    ------
    ToolError
        If the value is absent, non-integer or less than one.
    """
    value = args.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError(HTTPStatus.BAD_REQUEST, f"'{name}' must be a positive integer.")
    if value < 1:
        raise ToolError(HTTPStatus.BAD_REQUEST, f"'{name}' must be a positive integer.")
    return value
