"""Commit targeted stale-active observations within the store's write fence."""

import abc
import typing as typ

import msgspec

from ishiban.runtime_evidence import is_stale_active_projection
from ishiban.storage.journal_writer import ValidatedEnvelope
from ishiban.storage.projection_evidence import projection_evidence
from ishiban.storage.projection_writer import load_session_projection

_INVALID_TARGETED_ENVELOPE = "Invalid targeted stale-active envelope."

if typ.TYPE_CHECKING:
    import asyncio

    from sqlalchemy.ext.asyncio import AsyncEngine

    from ishiban import domain
    from ishiban.storage import writer


def _validated_targeted_session(
    envelope: domain.Envelope, workspace_id: str
) -> domain.ObservedSession:
    """Require one synced persisted session for a targeted store write.

    For example, a foreign workspace or metadata-only read cannot replace an
    older execution projection.

    Returns
    -------
    domain.ObservedSession
        The validated targeted session from the envelope.

    Raises
    ------
    ValueError
        If the workspace, session or persisted freshness is invalid.
    """
    observed = envelope.session
    if envelope.workspace_id != workspace_id or observed is None:
        raise ValueError(_INVALID_TARGETED_ENVELOPE)
    if (observed.source, observed.freshness) != ("persisted", "synced"):
        raise ValueError(_INVALID_TARGETED_ENVELOPE)
    return observed


def _would_erase_failed_turn(
    observed: domain.ObservedSession, previous: dict[str, object]
) -> bool:
    """Reject an incomplete targeted read before it erases a proven failure.

    For example, a synced idle result without a latest turn cannot replace a
    stored failed latest turn.

    Returns
    -------
    bool
        Whether the stored failed turn lacks a replacement in the observation.
    """
    if observed.latest_turn is not None:
        return False
    previous_turn = previous.get("latestTurn")
    return isinstance(previous_turn, dict) and previous_turn.get("state") == "failed"


class StaleReconciliationOperations(abc.ABC):
    """Add only watermark-guarded reconciliation to the workspace store."""

    workspace_id: str
    _engine: AsyncEngine
    _write_lock: asyncio.Lock
    _writer: writer.JournalWriter

    @abc.abstractmethod
    def _require_initialized(self) -> None:
        """Reject a write before schema initialization."""

    async def reconcile_stale_observation(
        self,
        envelope: domain.Envelope,
        generation: int,
        *,
        expected_activity_event_id: int,
    ) -> int | None:
        """Atomically commit a persisted observation only while it stays stale.

        For example, a newer observer event committed during a targeted read
        makes this operation return ``None`` without overwriting that event.

        Returns
        -------
        int or None
            New journal cursor, or ``None`` when the projection is no longer stale.
        """
        self._require_initialized()
        observed = _validated_targeted_session(envelope, self.workspace_id)
        async with self._write_lock, self._engine.begin() as connection:
            previous = await load_session_projection(
                connection, self.workspace_id, observed.session_id
            )
            if previous is None or not is_stale_active_projection(
                projection_evidence(previous),
                generation=generation,
                expected_activity_event_id=expected_activity_event_id,
            ):
                return None
            if _would_erase_failed_turn(observed, previous):
                return None
            preserved = self._preserve_metadata(observed, previous)
            guarded_envelope = msgspec.structs.replace(envelope, session=preserved)
            return await self._writer.ingest(
                connection, ValidatedEnvelope(guarded_envelope, None), generation
            )

    @staticmethod
    def _preserve_metadata(
        observed: domain.ObservedSession, previous: dict[str, object]
    ) -> domain.ObservedSession:
        """Keep current metadata while a targeted read supplies only runtime facts.

        Returns
        -------
        domain.ObservedSession
            Synced runtime evidence with the latest committed metadata fields.
        """
        machine_id = previous.get("machineId")
        title = previous.get("title")
        archived = previous.get("archived")
        return msgspec.structs.replace(
            observed,
            machine_id=machine_id
            if isinstance(machine_id, str)
            else observed.machine_id,
            title=title if isinstance(title, str) else observed.title,
            archived=archived if isinstance(archived, bool) else observed.archived,
        )
