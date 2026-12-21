"""Resolve a repeated stream identity to its original local cursor.

The journal knows an identity in two ways: a committed event row, or a receipt
for an unchanged snapshot that appended no row. Both answer a replay with the
same cursor, so neither re-applies stale fields. ``ishiban.storage.writer``
checks the generation first. Session binding belongs to session_registry.
"""

import typing as typ

import sqlalchemy as sa

from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.storage.models import (
    skipped_stream_events,
    source_events,
)

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

    from ishiban.domain import Envelope
    from ishiban.storage.journal_writer import ValidatedEnvelope


async def committed_cursor(
    connection: AsyncConnection,
    workspace_id: str,
    envelope: Envelope,
    provider_instance: str = LEGACY_PROVIDER,
) -> int | None:
    """Return the existing cursor for a previously committed source stream.

    Returns
    -------
    int or None
        Existing journal cursor when ``(stream_id, sequence)`` was already saved.
    """
    value = await connection.scalar(
        sa.select(source_events.c.id).where(
            source_events.c.workspace_id == workspace_id,
            source_events.c.provider_instance == provider_instance,
            source_events.c.stream_id == envelope.stream_id,
            source_events.c.sequence == envelope.sequence,
        )
    )
    return int(value) if value is not None else None


async def replay_cursor(
    connection: AsyncConnection,
    workspace_id: str,
    incoming: ValidatedEnvelope,
) -> int | None:
    """Return the original cursor for a provider stream position, or None.

    A committed event wins over a skipped-snapshot receipt; either way the
    caller gets the cursor already published for that identity.

    Returns
    -------
    int or None
        The previously committed or skipped cursor, if the identity is known.
    """
    envelope = incoming.envelope
    provider_instance = incoming.provider_instance
    stream_id = envelope.stream_id
    sequence = envelope.sequence
    committed = await committed_cursor(
        connection, workspace_id, envelope, provider_instance
    )
    if committed is not None:
        return int(committed)
    skipped = await connection.scalar(
        sa.select(skipped_stream_events.c.cursor).where(
            skipped_stream_events.c.workspace_id == workspace_id,
            skipped_stream_events.c.provider_instance == provider_instance,
            skipped_stream_events.c.stream_id == stream_id,
            skipped_stream_events.c.sequence == sequence,
        )
    )
    return int(skipped) if skipped is not None else None


async def stream_checkpoint(
    connection: AsyncConnection, workspace: str, provider: str, stream: str
) -> int | None:
    """Read both accepted position tables after validating source ownership.

    Returns
    -------
    int or None
        For example, a skipped snapshot can carry the highest sequence even
        though it shares the local cursor of an earlier observation.
    """
    positions = sa.union_all(
        *(
            sa.select(sa.func.max(table.c.sequence).label("position")).where(
                table.c.workspace_id == workspace,
                table.c.provider_instance == provider,
                table.c.stream_id == stream,
            )
            for table in (source_events, skipped_stream_events)
        )
    ).subquery()
    value = await connection.scalar(sa.select(sa.func.max(positions.c.position)))
    return None if value is None else int(value)
