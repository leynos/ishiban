"""Bind Studio command operands to the same public parent choices as the UI."""

import asyncio
import typing as typ
from http import HTTPStatus

from ishiban.mcp_composer import COMPOSERS
from ishiban.mcp_contract import Frame, Tool, ToolError
from ishiban.session_registry import LEGACY_PROVIDER

if typ.TYPE_CHECKING:
    import collections.abc as cabc


def _upstream(row: Frame, board: Frame) -> object:
    """Resolve a primary root's identity only for the board workspace.

    Returns
    -------
    object
        A candidate upstream ID or None when the route is unproven.
    """
    if row.get("parentSessionId") or row.get("isPrimarySource") is False:
        return None
    if {"providerInstance", "navigation", "supportedActions"}.isdisjoint(row):
        return row.get("sessionId")
    route = row.get("navigation")
    if row.get("providerInstance") != LEGACY_PROVIDER or not isinstance(route, dict):
        return None
    key = "workspaceId" if route.get("kind") == "lody-native" else "workspaceSlug"
    if board.get(key) and route.get("workspace") == board[key]:
        return route.get("externalId")
    return None


def _selected(row: Frame, args: Frame) -> bool:
    """Match an active session of the selected repository.

    Returns
    -------
    bool
        Whether this row can supply a parent candidate.
    """
    if row.get("archived") or row.get("removed"):
        return False
    repository = str(row.get("repoFullName") or "").lower()
    return (
        row["sessionId"] == args["parentSessionId"]
        and repository == str(args["repository"]).lower()
    )


def command_arguments(args: Frame, board: Frame) -> Frame:
    """Replace a public parent with a proven upstream identity.

    Returns
    -------
    dict
        Validated command inputs without any public parent ID.

    Raises
    ------
    ToolError
        For a foreign workspace or a private field.
    """
    if "parentExternalId" in args or args["workspaceSlug"] != board.get(
        "workspaceSlug"
    ):
        raise ToolError(HTTPStatus.CONFLICT, "Invalid command scope.")
    if "parentSessionId" not in args:
        return args
    candidate = _parent(args, board)
    result = dict(args)
    del result["parentSessionId"]
    result["parentExternalId"] = candidate
    return result


def _parent(args: Frame, board: Frame) -> str:
    """Resolve the selected parent to an eligible command operand.

    Returns
    -------
    str
        The trusted provider's external identity.

    Raises
    ------
    ToolError
        When the parent is unavailable or unsafe as an operand.
    """
    for row in typ.cast("list[Frame]", board["sessions"]):
        if _selected(row, args):
            candidate = _upstream(row, board)
            if not isinstance(candidate, str) or not candidate:
                break
            if candidate.startswith("-") or candidate.strip() != candidate:
                break
            return candidate
    raise ToolError(HTTPStatus.CONFLICT, "Parent no longer eligible.")


def composer_tools(snapshot: cabc.Callable[[], cabc.Awaitable[Frame]]) -> list[Tool]:
    """Bind pure preview functions to the current public board.

    Returns
    -------
    list
        Text-only operations with no process execution capability.
    """

    def bind(name: str) -> Tool:
        """Adapt one synchronous composer.

        Returns
        -------
        Tool
            A command preview or prompt renderer.
        """
        description, schema, handler = COMPOSERS[name]

        async def render(args: Frame) -> Frame:
            """Resolve parent scope before rendering.

            Returns
            -------
            dict
                Copy-ready text and any preview metadata.

            Raises
            ------
            ToolError
                For invalid input.
            """
            if name == "studio.render_lody_command":
                args = command_arguments(args, await snapshot())
            try:
                return await asyncio.to_thread(handler, args)
            except ValueError:
                raise ToolError(
                    HTTPStatus.BAD_REQUEST, "Invalid preview input."
                ) from None

        return Tool(name, description, schema, render)

    return [bind(name) for name in COMPOSERS]
