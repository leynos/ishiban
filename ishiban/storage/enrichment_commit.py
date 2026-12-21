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

from ishiban.source_health import SourceGeneration
from ishiban.source_policy import owns_collector
from ishiban.storage.journal_writer import finish_event
from ishiban.storage.models import collector_state, source_generations
from ishiban.storage.projection_writer import (
    save_session_projection,
    save_turn_projections,
)
from ishiban.storage.session_registry import accepts_enrichment

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

    from ishiban.storage.enrichment_writer import StoreEnrichment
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


async def _writable_peer_generation(
    connection: AsyncConnection, workspace_id: str, provider_instance: str
) -> int | None:
    """Check generation access inside the guarded enrichment transaction.

    Returns
    -------
    int or None
        For example, an absent or disabled provider cannot commit evidence.
    """
    table = source_generations.c
    result = await connection.execute(
        sa.select(table.generation, table.state).where(
            table.workspace_id == workspace_id,
            table.provider_instance == provider_instance,
        )
    )
    row = result.one_or_none()
    if row is None:
        return None
    return SourceGeneration(row.generation, row.state).writable


async def enrichment_refusal(
    connection: AsyncConnection,
    scope: StoreEnrichment,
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
    workspace_id = scope.writer.workspace_id
    provider_instance = scope.provider_instance
    if not owns_collector(provider_instance):
        current = await _writable_peer_generation(
            connection, workspace_id, provider_instance
        )
    else:
        current = await connection.scalar(
            sa.select(collector_state.c.generation).where(
                collector_state.c.workspace_id == workspace_id
            )
        )
        if current is None:
            raise RuntimeError
    if current != generation:
        return EnrichmentDeclined("superseded_generation")
    if not await accepts_enrichment(
        connection, workspace_id, session_id, provider_instance
    ):
        return EnrichmentDeclined("foreign_owner")
    return None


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
