"""Append validated events and attach immutable post-event projections.

JournalWriter and session_events pass the provider alongside original wire
bytes. Event rows retain the upstream replay key while the generated row ID
orders snapshots and event delivery across the workspace.
"""

import dataclasses as dc
import typing as typ

import msgspec
import sqlalchemy as sa

from ishiban.domain import CatalogueEntry, Envelope, ObservedSession
from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.storage.models import source_events
from ishiban.storage.serialization import encode_json, utc_timestamp
from ishiban.storage.source_health import with_sources

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

    from ishiban.observation import LifecycleEvent


@dc.dataclass(frozen=True, slots=True)
class ValidatedEnvelope:
    """Pair a typed event with its original validated source bytes."""

    envelope: Envelope
    raw_payload: bytes | None = None
    provider_instance: str = dc.field(kw_only=True)


@dc.dataclass(frozen=True, slots=True)
class JournalEvent:
    """Collect the source fields needed for one append-only event row."""

    source: str
    event_type: str
    payload: object
    received_at: str
    raw_payload: bytes | None = None
    provider_instance: str = dc.field(kw_only=True)
    stream_id: str | None = None
    sequence: int | None = None
    session_id: str | None = None
    observed_at: int | None = None


def _payload_json(event: JournalEvent) -> str:
    """Reserve the wrapper key and retain ordinary JSON objects verbatim.

    Returns
    -------
    str
        For example, binary IPC evidence becomes a base64 field.
    """
    raw = event.raw_payload
    if raw is None:
        return encode_json(event.payload)
    try:
        fields = msgspec.json.decode(raw, type=dict[str, object])
        if "provenanceBase64" in fields:
            return encode_json({"provenanceBase64": raw})
        return raw.decode("utf-8")
    except msgspec.DecodeError, UnicodeDecodeError, RecursionError:
        return encode_json({"provenanceBase64": raw})


async def insert_event(
    connection: AsyncConnection, workspace_id: str, event: JournalEvent
) -> int:
    """Insert one journal event and return its durable local cursor.

    Returns
    -------
    int
        The autoincremented ``source_events.id`` cursor.
    """
    result = await connection.execute(
        source_events.insert().values(
            workspace_id=workspace_id,
            provider_instance=event.provider_instance,
            stream_id=event.stream_id,
            sequence=event.sequence,
            source=event.source,
            event_type=event.event_type,
            session_id=event.session_id,
            observed_at=event.observed_at,
            received_at=event.received_at,
            payload_json=_payload_json(event),
            projection_json=None,
        )
    )
    return int(result.inserted_primary_key[0])


async def finish_event(
    connection: AsyncConnection,
    event_id: int,
    projection: dict[str, object],
) -> None:
    """Store the exact resulting public projection on the journal row."""
    if "generation" in projection:
        workspace_id = await connection.scalar(
            sa.select(source_events.c.workspace_id).where(
                source_events.c.id == event_id
            )
        )
        projection = await with_sources(connection, str(workspace_id), projection)
    await connection.execute(
        source_events
        .update()
        .where(source_events.c.id == event_id)
        .values(projection_json=encode_json(projection))
    )


def journal_envelope(event: LifecycleEvent) -> Envelope:
    """Encode plain facts for the existing version-one journal writer.

    For example, a ready event has no session projection. Original source
    bytes travel separately and never need to be reconstructed here.

    Returns
    -------
    Envelope
        The journal's typed record with the accepted event facts.
    """
    return Envelope(
        version=1,
        stream_id=event.stream_id,
        sequence=event.sequence,
        observed_at=event.observed_at,
        workspace_id=event.workspace_id,
        type=event.type,
        session_id=event.session_id,
        session=msgspec.convert(
            event.session, type=ObservedSession, from_attributes=True
        )
        if event.session is not None
        else None,
        user_turn_id=event.user_turn_id,
        assistant_turn_id=event.assistant_turn_id,
        outcome=event.outcome,
        duration_ms=event.duration_ms,
        error=event.error,
    )


def activity_event(
    envelope: Envelope, session_id: str, provider_instance: str
) -> JournalEvent:
    """Build scoped replay evidence for a validated activity backfill.

    Returns
    -------
    JournalEvent
        For example, a peer gets its own source and stream namespace.
    """
    return JournalEvent(
        source="lody.enrich"
        if provider_instance == LEGACY_PROVIDER
        else "session.enrich",
        provider_instance=provider_instance,
        event_type="activity.enriched",
        stream_id=envelope.stream_id,
        sequence=envelope.sequence,
        session_id=session_id,
        observed_at=envelope.observed_at,
        payload=envelope,
        received_at=utc_timestamp(),
    )


def catalogue_event(entry: CatalogueEntry, provider: str) -> JournalEvent:
    """Build replay evidence for a verified provider catalogue entry.

    Returns
    -------
    JournalEvent
        For example, legacy rows keep the original Lody source label.
    """
    return JournalEvent(
        source="lody.catalogue" if provider == LEGACY_PROVIDER else "session.catalogue",
        provider_instance=provider,
        event_type="catalogue.changed",
        session_id=entry.session_id,
        payload=entry,
        received_at=utc_timestamp(),
    )


def native_event(entry: CatalogueEntry, provider: str) -> JournalEvent:
    """Record exactly the sources in the committed native projection.

    Returns
    -------
    JournalEvent
        For example, a peer schedule remains visible in the event payload.
    """
    return JournalEvent(
        provider_instance=provider,
        source="lody.status" if provider == LEGACY_PROVIDER else "session.status",
        event_type="background.changed",
        session_id=entry.session_id,
        payload={
            "sessionId": entry.session_id,
            "hasBackgroundTask": entry.has_background_task,
            "backgroundTaskSources": entry.background_task_sources,
        },
        received_at=utc_timestamp(),
    )
