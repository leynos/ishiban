"""Commit targeted stale-active observations within the store's write fence."""

import dataclasses as dc
import typing as typ

import msgspec

from ishiban.runtime_evidence import (
    is_stale_active_projection,
    reconcile_targeted_evidence,
)
from ishiban.storage.journal_writer import ValidatedEnvelope
from ishiban.storage.projection_evidence import (
    projection_evidence,
    targeted_projection_evidence,
)
from ishiban.storage.projection_writer import load_session_projection

_INVALID_TARGETED_ENVELOPE = "Invalid targeted stale-active envelope."

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc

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


@dc.dataclass(frozen=True, slots=True)
class StaleReconciliationResources:
    """Explicitly injected store write fence and initialization state."""

    workspace_id: str
    engine: AsyncEngine
    write_lock: asyncio.Lock
    journal_writer: writer.JournalWriter
    is_initialized: cabc.Callable[[], bool]


class StaleReconciliationOperations:
    """Commit targeted evidence through an injected store write fence."""

    def __init__(self, resources: StaleReconciliationResources) -> None:
        """Bind the store's engine, lock, writer, and initialization state."""
        self.resources = resources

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

        Raises
        ------
        RuntimeError
            If schema initialization has not completed.
        """
        if not self.resources.is_initialized():
            raise RuntimeError
        observed = _validated_targeted_session(envelope, self.resources.workspace_id)
        async with (
            self.resources.write_lock,
            self.resources.engine.begin() as connection,
        ):
            previous = await load_session_projection(
                connection, self.resources.workspace_id, observed.session_id
            )
            if previous is None or not is_stale_active_projection(
                projection_evidence(previous),
                generation=generation,
                expected_activity_event_id=expected_activity_event_id,
            ):
                return None
            preserved = reconcile_targeted_evidence(
                targeted_projection_evidence(previous), observed
            )
            if preserved is None:
                return None
            guarded_envelope = msgspec.structs.replace(envelope, session=preserved)
            return await self.resources.journal_writer.ingest(
                connection, ValidatedEnvelope(guarded_envelope, None), generation
            )
