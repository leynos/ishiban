"""Project and journal session-specific observer events atomically."""

import dataclasses as dc
import typing as typ

import ishiban.storage.projection_evidence as stored
from ishiban.runtime_evidence import advances_execution_watermark
from ishiban.storage.journal_writer import (
    JournalEvent,
    ValidatedEnvelope,
    finish_event,
    insert_event,
)
from ishiban.storage.models import collector_state
from ishiban.storage.projection_writer import (
    load_session_projection,
    save_session_projection,
    save_turn_projections,
)
from ishiban.storage.projections import (
    SessionProjection,
    apply_observation,
    apply_removal,
    apply_turn_event,
)
from ishiban.storage.serialization import string_field, utc_timestamp

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection


@dc.dataclass(frozen=True, slots=True)
class _SessionCommit:
    """Keep a projection and its recency carry-forward decision together."""

    projection: SessionProjection
    preserve_recency: bool = False
    fence_unknown_execution: bool = False


def _can_carry_recency(
    previous: SessionProjection | None,
    projection: SessionProjection,
    *,
    is_persisted: bool,
) -> bool:
    """Carry a checked recency basis only across identical execution evidence.

    Returns
    -------
    bool
        Whether this observation leaves the checked execution unchanged.
    """
    if previous is None or not is_persisted:
        return False
    if previous.get("recencyChecked") is not True:
        return False
    if previous.get("recencyActivityEventId") != previous.get("lastActivityEventId", 0):
        return False
    return all(
        previous.get(field) == projection.get(field)
        for field in ("state", "latestTurn", "activeTurns")
    )


async def write_observation(
    connection: AsyncConnection,
    workspace_id: str,
    incoming: ValidatedEnvelope,
    generation: int,
) -> int:
    """Apply a persisted or metadata session observation.

    Returns
    -------
    int
        The cursor containing the resulting session projection.

    Raises
    ------
    ValueError
        If the event does not include a matching session projection.
    """
    envelope = incoming.envelope
    observed = envelope.session
    if observed is None:
        raise ValueError
    if envelope.session_id not in {None, observed.session_id}:
        raise ValueError
    previous = await load_session_projection(
        connection, workspace_id, observed.session_id
    )
    projection = apply_observation(previous, observed, generation, envelope.observed_at)
    if envelope.type == "snapshot":
        cursor = unchanged_snapshot_cursor(previous, projection)
        if cursor is not None:
            return cursor
    return await _commit_session_event(
        connection,
        workspace_id,
        incoming,
        _SessionCommit(
            projection,
            preserve_recency=_can_carry_recency(
                previous, projection, is_persisted=observed.source == "persisted"
            ),
            fence_unknown_execution=stored.changed_unknown_execution(
                observed, previous, projection
            ),
        ),
    )


def unchanged_snapshot_cursor(
    previous: SessionProjection | None, projection: SessionProjection
) -> int | None:
    """Return the existing cursor when a snapshot only re-marks its generation.

    Every observer generation re-sends a metadata snapshot of each session, and
    a reconnecting collector can start thousands of generations. A snapshot that
    would change nothing but ``lastMetadataGeneration`` is treated like a
    duplicate: it appends no journal row and advances no cursor, so the journal
    records changes rather than polls. Persisted evidence always advances
    ``lastEvidenceGeneration`` and is therefore always journalled.

    >>> before = {"title": "a", "lastMetadataGeneration": 1, "lastEventId": 7}
    >>> unchanged_snapshot_cursor(before, {**before, "lastMetadataGeneration": 2})
    7
    >>> unchanged_snapshot_cursor(before, {**before, "title": "b"}) is None
    True

    Returns
    -------
    int or None
        The session's current cursor, or ``None`` when the snapshot must be
        journalled.
    """
    cursor = None if previous is None else previous.get("lastEventId")
    if previous is None or not isinstance(cursor, int):
        return None
    changed = {
        key
        for key in previous.keys() | projection.keys()
        if previous.get(key) != projection.get(key)
    }
    return cursor if changed <= {"lastMetadataGeneration"} else None


async def write_removal(
    connection: AsyncConnection, workspace_id: str, incoming: ValidatedEnvelope
) -> int:
    """Tombstone one session while retaining its existing turns.

    Returns
    -------
    int
        The cursor containing the tombstone projection.

    Raises
    ------
    ValueError
        If the event has no session identifier.
    """
    envelope = incoming.envelope
    if envelope.session_id is None:
        raise ValueError
    previous = await load_session_projection(
        connection, workspace_id, envelope.session_id
    )
    projection = apply_removal(previous, envelope.session_id)
    return await _commit_session_event(
        connection, workspace_id, incoming, _SessionCommit(projection)
    )


async def write_turn(
    connection: AsyncConnection,
    workspace_id: str,
    incoming: ValidatedEnvelope,
    generation: int,
) -> int:
    """Apply a named turn transition without requiring its counterpart.

    Returns
    -------
    int
        The cursor containing the resulting session projection.

    Raises
    ------
    ValueError
        If the event lacks its session or stable user-turn identifier.
    """
    envelope = incoming.envelope
    if envelope.session_id is None or envelope.user_turn_id is None:
        raise ValueError
    previous = await load_session_projection(
        connection, workspace_id, envelope.session_id
    )
    projection = apply_turn_event(previous, envelope, generation)
    return await _commit_session_event(
        connection, workspace_id, incoming, _SessionCommit(projection)
    )


async def _commit_session_event(
    connection: AsyncConnection,
    workspace_id: str,
    incoming: ValidatedEnvelope,
    commit: _SessionCommit,
) -> int:
    """Commit a session projection and its source event together.

    Returns
    -------
    int
        The local cursor for the source event.
    """
    envelope = incoming.envelope
    received_at = utc_timestamp()
    projection = commit.projection
    session_id = string_field(projection, "sessionId")
    event_id = await insert_event(
        connection,
        workspace_id,
        JournalEvent(
            source="lody.observe",
            event_type=envelope.type,
            stream_id=envelope.stream_id,
            sequence=envelope.sequence,
            session_id=session_id,
            observed_at=envelope.observed_at,
            payload=envelope,
            received_at=received_at,
            raw_payload=incoming.raw_payload,
        ),
    )
    projection["lastEventId"] = event_id
    if advances_execution_watermark(envelope):
        projection["lastActivityEventId"] = event_id
        if commit.preserve_recency:
            projection["recencyActivityEventId"] = event_id
    if commit.fence_unknown_execution:
        projection[stored.ENRICHMENT_FENCE_KEY] = event_id
        projection["recencyChecked"] = False
    await save_session_projection(connection, workspace_id, projection)
    await save_turn_projections(connection, workspace_id, projection, event_id)
    await finish_event(connection, event_id, projection)
    await connection.execute(
        collector_state
        .update()
        .where(collector_state.c.workspace_id == workspace_id)
        .values(
            last_received_at=collector_state.c.last_received_at
            if incoming.is_targeted
            else received_at,
            last_event_id=event_id,
        )
    )
    return event_id
