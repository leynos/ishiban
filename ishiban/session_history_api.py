"""Serve visible history for one explicitly selected board revision.

Each outcome has its own status: 200 for messages or a verified empty history,
404 for an absent session or one without a registered owner, 409 after the
selection changes, 501 when the owner offers no history and 503 for an outage.
"""

import typing as typ

import falcon
import msgspec

from ishiban.inspector_api import requested_session_id
from ishiban.session_read_results import ReadStatus
from ishiban.turn_fields import encode_turn_fields

if typ.TYPE_CHECKING:
    from falcon import asgi

    from ishiban.session_conversations import Conversation, SessionConversations
    from ishiban.session_history import SessionHistoryReader
    from ishiban.session_read_results import ReadResult

_FAILURES: typ.Final = {
    ReadStatus.MISSING: (falcon.HTTP_404, "No history owner is registered."),
    ReadStatus.STALE: (falcon.HTTP_409, "The selected session changed."),
    ReadStatus.UNSUPPORTED: (falcon.HTTP_501, "This source offers no history."),
    ReadStatus.UNAVAILABLE: (falcon.HTTP_503, "Session history is unavailable."),
}


def _published(result: ReadResult[Conversation]) -> Conversation:
    """Unwrap a successful read or report its distinct failure.

    Returns
    -------
    Conversation
        For example, a verified empty history is a success.

    Raises
    ------
    falcon.HTTPError
        With the status assigned to this outcome.
    """
    if result.value is not None:
        return result.value
    status, description = _FAILURES.get(
        result.status, _FAILURES[ReadStatus.UNAVAILABLE]
    )
    raise falcon.HTTPError(status, description=description)


class SessionHistoryResource:
    """Translate owner-routed history into the board's public identities."""

    def __init__(
        self, reader: SessionHistoryReader, conversations: SessionConversations
    ) -> None:
        """Take the cache command and the query; never invoke a provider."""
        self._reader = reader
        self._conversations = conversations

    async def on_get(self, req: asgi.Request, resp: asgi.Response) -> None:
        """Serve a selection such as sessionId=child at revision 42.

        ``refresh=1`` drops the cached conversation before reading.

        Raises
        ------
        falcon.HTTPConflict
            When the request refers to a different workspace.
        """
        resp.set_header("Cache-Control", "no-store")
        session = requested_session_id(req, None)
        revision = req.get_param_as_int("revision", required=True, min_value=0)
        if req.get_param("workspaceId") != self._reader.workspace_id:
            raise falcon.HTTPConflict(description="The selected workspace changed.")
        if req.get_param("refresh") == "1":
            self._reader.forget(session, revision)
        result = await self._conversations.read(session, revision)
        conversation = _published(result)
        history, evidence = conversation.history, conversation.evidence
        resp.media = {
            "workspaceId": self._reader.workspace_id,
            "sessionId": history.session_id,
            "revision": revision,
            "total": history.total,
            "hasMore": history.has_more,
            "entries": msgspec.to_builtins(history.entries),
            "turnEvidence": {
                turn_id: encode_turn_fields(turn, include_empty_error=True)
                for turn_id, turn in evidence.facts.items()
            },
            "undecoratedTurnIds": evidence.undecorated,
        }
