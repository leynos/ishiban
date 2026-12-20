"""Persist secondary health and receipt times in ``source_generations``.

``with_sources`` attaches source health to replay and snapshots. ``collector_row``
loads the shared projection. ``update_source`` uses the startup order from
``health_phase`` and leaves reactivation to the generation command.
``record_receipt`` uses ``source_policy`` to decide which source owns the shared
collector projection and routes other receipts to the delivering source.
"""

import typing as typ

import sqlalchemy as sa

from ishiban.source_policy import owns_collector
from ishiban.storage.health_phase import is_stale_phase
from ishiban.storage.models import collector_state, source_generations

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection


async def with_sources(
    connection: AsyncConnection, workspace_id: str, primary: dict[str, object]
) -> dict[str, object]:
    """Attach the same source phases to snapshots and immutable replay events.

    Returns
    -------
    dict[str, object]
        For example, a single-source workspace retains its original shape.
    """
    table = source_generations
    rows = (
        await connection.execute(
            sa
            .select(table)
            .where(table.c.workspace_id == workspace_id)
            .order_by(table.c.provider_instance)
        )
    ).mappings()
    sources = [
        {
            "providerInstance": row["provider_instance"],
            "generation": row["generation"],
            "state": row["state"],
            "lastError": row["last_error"],
            "lastReceivedAt": row["last_received_at"],
        }
        for row in rows
    ]
    return {**primary, "sources": sources} if sources else primary


async def update_source(
    connection: AsyncConnection, identity: tuple[str, str], values: dict[str, object]
) -> bool:
    """Update one source inside the generation-fenced writer transaction.

    Returns
    -------
    bool
        For example, reject a late connecting diagnostic after following.
    """
    table = source_generations
    scope = sa.and_(
        table.c.workspace_id == identity[0], table.c.provider_instance == identity[1]
    )
    if "state" in values:
        previous = await connection.scalar(sa.select(table.c.state).where(scope))
        if previous == "disabled" or is_stale_phase(
            str(previous), str(values["state"])
        ):
            return False
    await connection.execute(table.update().where(scope).values(**values))
    return True


async def collector_row(
    connection: AsyncConnection, workspace_id: str
) -> sa.RowMapping:
    """Load collector state or fail when initialization was skipped.

    Returns
    -------
    sqlalchemy.engine.RowMapping
        The configured workspace's collector state.

    Raises
    ------
    RuntimeError
        If initialization did not seed this workspace.
    """
    row = (
        (
            await connection.execute(
                sa.select(collector_state).where(
                    collector_state.c.workspace_id == workspace_id
                )
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise RuntimeError
    return row


async def record_receipt(
    connection: AsyncConnection,
    identity: tuple[str, str],
    received_at: str,
    event_id: int,
) -> None:
    """Advance only the source which delivered a committed session event.

    For example, a local receipt leaves the Lody heartbeat unchanged.
    """
    values: dict[str, object] = {
        "last_received_at": received_at,
        "last_event_id": event_id,
    }
    if not owns_collector(identity[1]):
        await update_source(connection, identity, values)
        return
    await connection.execute(
        collector_state
        .update()
        .where(collector_state.c.workspace_id == identity[0])
        .values(**values)
    )
