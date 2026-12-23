"""Read bounded visible history through one workspace's Lody command.

The adapter owns the argument vector, output limits and wire format. It
verifies the upstream workspace, which its caller cannot see, and returns facts
that still carry the upstream session identity.
"""

import functools
import re
import typing as typ

import msgspec

from ishiban.history_facts import (
    MAX_HISTORY_ENTRIES,
    HistoryMessage,
    SessionHistory,
    is_valid_history,
)
from ishiban.lody import ReadLimits, read_json_object
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

MAX_HISTORY_BYTES = 4 * 1024 * 1024
HISTORY_TIMEOUT_SECONDS = 30.0
# Reject blank and padded values, and any that the CLI could read as an option.
_LITERAL_ARGUMENT = re.compile(r"[^\s-](?:.*\S)?", re.DOTALL)

type HistoryRunner = cabc.Callable[[tuple[str, ...]], cabc.Awaitable[bytes]]

_run_history = functools.partial(
    read_json_object,
    limits=ReadLimits(
        MAX_HISTORY_BYTES, HISTORY_TIMEOUT_SECONDS, allow_transport_logs=True
    ),
)


class HistoryResponse(msgspec.Struct, rename="camel"):
    """Decode the public session history response, excluding extra fields.

    Current Lody releases always report ``hasMore`` and report ``total`` only for
    sessions on this machine. Earlier ones report ``total`` alone.
    """

    ok: bool
    workspace_id: str
    session_id: str
    returned: int
    entries: tuple[HistoryMessage, ...]
    has_more: bool | None = None
    total: int | None = None


def _omits_messages(response: HistoryResponse) -> bool:
    """Decide whether the reply leaves out older messages.

    Returns
    -------
    bool
        For example, 250 returned of 300 leaves out 50.

    Raises
    ------
    ProtocolError
        If the reply gives neither ``hasMore`` nor ``total``.
    """
    if response.has_more is not None:
        return response.has_more
    if response.total is None:
        message = "Unbounded session history."
        raise ProtocolError(message)
    return response.total > response.returned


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
    history = SessionHistory(
        response.session_id,
        response.total,
        response.entries,
        _omits_messages(response),
    )
    if len(response.entries) != response.returned or not is_valid_history(
        history, session_id
    ):
        message = "Inconsistent session history."
        raise ProtocolError(message)
    return history


class LodyHistoryReader:
    """Bind history reads to one upstream workspace and its CLI selector."""

    def __init__(
        self,
        workspace_id: str,
        selector: str,
        *,
        runner: HistoryRunner = _run_history,
    ) -> None:
        """Keep the expected identity separate from the CLI argument.

        For example, ``LodyHistoryReader("w1", "leynos")`` addresses the
        ``leynos`` selector and accepts replies for ``w1`` only. The default
        runner starts the bounded CLI process.
        """
        self._workspace_id = workspace_id
        self._selector = selector
        self._runner = runner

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
        raw = await self._runner((
            "session",
            "history",
            session_id,
            "--workspace",
            self._selector,
            "--limit",
            str(MAX_HISTORY_ENTRIES),
            "--json",
        ))
        response = msgspec.json.decode(raw, type=HistoryResponse)
        return history_facts(response, self._workspace_id, session_id)
