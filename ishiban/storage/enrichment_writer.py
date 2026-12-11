"""Transactional journal writers for collector-owned quiet enrichment."""

import dataclasses as dc
import typing as typ

import sqlalchemy as sa

from ishiban.runtime_evidence import (
    is_stale_active_projection,
    projection_activity_watermark,
)
from ishiban.storage.journal_writer import (
    JournalEvent,
    ValidatedEnvelope,
    finish_event,
    insert_event,
)
from ishiban.storage.models import collector_state, source_events
from ishiban.storage.projection_writer import (
    load_session_projection,
    save_session_projection,
    save_turn_projections,
)
from ishiban.storage.projections import apply_quiet_activity, apply_recency
from ishiban.storage.serialization import utc_timestamp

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
        If the envelope names a different workspace or lacks persisted data.
    """
    envelope = observation.envelope
    observed = envelope.session
    if envelope.workspace_id != writer.workspace_id or observed is None:
        raise ValueError
    if observed.source != "persisted":
        raise ValueError
    previous = await load_session_projection(
        connection, writer.workspace_id, observed.session_id
    )
    if not is_stale_active_projection(
        previous,
        generation=observation.generation,
        expected_activity_event_id=observation.expected_activity_event_id,
    ):
        return None
    return await writer.ingest(
        connection, ValidatedEnvelope(envelope, None), observation.generation
    )


@dc.dataclass(frozen=True, slots=True)
class RecencyUpdate:
    """Validated collector recency probe outcome for one session watermark."""

    session_id: str
    latest_history_at: str | None
    expected_activity_event_id: int
    generation: int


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


def _validated_unknown_observation(
    workspace_id: str, envelope: Envelope
) -> ObservedSession:
    """Validate that an enrichment envelope carries concrete persisted activity.

    Returns
    -------
    ObservedSession
        Verified persisted observation ready for watermark-guarded commit.

    Raises
    ------
    ValueError
        If the envelope belongs to another workspace or lacks concrete evidence.
    """
    observed = envelope.session
    if envelope.workspace_id != workspace_id or observed is None:
        raise ValueError
    if observed.source != "persisted" or observed.state == "unknown":
        raise ValueError
    return observed


async def _finish_enrichment_commit(
    connection: AsyncConnection,
    workspace_id: str,
    projection: dict[str, object],
    *,
    save_turns: bool = False,
) -> int:
    """Persist projection, optional turn rows, event payload, and cursor.

    Returns
    -------
    int
        The committed local journal cursor.
    """
    event_id = int(str(projection["lastEventId"]))
    await save_session_projection(connection, workspace_id, projection)
    if save_turns:
        await save_turn_projections(connection, workspace_id, projection, event_id)
    await finish_event(connection, event_id, projection)
    await connection.execute(
        collector_state
        .update()
        .where(collector_state.c.workspace_id == workspace_id)
        .values(last_event_id=event_id)
    )
    return event_id


async def write_unknown_activity_enrichment(
    connection: AsyncConnection,
    workspace_id: str,
    observation: WatermarkObservation,
) -> int | None:
    """Atomically backfill an unknown session with quiet persisted evidence.

    If a live observer event already resolved the session or advanced its
    execution watermark while the targeted read was in flight, this returns
    ``None`` without modifying the projection.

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
    previous = await load_session_projection(
        connection, workspace_id, observed.session_id
    )
    if previous is None or previous.get("removed") is True:
        return None
    if previous.get("state") != "unknown":
        return None
    if (
        projection_activity_watermark(previous)
        != observation.expected_activity_event_id
    ):
        return None

    projection = apply_quiet_activity(
        previous, observed, observation.generation, envelope.observed_at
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
    return await _finish_enrichment_commit(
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
    previous = await load_session_projection(
        connection, workspace_id, update.session_id
    )
    if previous is None or previous.get("removed") is True:
        return None
    if projection_activity_watermark(previous) != update.expected_activity_event_id:
        return None
    projection = apply_recency(
        previous,
        latest_history_at=update.latest_history_at,
        activity_event_id=update.expected_activity_event_id,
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
            },
            received_at=utc_timestamp(),
        ),
    )
    projection["lastEventId"] = event_id
    return await _finish_enrichment_commit(connection, workspace_id, projection)


@dc.dataclass(frozen=True, slots=True)
class StoreEnrichment:
    """Bundle store transaction primitives for quiet enrichment commits."""

    engine: AsyncEngine
    write_lock: asyncio.Lock
    writer: JournalWriter
    require_initialized: cabc.Callable[[], None]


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
    store_enrichment.require_initialized()
    observation = WatermarkObservation(
        envelope=envelope,
        generation=generation,
        expected_activity_event_id=expected_activity_event_id,
    )
    async with (
        store_enrichment.write_lock,
        store_enrichment.engine.begin() as connection,
    ):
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
    store_enrichment.require_initialized()
    async with (
        store_enrichment.write_lock,
        store_enrichment.engine.begin() as connection,
    ):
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
    store_enrichment.require_initialized()
    async with (
        store_enrichment.write_lock,
        store_enrichment.engine.begin() as connection,
    ):
        return await write_session_recency(
            connection, store_enrichment.writer.workspace_id, update
        )
