"""Finalize collector-owned quiet enrichment journal commits in one transaction.

``ishiban.storage.enrichment_writer`` calls ``finish_enrichment_commit`` after
it has prepared a guarded projection inside the caller-owned transaction. This
module saves the session projection, optional turn rows, event payload and
collector cursor together so quiet enrichment never leaves a partial commit.
It also owns the typed enrichment outcomes and the transaction helpers that
check the active collector generation and locate an already committed stream.
It does not open or commit the transaction itself, and it performs no
selection, transport or logging.
"""

import dataclasses as dc
import typing as typ

import sqlalchemy as sa

from ishiban.session_registry import legacy_owner
from ishiban.storage.journal_writer import finish_event
from ishiban.storage.models import collector_state, source_events
from ishiban.storage.projection_writer import (
    save_session_projection,
    save_turn_projections,
)
from ishiban.storage.session_registry import accepts_enrichment
from ishiban.storage.source_policy import COLLECTOR_PROVIDER

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

    from ishiban.domain import Envelope
    from ishiban.storage.projections import SessionProjection


type EnrichmentRejectionReason = typ.Literal[
    "superseded_generation",
    "foreign_owner",
    "watermark_moved",
    "not_unknown",
    "refused_preserved_evidence",
    "message_basis_moved",
    "message_revision_moved",
    "unchanged",
]


@dc.dataclass(frozen=True, slots=True)
class EnrichmentCommitted:
    """A guarded enrichment write appended a new journal event."""

    cursor: int


@dc.dataclass(frozen=True, slots=True)
class EnrichmentDuplicate:
    """The enrichment stream was already committed at this journal cursor."""

    cursor: int


@dc.dataclass(frozen=True, slots=True)
class EnrichmentDeclined:
    """A guarded enrichment write left the projection and journal untouched."""

    reason: EnrichmentRejectionReason


type EnrichmentResult = EnrichmentCommitted | EnrichmentDuplicate | EnrichmentDeclined


async def enrichment_refusal(
    connection: AsyncConnection,
    workspace_id: str,
    generation: int,
    session_id: str,
) -> EnrichmentDeclined | None:
    """Report whether an enrichment write still targets the active generation.

    Returns
    -------
    EnrichmentDeclined or None
        For example, reject an obsolete worker or a foreign session.

    Raises
    ------
    RuntimeError
        If the workspace collector row was not initialized.
    """
    current = await connection.scalar(
        sa.select(collector_state.c.generation).where(
            collector_state.c.workspace_id == workspace_id
        )
    )
    if current is None:
        raise RuntimeError
    if int(current) != generation:
        return EnrichmentDeclined("superseded_generation")
    if not await accepts_enrichment(
        connection, workspace_id, session_id, legacy_owner(workspace_id, session_id)
    ):
        return EnrichmentDeclined("foreign_owner")
    return None


async def duplicate_enrichment_cursor(
    connection: AsyncConnection,
    workspace_id: str,
    envelope: Envelope,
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
            source_events.c.provider_instance == COLLECTOR_PROVIDER,
            source_events.c.stream_id == envelope.stream_id,
            source_events.c.sequence == envelope.sequence,
        )
    )
    return int(value) if value is not None else None


async def finish_enrichment_commit(
    connection: AsyncConnection,
    workspace_id: str,
    projection: SessionProjection,
    *,
    save_turns: bool = False,
) -> int:
    """Save projection, optional turns, event payload, and cursor together.

    For example, an activity backfill saves its turn rows before advancing the
    collector cursor within the same write transaction. Only quiet collector
    enrichment writers call this helper; live ingestion uses its own writer.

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
    statement = sa.update(collector_state).where(
        collector_state.c.workspace_id == workspace_id
    )
    await connection.execute(statement.values(last_event_id=event_id))
    return event_id
