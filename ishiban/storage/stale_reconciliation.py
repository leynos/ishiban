"""Commit targeted stale-active observations within the store's write fence.

``Store.reconcile_stale_observation`` delegates to
``StaleReconciliationOperations.reconcile_stale_observation`` here. The store
supplies the engine, the ``asyncio.Lock`` write lock, the journal writer and an
initialization probe through ``StaleReconciliationResources``, so this module
never owns those resources itself.

The operation runs under that write lock and one transaction: it reloads the
projection, rechecks the staleness guard and the execution watermark, and only
then appends one journal event. It returns ``Committed`` with the new cursor or
``Rejected`` with the fixed reason the write was declined.
"""

import dataclasses as dc
import typing as typ

import msgspec

from ishiban.domain import Envelope, ObservedSession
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
_UNINITIALIZED_STORE = "Store schema is not initialized for stale reconciliation."

type ReconcileRejectionReason = typ.Literal[
    "missing", "not_stale", "refused_preserved_evidence"
]


@dc.dataclass(frozen=True, slots=True)
class Committed:
    """A targeted observation replaced a still-stale projection."""

    cursor: int


@dc.dataclass(frozen=True, slots=True)
class Rejected:
    """A guarded write declined and left the winning projection intact."""

    reason: ReconcileRejectionReason


type ReconcileResult = Committed | Rejected

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncEngine

    from ishiban import domain
    from ishiban.storage import writer


@dc.dataclass(frozen=True, slots=True)
class ReconcileStamp:
    """Generation, watermark, and wall-clock timestamp for one reconcile event."""

    generation: int
    expected_activity_event_id: int
    observed_at: int


def build_reconcile_envelope(
    workspace_id: str,
    observed: ObservedSession,
    stamp: ReconcileStamp,
) -> Envelope:
    """Wrap one targeted persisted observation in a deduplicatable v1 envelope.

    Returns
    -------
    domain.Envelope
        Snapshot envelope with a deterministic per-generation stream identity.
    """
    stream_id = (
        f"reconcile:{stamp.generation}:{observed.session_id}"
        f":{stamp.expected_activity_event_id}"
    )
    return Envelope(
        version=1,
        stream_id=stream_id,
        sequence=1,
        observed_at=stamp.observed_at,
        workspace_id=workspace_id,
        type="snapshot",
        session_id=observed.session_id,
        session=observed,
    )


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
    ) -> ReconcileResult:
        """Atomically commit a persisted observation only while it stays stale.

        For example, a newer observer event committed during a targeted read
        makes this operation return a ``Rejected`` reason instead of
        overwriting that event.

        Returns
        -------
        ReconcileResult
            The new cursor, or the fixed reason the write was declined.

        Raises
        ------
        RuntimeError
            If schema initialization has not completed.
        """
        if not self.resources.is_initialized():
            raise RuntimeError(_UNINITIALIZED_STORE)
        observed = _validated_targeted_session(envelope, self.resources.workspace_id)
        async with (
            self.resources.write_lock,
            self.resources.engine.begin() as connection,
        ):
            previous = await load_session_projection(
                connection, self.resources.workspace_id, observed.session_id
            )
            if previous is None:
                return Rejected("missing")
            if not is_stale_active_projection(
                projection_evidence(previous),
                generation=generation,
                expected_activity_event_id=expected_activity_event_id,
            ):
                return Rejected("not_stale")
            preserved = reconcile_targeted_evidence(
                targeted_projection_evidence(previous), observed
            )
            if preserved is None:
                return Rejected("refused_preserved_evidence")
            guarded_envelope = msgspec.structs.replace(envelope, session=preserved)
            cursor = await self.resources.journal_writer.ingest(
                connection, ValidatedEnvelope(guarded_envelope, None), generation
            )
            return Committed(cursor)
