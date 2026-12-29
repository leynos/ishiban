"""Expose the viewer's pure portfolio ranking over qualified open tasks."""

import asyncio
import typing as typ
from http import HTTPStatus

import msgspec

from ishiban.mcp_contract import Frame, Tool, ToolError
from ishiban.roadmap_unlocks import OpenTask, Outlook, rank_unlocks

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

    Raises
    ------
    ToolError
        For repeated public task identities.
    """
    tasks = [
        OpenTask(
            str(row["id"]),
            frozenset(typ.cast("list[str]", row["waiting"])),
            bool(row["isUnverified"]),
        )
        for row in typ.cast("list[Frame]", args["tasks"])
    ]
    try:
        result = await asyncio.to_thread(
            rank_unlocks, tasks, typ.cast("Outlook", args.get("outlook", "Immediate"))
        )
    except ValueError:
        raise ToolError(HTTPStatus.BAD_REQUEST, "Duplicate task identity.") from None
    return msgspec.to_builtins(result)


UNLOCKS = Tool(
    "roadmap_unlocks",
    "Rank open tasks with qualified IDs and outstanding prerequisite IDs. "
    "Mark incomplete evidence isUnverified.",
    _SCHEMA,
    _rank,
)
