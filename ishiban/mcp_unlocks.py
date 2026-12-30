"""Expose the viewer's pure portfolio ranking over qualified open tasks."""

import asyncio
import typing as typ
from http import HTTPStatus

import msgspec

from ishiban.mcp_contract import Frame, Tool, ToolError
from ishiban.roadmap_unlocks import (
    MAX_GRAPH_EDGES,
    EdgeLimitError,
    OpenTask,
    Outlook,
    Ranking,
    rank_unlocks,
)

_NAME = {"type": "string", "minLength": 1, "maxLength": 256}
_TASK = {
    "type": "object",
    "additionalProperties": False,
    "required": ["id", "waiting", "isUnverified"],
    "properties": {
        "id": _NAME,
        "waiting": {"type": "array", "maxItems": 256, "items": _NAME},
        "isUnverified": {"type": "boolean"},
    },
}
_SCHEMA: Frame = {
    "type": "object",
    "additionalProperties": False,
    "required": ["tasks"],
    "properties": {
        "tasks": {"type": "array", "maxItems": 1024, "items": _TASK},
        "outlook": {"enum": list(typ.get_args(Outlook.__value__))},
    },
}


async def _rank(args: Frame) -> Frame:
    """Rank a bounded graph without fetching additional evidence.

    Returns
    -------
    dict
        Guaranteed and conditional unlocks for each candidate.
    """
    tasks = [
        OpenTask(
            str(row["id"]),
            frozenset(typ.cast("list[str]", row["waiting"])),
            bool(row["isUnverified"]),
        )
        for row in typ.cast("list[Frame]", args["tasks"])
    ]
    outlook = typ.cast("Outlook", args.get("outlook", "Immediate"))
    return msgspec.to_builtins(await rank_for_tool(tasks, outlook))


async def rank_for_tool(
    tasks: list[OpenTask], outlook: Outlook, *, edge_limit: int = MAX_GRAPH_EDGES
) -> Ranking:
    """Share off-loop ranking and safe errors between both MCP ranking tools.

    Returns
    -------
    Ranking
        Scores and leaders for the chosen outlook.

    Raises
    ------
    ToolError
        For repeated task identities or excessive prerequisite counts.
    """
    try:
        return await asyncio.to_thread(
            rank_unlocks, tasks, outlook, edge_limit=edge_limit
        )
    except EdgeLimitError as error:
        raise ToolError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, str(error)) from error
    except ValueError:
        raise ToolError(HTTPStatus.BAD_REQUEST, "Duplicate task identity.") from None


UNLOCKS = Tool(
    "roadmap_unlocks",
    "Rank open tasks with qualified IDs and outstanding prerequisite IDs. "
    "Mark incomplete evidence isUnverified.",
    _SCHEMA,
    _rank,
)
