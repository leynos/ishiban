"""Commit three collector-owned quiet enrichment operations.

Targeted stale reconciliation, unknown-activity backfill and session recency
share ``StoreEnrichment``'s write lock and transaction. The guards in
``ishiban.storage.projection_evidence`` reject changed execution and message
evidence before a write. ``ishiban.storage.store`` exposes this transaction
owner as ``store.enrichment``.
"""

import contextlib as ctx
import dataclasses as dc
import typing as typ

import msgspec
import sqlalchemy as sa

import ishiban.storage.projection_evidence as stored
from ishiban.runtime_evidence import (
    RecencyUpdate,
    is_stale_active_projection,
    reconcile_targeted_evidence,
)
from ishiban.storage.enrichment_commit import finish_enrichment_commit
from ishiban.storage.journal_writer import JournalEvent, ValidatedEnvelope, insert_event
from ishiban.storage.models import collector_state, source_events
from ishiban.storage.projection_writer import load_session_projection
from ishiban.storage.projections import apply_quiet_activity, apply_recency
from ishiban.storage.serialization import utc_timestamp

_INVALID_TARGETED_ENVELOPE = "Invalid targeted stale-active envelope."

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

    from ishiban.domain import Envelope, ObservedSession
    from ishiban.storage.writer import JournalWriter


@dc.dataclass(frozen=True, slots=True)
class WatermarkObservation:
    """One targeted persisted observation guarded by its expected watermark."""

    envelope: Envelope
    generation: int
    expected_activity_event_id: int
    expected_enrichment_fence_id: int | None = None


async def write_stale_reconciliation(
    connection: AsyncConnection,
    writer: JournalWriter,
    observation: WatermarkObservation,
) -> int | None:
    """Atomically ingest a targeted persisted observation if still stale.

    Returns
    -------
    int or None
        The new local journal cursor, or ``None`` if no longer stale.

    Raises
    ------
    ValueError
        If the targeted envelope lacks synchronized persisted evidence.
    """
    envelope = observation.envelope
    try:
        observed = _validated_persisted_observation(writer.workspace_id, envelope)
    except ValueError:
        raise ValueError(_INVALID_TARGETED_ENVELOPE) from None
    if observed.freshness != "synced":
        raise ValueError(_INVALID_TARGETED_ENVELOPE)
    previous = await load_session_projection(
        connection, writer.workspace_id, observed.session_id
    )
    state = await connection.scalar(
        sa.select(collector_state.c.state).where(
            collector_state.c.workspace_id == writer.workspace_id
        )
    )
    if previous is None or not is_stale_active_projection(
        stored.projection_evidence(previous),
        catalogue_target=observed.state
        if observed.state in {"running", "waiting"}
        and previous.get("state") != observed.state
        else None,
        generation=None if state == "disconnected" else observation.generation,
        expected_activity_event_id=observation.expected_activity_event_id,
    ):
        return None
    envelope = _preserved_targeted_envelope(envelope, observed, previous)
    if envelope is None:
        return None
    validated = ValidatedEnvelope(envelope, is_targeted=True)
    return await writer.ingest(connection, validated, observation.generation)


async def _require_current_generation(
    connection: AsyncConnection, workspace_id: str, generation: int
) -> None:
    """Reject writes from a superseded collector generation.

    Raises
    ------
    RuntimeError
        If the workspace collector row was not initialized.
    ValueError
        If ``generation`` does not match the active collector generation.
    """
    current = await connection.scalar(
        sa.select(collector_state.c.generation).where(
            collector_state.c.workspace_id == workspace_id
        )
    )
    if current is None:
        raise RuntimeError
    if int(current) != generation:
        raise ValueError


async def _duplicate_cursor(
    connection: AsyncConnection, workspace_id: str, envelope: Envelope
) -> int | None:
    """Return the existing cursor for a previously committed enrichment stream.

    Returns
    -------
    int or None
        Existing journal cursor when ``(stream_id, sequence)`` was already saved.
    """
    value = await connection.scalar(
        sa.select(source_events.c.id).where(
            source_events.c.workspace_id == workspace_id,
            source_events.c.stream_id == envelope.stream_id,
            source_events.c.sequence == envelope.sequence,
        )
    )
    return int(value) if value is not None else None


def _validated_persisted_observation(
    workspace_id: str, envelope: Envelope
) -> ObservedSession:
    """Validate the workspace and persisted source for an enrichment envelope.

    Returns
    -------
    ObservedSession
        Verified persisted observation ready for a guarded commit.

    Raises
    ------
    ValueError
        If the envelope belongs to another workspace or lacks persisted evidence.
    """
    observed = envelope.session
    if envelope.workspace_id != workspace_id or observed is None:
        raise ValueError
    if observed.source != "persisted":
        raise ValueError
    return observed


def _validated_unknown_observation(
    workspace_id: str, envelope: Envelope
) -> ObservedSession:
    """Require concrete activity after the shared persisted-envelope validation.

    Returns
    -------
    ObservedSession
        Persisted observation with a known activity state.

    Raises
    ------
    ValueError
        If the envelope lacks concrete persisted activity.
    """
    observed = _validated_persisted_observation(workspace_id, envelope)
    if observed.state == "unknown" or observed.freshness != "synced":
        raise ValueError
    return observed


def _preserved_targeted_envelope(
    envelope: Envelope, observed: ObservedSession, previous: dict[str, object]
) -> Envelope | None:
    """Keep committed metadata and failure evidence during a targeted write.

    Returns
    -------
    Envelope or None
        A safely reconciled observation, or ``None`` when it would erase a failure.

    """
    preserved = reconcile_targeted_evidence(
        stored.targeted_projection_evidence(previous), observed
    )
    return msgspec.structs.replace(envelope, session=preserved) if preserved else None


