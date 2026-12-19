"""Finalize collector-owned quiet enrichment journal commits in one transaction.

``ishiban.storage.enrichment_writer`` calls ``finish_enrichment_commit`` after
it has prepared a guarded projection inside the caller-owned transaction. This
module saves the session projection, optional turn rows, event payload and
collector cursor together so quiet enrichment never leaves a partial commit.
It does not open or commit the transaction itself, and it performs no
selection, transport or logging.
"""

import typing as typ

import sqlalchemy as sa

from ishiban.storage.journal_writer import finish_event
from ishiban.storage.models import collector_state
from ishiban.storage.projection_writer import (
    save_session_projection,
    save_turn_projections,
)

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

    from ishiban.storage.projections import SessionProjection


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
