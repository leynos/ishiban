"""Commit targeted stale-active observations within the store's write fence."""

import abc
import typing as typ

from ishiban.runtime_evidence import is_stale_active_projection
from ishiban.storage.journal_writer import ValidatedEnvelope
from ishiban.storage.projection_writer import load_session_projection

if typ.TYPE_CHECKING:
    import asyncio

    from sqlalchemy.ext.asyncio import AsyncEngine

    from ishiban.domain import Envelope
    from ishiban.storage.writer import JournalWriter


class StaleReconciliationOperations(abc.ABC):
    """Add only watermark-guarded reconciliation to the workspace store."""

    workspace_id: str
    _engine: AsyncEngine
    _write_lock: asyncio.Lock
    _writer: JournalWriter

    @abc.abstractmethod
    def _require_initialized(self) -> None:
        """Reject a write before schema initialization."""

    async def reconcile_stale_observation(
        self,
        envelope: Envelope,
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

        Raises
        ------
        ValueError
            If the envelope names a foreign workspace or lacks persisted data.
        """
        self._require_initialized()
        observed = envelope.session
        if envelope.workspace_id != self.workspace_id or observed is None:
            raise ValueError
        if observed.source != "persisted":
            raise ValueError
        async with self._write_lock, self._engine.begin() as connection:
            previous = await load_session_projection(
                connection, self.workspace_id, observed.session_id
            )
            if not is_stale_active_projection(
                previous,
                generation=generation,
                expected_activity_event_id=expected_activity_event_id,
            ):
                return None
            return await self._writer.ingest(
                connection, ValidatedEnvelope(envelope, None), generation
            )
