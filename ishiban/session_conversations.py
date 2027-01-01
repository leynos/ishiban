"""Publish one selected conversation only while its selection still holds.

``SessionConversations`` reads visible history, joins the retained turn facts
and then rechecks the board revision and the source connection. A conversation
value exists only after that recheck passes, so a caller cannot publish an
unconfirmed one. The HTTP adapter maps the outcome to a response.
"""

import asyncio
import dataclasses as dc
import typing as typ

from ishiban.domain import StorageUnavailableError
from ishiban.session_read_results import ReadResult, ReadStatus

if typ.TYPE_CHECKING:
    from ishiban.history_facts import SessionHistory, TurnEvidence
    from ishiban.session_history import SessionHistoryReader
    from ishiban.session_read_results import ReadEvents


class TurnEvidenceReader(typ.Protocol):
    """Join retained turn facts within one session revision."""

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


@dc.dataclass(frozen=True, slots=True)
class Conversation:
    """Pair confirmed visible history with the turn facts that decorate it."""

    history: SessionHistory
    evidence: TurnEvidence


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


def _rejected(result: ReadResult[SessionHistory]) -> ReadResult[Conversation]:
    """Carry an outcome without a value over to the conversation read.

    Returns
    -------
    ReadResult[Conversation]
        For example, a stale selection keeps its status and reason.
    """
    return ReadResult(
        result.status,
        result.basis,
        failure_category=result.failure_category,
        reason=result.reason,
    )


class SessionConversations:
    """Join history to retained turns behind one publication fence."""

    def __init__(
        self,
        reader: SessionHistoryReader,
        turn_evidence: TurnEvidenceReader,
        *,
        events: ReadEvents,
    ) -> None:
        """Keep the two read ports, never a provider or a database.

        For example, ``SessionConversations(reader, store.turn_evidence,
        events=events)`` serves the history route.
        """
        self._reader = reader
        self._turn_evidence = turn_evidence
        self._events = events

    async def read(self, session_id: str, revision: int) -> ReadResult[Conversation]:
        """Read the conversation for one exact board revision.

        Returns
        -------
        ReadResult[Conversation]
            A value only when the revision and connection still match after
            the turn facts were joined. For example, unreadable retained
            turns make the read unavailable.
        """
        try:
            async with asyncio.timeout(self._reader.deadline_seconds):
                return await self._joined(session_id, revision)
        except TimeoutError as error:
            self._events.history_failure(self._reader.workspace_id, session_id, error)
            return ReadResult(ReadStatus.UNAVAILABLE, revision, reason="deadline")

    async def _joined(self, session_id: str, revision: int) -> ReadResult[Conversation]:
        """Withhold visible history until the final selection check succeeds.

        Returns
        -------
        ReadResult[Conversation]
            Confirmed evidence or a rejection without a partial value.
        """
        result = await self._reader.read(session_id, revision)
        if result.value is None:
            return _rejected(result)
        evidence = await self._evidence(session_id, revision, result.value)
        if evidence is None:
            return ReadResult(ReadStatus.UNAVAILABLE, revision)
        confirmed = await self._reader.confirm(session_id, revision, result)
        if confirmed.value is None:
            return _rejected(confirmed)
        return ReadResult(
            confirmed.status,
            confirmed.basis,
            Conversation(confirmed.value, evidence),
            generation=confirmed.generation,
        )

    async def _evidence(
        self, session_id: str, revision: int, history: SessionHistory
    ) -> TurnEvidence | None:
        """Join retained turns, reporting a storage fault or a limit.

        Returns
        -------
        TurnEvidence or None
            For example, a conversation without turn IDs gets no facts.
            ``None`` means that the retained turns could not be read.
        """
        try:
            evidence = await self._turn_evidence.read(
                session_id, revision, _visible_turn_ids(history)
            )
        except StorageUnavailableError as error:
            self._events.evidence_failure(self._reader.workspace_id, session_id, error)
            return None
        if evidence.limit is not None:
            self._events.evidence_limited(evidence.limit)
        return evidence
