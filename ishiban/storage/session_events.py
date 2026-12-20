"""Project and journal session-specific observer events atomically.

JournalWriter supplies public session identities and the source generation.
The journal_writer helpers retain upstream evidence while an unchanged
snapshot records its replay receipt without publishing another event.
"""

import dataclasses as dc
import typing as typ

import ishiban.storage.projection_evidence as stored
from ishiban.runtime_evidence import advances_execution_watermark
from ishiban.source_policy import owns_collector
from ishiban.storage.journal_writer import (
    JournalEvent,
    ValidatedEnvelope,
    finish_event,
    insert_event,
)
from ishiban.storage.models import collector_state, skipped_stream_events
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
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncConnection


@dc.dataclass(frozen=True, slots=True)
class _SessionCommit:
    """Keep a projection and its recency carry-forward decision together."""

    projection: SessionProjection
    preserve_recency: bool = False
    fence_unknown_execution: bool = False


def observation_label(provider: str) -> str:
    """Keep established labels for original sessions without mislabelling peers.

    Returns
    -------
    str
        For example, a local event is attributed to session.observe.
    """
    return "lody.observe" if owns_collector(provider) else "session.observe"


def stamp_provider(projection: SessionProjection, provider: str) -> None:
    """Share the public owner field across catalogue and event projections.

    For example, a local source adds its instance key, while the legacy source
    keeps the original wire shape for existing readers.
    """
    if not owns_collector(provider):
        projection["providerInstance"] = provider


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
    same_execution = previous.get("recencyChecked") is True and previous.get(
        "recencyActivityEventId"
    ) == previous.get("lastActivityEventId", 0)
    return same_execution and all(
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
        message = "Missing session observation."
        raise ValueError(message)
    if envelope.session_id not in {None, observed.session_id}:
        raise ValueError
    previous = await load_session_projection(
        connection, workspace_id, observed.session_id
    )
    projection = apply_observation(previous, observed, generation, envelope.observed_at)
    if envelope.type == "snapshot":
        cursor = unchanged_snapshot_cursor(previous, projection)
        if cursor is not None:
            await _record_skipped_identity(connection, workspace_id, incoming, cursor)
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


async def _record_skipped_identity(
    connection: AsyncConnection,
    workspace_id: str,
    incoming: ValidatedEnvelope,
    cursor: int,
) -> None:
    """Keep a skipped snapshot's stream identity so a retry returns ``cursor``.

    The snapshot appended no journal row, so its ``(stream_id, sequence)`` pair
    would be forgotten. ``ingest_with_retry`` can re-submit the same decoded
    event after an uncertain acknowledgement, and by then a refresh may have
    changed the projection; without this receipt the retry would decide the
    snapshot changes something and restore stale fields.
    """
    envelope = incoming.envelope
    if envelope.stream_id is None or envelope.sequence is None:
        return
    await connection.execute(
        skipped_stream_events
        .insert()
        .values(
            workspace_id=workspace_id,
            provider_instance=incoming.provider_instance,
            stream_id=envelope.stream_id,
            sequence=envelope.sequence,
            cursor=cursor,
        )
        .prefix_with("OR IGNORE")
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


@dc.dataclass(frozen=True, slots=True)
class _ProjectionChange:
    """Load one session row, transform its projection, and commit it."""

    session_id: str
    project: cabc.Callable[[SessionProjection | None], SessionProjection]


async def _commit_projection(
    connection: AsyncConnection,
    workspace_id: str,
    incoming: ValidatedEnvelope,
    change: _ProjectionChange,
) -> int:
    """Load a session projection, apply one change, and commit it atomically.

    Returns
    -------
    int
        The cursor containing the resulting session projection.
    """
    previous = await load_session_projection(
        connection, workspace_id, change.session_id
    )
    projection = change.project(previous)
    return await _commit_session_event(
        connection, workspace_id, incoming, _SessionCommit(projection)
    )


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
    session_id = envelope.session_id
    return await _commit_projection(
        connection,
        workspace_id,
        incoming,
        _ProjectionChange(
            session_id,
            lambda previous: apply_removal(previous, session_id),
        ),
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
    return await _commit_projection(
        connection,
        workspace_id,
        incoming,
        _ProjectionChange(
            envelope.session_id,
            lambda previous: apply_turn_event(previous, envelope, generation),
        ),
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
            source=observation_label(incoming.provider_instance),
            provider_instance=incoming.provider_instance,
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
    stamp_provider(projection, incoming.provider_instance)
    projection["lastEventId"] = event_id
    if advances_execution_watermark(envelope):
        projection["lastActivityEventId"] = event_id
        if commit.preserve_recency:
            projection["recencyActivityEventId"] = event_id
    # Removal and rediscovery can restore identical visible facts. An old
    # probe must still lose its private execution basis across that boundary.
    if commit.fence_unknown_execution or envelope.type == "session.removed":
        projection[stored.ENRICHMENT_FENCE_KEY] = event_id
        projection["recencyChecked"] = False
    await save_session_projection(connection, workspace_id, projection)
    await save_turn_projections(connection, workspace_id, projection, event_id)
    await finish_event(connection, event_id, projection)
    await _record_progress(
        connection, (workspace_id, incoming.provider_instance), received_at, event_id
    )
    return event_id


async def _record_progress(
    connection: AsyncConnection,
    identity: tuple[str, str],
    received_at: str,
    event_id: int,
) -> None:
    """Advance the shared cursor without attributing peer receipts to Lody.

    For example, a local session can advance the journal while the original
    observer remains disconnected.
    """
    workspace_id, provider = identity
    progress = collector_state.update().where(
        collector_state.c.workspace_id == workspace_id
    )
    if owns_collector(provider):
        progress = progress.values(last_received_at=received_at)
    await connection.execute(progress.values(last_event_id=event_id))
