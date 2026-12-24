"""Serve visible history for one explicitly selected board revision.

Each outcome has its own status: 200 for messages or a verified empty history,
404 for an absent session or one without a registered owner, 409 after the
selection changes, 501 when the owner offers no history and 503 for an outage.
"""

import typing as typ

import falcon
import msgspec

from ishiban.domain import StorageUnavailableError
from ishiban.inspector_api import requested_session_id
from ishiban.session_read_results import ReadStatus
from ishiban.turn_fields import encode_turn_fields

if typ.TYPE_CHECKING:
    from falcon import asgi

    from ishiban.history_facts import SessionHistory, TurnEvidence
    from ishiban.session_history import SessionHistoryReader
    from ishiban.session_read_results import ReadEvents, ReadResult

_FAILURES: typ.Final = {
    ReadStatus.MISSING: (falcon.HTTP_404, "No history owner is registered."),
    ReadStatus.STALE: (falcon.HTTP_409, "The selected session changed."),
    ReadStatus.UNSUPPORTED: (falcon.HTTP_501, "This source offers no history."),
    ReadStatus.UNAVAILABLE: (falcon.HTTP_503, "Session history is unavailable."),
}


class TurnEvidenceReader(typ.Protocol):
    """Join retained public turn facts within one session revision."""

    async def read(
        self, session_id: str, revision: int, turn_ids: frozenset[str]
    ) -> TurnEvidence:
        """Return exact matches and the IDs that must stay undecorated.

        Raises
        ------
        StorageUnavailableError
            If the retained turns cannot be read.
        """
        ...


def _visible_turn_ids(history: SessionHistory) -> frozenset[str]:
    """Collect the explicit turn IDs that visible authors carry.

    Returns
    -------
    frozenset[str]
        For example, messages without an author contribute nothing.
    """
    return frozenset(
        entry.author.turn_id
        for entry in history.entries
        if entry.author is not None and entry.author.turn_id is not None
    )


def _published(result: ReadResult[SessionHistory]) -> SessionHistory:
    """Unwrap a successful read or report its distinct failure.

    Returns
    -------
    SessionHistory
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
        self,
        reader: SessionHistoryReader,
        turn_evidence: TurnEvidenceReader,
        *,
        events: ReadEvents,
    ) -> None:
        """Retain readers only; for example, never invoke a provider directly."""
        self._events = events
        self._reader = reader
        self._turn_evidence = turn_evidence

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
        result = await self._reader.read(session, revision)
        history = _published(result)
        evidence = await self._evidence(session, revision, history)
        _published(await self._reader.confirm(session, revision, result))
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
            "ambiguousTurnIds": evidence.undecorated,
        }

    async def _evidence(
        self, session_id: str, revision: int, history: SessionHistory
    ) -> TurnEvidence:
        """Join retained turns, or report the read as unavailable.

        Returns
        -------
        TurnEvidence
            For example, a conversation without turn IDs gets no facts.

        Raises
        ------
        falcon.HTTPServiceUnavailable
            When the retained turns cannot be read.
        """
        try:
            evidence = await self._turn_evidence.read(
                session_id, revision, _visible_turn_ids(history)
            )
        except StorageUnavailableError as error:
            self._events.evidence_failure(self._reader.workspace_id, session_id, error)
            raise falcon.HTTPServiceUnavailable(
                description="Session history is unavailable."
            ) from error
        if evidence.limit is not None:
            self._events.evidence_limited(evidence.limit)
        return evidence
