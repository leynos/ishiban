"""Resolve a repeated stream identity to its original local cursor.

The journal knows an identity in two ways: a committed event row, or a receipt
for an unchanged snapshot that appended no row. Both answer a replay with the
same cursor, so neither re-applies stale fields. ``ishiban.storage.writer``
owns the write path and calls this lookup.
"""

import typing as typ

import sqlalchemy as sa

from ishiban.storage.models import skipped_stream_events, source_events

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection


async def replay_cursor(
    connection: AsyncConnection,
    workspace_id: str,
    stream_id: str | None,
    sequence: int | None,
) -> int | None:
    """Return the original cursor for ``(stream_id, sequence)``, or None.

    A committed event wins over a skipped-snapshot receipt; either way the
    caller gets the cursor already published for that identity.

    Returns
    -------
    int or None
        The previously committed or skipped cursor, if the identity is known.
    """
    committed = await connection.scalar(
        sa.select(source_events.c.id).where(
            source_events.c.workspace_id == workspace_id,
            source_events.c.stream_id == stream_id,
            source_events.c.sequence == sequence,
        )
    )
    if committed is not None:
        return int(committed)
    skipped = await connection.scalar(
        sa.select(skipped_stream_events.c.cursor).where(
            skipped_stream_events.c.workspace_id == workspace_id,
            skipped_stream_events.c.stream_id == stream_id,
            skipped_stream_events.c.sequence == sequence,
        )
    )
    return int(skipped) if skipped is not None else None
