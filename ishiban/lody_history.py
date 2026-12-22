"""Read bounded visible history through one workspace's Lody command.

The adapter owns the argument vector, output limits and wire format. It
verifies the upstream workspace, which its caller cannot see, and returns facts
that still carry the upstream session identity.
"""

import re

import msgspec

from ishiban.history_facts import (
    MAX_HISTORY_ENTRIES,
    HistoryMessage,
    SessionHistory,
    is_valid_history,
)
from ishiban.lody import ReadLimits, read_json_object
from ishiban.protocol import ProtocolError

MAX_HISTORY_BYTES = 4 * 1024 * 1024
HISTORY_TIMEOUT_SECONDS = 30.0
# Reject blank and padded values, and any that the CLI could read as an option.
_LITERAL_ARGUMENT = re.compile(r"[^\s-](?:.*\S)?", re.DOTALL)


class HistoryResponse(msgspec.Struct, rename="camel"):
    """Decode the public session history response, excluding extra fields."""

    ok: bool
    workspace_id: str
    session_id: str
    total: int
    returned: int
    entries: tuple[HistoryMessage, ...]


def history_facts(
    response: HistoryResponse, workspace_id: str, session_id: str
) -> SessionHistory:
    """Reject a foreign or inconsistent response before exposing its text.

    Returns
    -------
    SessionHistory
        For example, 250 bounded messages for the requested session.

    Raises
    ------
    ProtocolError
        For foreign identities, inconsistent counts or oversized messages.
    """
    if not response.ok or response.workspace_id != workspace_id:
        message = "Foreign session history."
        raise ProtocolError(message)
    history = SessionHistory(response.session_id, response.total, response.entries)
    if len(response.entries) != response.returned or not is_valid_history(
        history, session_id
    ):
        message = "Inconsistent session history."
        raise ProtocolError(message)
    return history


class LodyHistoryReader:
    """Bind history reads to one upstream workspace and its CLI selector."""

    def __init__(self, workspace_id: str, selector: str) -> None:
        """Keep the expected identity separate from the CLI argument.

        For example, ``LodyHistoryReader("w1", "leynos")`` addresses the
        ``leynos`` selector and accepts replies for ``w1`` only.
        """
        self._workspace_id = workspace_id
        self._selector = selector

    async def read(self, session_id: str, _revision: int) -> SessionHistory:
        """Read the newest visible messages for one upstream session.

        Returns
        -------
        SessionHistory
            Verified messages in provider order.

        Raises
        ------
        ProtocolError
            If the identity cannot be passed literally or the reply is invalid.
        """
        if _LITERAL_ARGUMENT.fullmatch(session_id) is None:
            message = "Invalid upstream session identity."
            raise ProtocolError(message)
        raw = await read_json_object(
            (
                "session",
                "history",
                session_id,
                "--workspace",
                self._selector,
                "--limit",
                str(MAX_HISTORY_ENTRIES),
                "--json",
            ),
            limits=ReadLimits(
                MAX_HISTORY_BYTES, HISTORY_TIMEOUT_SECONDS, allow_transport_logs=True
            ),
        )
        response = msgspec.json.decode(raw, type=HistoryResponse)
        return history_facts(response, self._workspace_id, session_id)
