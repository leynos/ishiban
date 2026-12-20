"""Append validated events and attach immutable post-event projections.

JournalWriter and session_events pass the provider alongside original wire
bytes. Event rows retain the upstream replay key while the generated row ID
orders snapshots and event delivery across the workspace.
"""

import dataclasses as dc
import typing as typ

from ishiban.source_policy import COLLECTOR_PROVIDER
from ishiban.storage.models import source_events
from ishiban.storage.serialization import encode_json, utc_timestamp

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

    from ishiban.domain import Envelope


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
            payload_json=(
                event.raw_payload.decode("utf-8")
                if event.raw_payload is not None
                else encode_json(event.payload)
            ),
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
    await connection.execute(
        source_events
        .update()
        .where(source_events.c.id == event_id)
        .values(projection_json=encode_json(projection))
    )


def activity_event(envelope: Envelope, session_id: str) -> JournalEvent:
    """Build replay evidence for a validated activity backfill.

    Returns
    -------
    JournalEvent
        For example, preserve the targeted stream and its sequence on replay.
    """
    return JournalEvent(
        source="lody.enrich",
        provider_instance=COLLECTOR_PROVIDER,
        event_type="activity.enriched",
        stream_id=envelope.stream_id,
        sequence=envelope.sequence,
        session_id=session_id,
        observed_at=envelope.observed_at,
        payload=envelope,
        received_at=utc_timestamp(),
    )
