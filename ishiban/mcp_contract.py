"""Describe callable application operations without importing a transport.

The MCP adapter publishes these contracts and validates inputs before calling
a handler. A handler receives data only and never a protocol session.
"""

import dataclasses as dc
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

type Frame = dict[str, object]


@dc.dataclass(frozen=True, slots=True)
class Tool:
    """Bind a named input schema to an operation such as a board snapshot."""

    name: str
    description: str
    schema: Frame
    invoke: cabc.Callable[[Frame], cabc.Awaitable[Frame]]
    writes: bool = dc.field(default=False, kw_only=True)


class ToolError(Exception):
    """Report a safe application rejection without exposing its underlying cause."""

    def __init__(self, status: int, message: str) -> None:
        """Preserve a stable status and client-safe explanation."""
        super().__init__(message)
        self.status = status
        self.message = message


def board_schema(**fields: object) -> Frame:
    """Require each field except those prefixed with an underscore.

    Returns
    -------
    dict
        A closed object schema, for example an optional search term.
    """
    return {
        "type": "object",
        "properties": {key.removeprefix("_"): value for key, value in fields.items()},
        "required": [key for key in fields if not key.startswith("_")],
        "additionalProperties": False,
    }