async def write_unknown_activity_enrichment(
    connection: AsyncConnection,
    workspace_id: str,
    observation: WatermarkObservation,
) -> int | None:
    """Atomically backfill an unknown session with quiet persisted evidence.

    A live event resolving the session or advancing its execution watermark
    returns ``None`` without modifying the projection.

    Returns
    -------
    int or None
        New or deduplicated journal cursor, or ``None`` when no longer unknown.
    """
    envelope = observation.envelope
    observed = _validated_unknown_observation(workspace_id, envelope)
    duplicate = await _duplicate_cursor(connection, workspace_id, envelope)
    if duplicate is not None:
        return duplicate
    await _require_current_generation(connection, workspace_id, observation.generation)
    previous = stored.at_expected_enrichment_fence(
        await load_session_projection(connection, workspace_id, observed.session_id),
        observation.expected_activity_event_id,
        observation.expected_enrichment_fence_id,
    )
    if previous is None or previous.get("state") != "unknown":
        return None
    envelope = _preserved_targeted_envelope(envelope, observed, previous)
    if envelope is None:
        return None
    observed = _validated_unknown_observation(workspace_id, envelope)
    projection = apply_quiet_activity(
        previous, observed, observation.generation, envelope.observed_at
    )
    has_new_execution = any(
        previous.get(field) != projection.get(field)
        for field in ("state", "latestTurn", "activeTurns")
    )
    event_id = await insert_event(
        connection,
        workspace_id,
        JournalEvent(
            source="lody.enrich",
            event_type="activity.enriched",
            stream_id=envelope.stream_id,
            sequence=envelope.sequence,
            session_id=observed.session_id,
            observed_at=envelope.observed_at,
            payload=envelope,
            received_at=utc_timestamp(),
        ),
    )
    projection["lastEventId"] = event_id
    if has_new_execution:
        projection["lastActivityEventId"] = event_id
        projection["recencyChecked"] = False
    return await finish_enrichment_commit(
        connection, workspace_id, projection, save_turns=True
    )


async def write_session_recency(
    connection: AsyncConnection,
    workspace_id: str,
    update: RecencyUpdate,
) -> int | None:
    """Persist confirmed family recency only when unchanged execution matches.

    Returns
    -------
    int or None
        New journal cursor, or ``None`` on a no-op or moved execution watermark.
    """
    await _require_current_generation(connection, workspace_id, update.generation)
    previous = stored.at_expected_enrichment_fence(
        await load_session_projection(connection, workspace_id, update.session_id),
        update.expected_activity_event_id,
        update.expected_enrichment_fence_id,
    )
    if previous is None:
        return None
    if not stored.recency_message_basis_matches(previous, update):
        return None
    if not stored.recency_message_revision_matches(previous, update):
        return None
    projection = apply_recency(
        previous,
        latest_history_at=update.latest_history_at,
        activity_event_id=update.expected_activity_event_id,
        message_at=update.message_at,
    )
    if projection == previous:
        return None

    event_id = await insert_event(
        connection,
        workspace_id,
        JournalEvent(
            source="lody.enrich",
            event_type="recency.enriched",
            session_id=update.session_id,
            payload={
                "latestHistoryAt": update.latest_history_at,
                "recencyActivityEventId": update.expected_activity_event_id,
                "recencyCheckedMessageAt": update.message_at,
            },
            received_at=utc_timestamp(),
        ),
    )
    projection["lastEventId"] = event_id
    return await finish_enrichment_commit(connection, workspace_id, projection)


@dc.dataclass(frozen=True, slots=True)
class StoreEnrichment:
    """Bundle store transaction primitives for quiet enrichment commits."""

    engine: AsyncEngine
    write_lock: asyncio.Lock
    writer: JournalWriter
    require_initialized: cabc.Callable[[], None]

    @ctx.asynccontextmanager
    async def transaction(self) -> cabc.AsyncIterator[AsyncConnection]:
        """Yield one initialized write transaction under the store's shared lock.

        Yields
        ------
        AsyncConnection
            Connection scoped to one guarded enrichment commit.
        """
        self.require_initialized()
        async with self.write_lock, self.engine.begin() as connection:
            yield connection


async def reconcile_stale_observation(
    store_enrichment: StoreEnrichment,
    envelope: Envelope,
    generation: int,
    *,
    expected_activity_event_id: int,
) -> int | None:
    """Atomically commit a targeted persisted observation if still stale.

    Returns
    -------
    int or None
        The new local journal cursor, or ``None`` if no longer stale.
    """
    observation = WatermarkObservation(
        envelope=envelope,
        generation=generation,
        expected_activity_event_id=expected_activity_event_id,
    )
    async with store_enrichment.transaction() as connection:
        return await write_stale_reconciliation(
            connection, store_enrichment.writer, observation
        )


async def enrich_unknown_activity(
    store_enrichment: StoreEnrichment,
    observation: WatermarkObservation,
) -> int | None:
    """Backfill an unknown session quietly while its watermark is unchanged.

    Returns
    -------
    int or None
        New or deduplicated cursor, or ``None`` if already resolved or moved.
    """
    async with store_enrichment.transaction() as connection:
        return await write_unknown_activity_enrichment(
            connection, store_enrichment.writer.workspace_id, observation
        )


async def record_session_recency(
    store_enrichment: StoreEnrichment,
    update: RecencyUpdate,
) -> int | None:
    """Persist confirmed family recency quietly when the watermark matches.

    Returns
    -------
    int or None
        The new local cursor, or ``None`` on a no-op or moved execution.
    """
    async with store_enrichment.transaction() as connection:
        return await write_session_recency(
            connection, store_enrichment.writer.workspace_id, update
        )
