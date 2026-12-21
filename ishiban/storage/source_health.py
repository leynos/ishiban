"""Persist secondary health and receipt times in ``source_generations``.

``with_sources`` attaches source health to replay and snapshots. ``collector_row``
loads the shared projection. ``update_source`` uses the startup order from
``ishiban.source_health`` and leaves reactivation to the generation command.
The journal decides whether a conflicting attachment should be disabled.
Receipt callers select the shared collector or the individual source row.
"""

import typing as typ

import sqlalchemy as sa
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ishiban.storage.models import collector_state, source_generations

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

    from ishiban import source_health, source_policy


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


def _scope(identity: tuple[str, str]) -> sa.ColumnElement[bool]:
    """Select one source within its local workspace.

    Returns
    -------
    sqlalchemy.ColumnElement
        For example, the same provider name in another workspace is excluded.
    """
    table = source_generations
    return sa.and_(
        table.c.workspace_id == identity[0], table.c.provider_instance == identity[1]
    )


async def start_source_generation(
    connection: AsyncConnection, identity: tuple[str, str], upstream_workspace: str
) -> int | None:
    """Insert or advance a generation only for the registered workspace.

    Returns
    -------
    int or None
        For example, a conflicting attachment returns None while the transaction
        retains the writer lock for the journal's conflict decision.
    """
    table = source_generations
    columns = [table.c.workspace_id, table.c.provider_instance]
    statement = (
        sqlite_insert(table)
        .values(
            workspace_id=identity[0],
            provider_instance=identity[1],
            upstream_workspace=upstream_workspace,
            generation=1,
            state="connecting",
        )
        .on_conflict_do_update(
            index_elements=columns,
            where=table.c.upstream_workspace == upstream_workspace,
            set_={
                "generation": table.c.generation + 1,
                "state": "connecting",
                "last_error": None,
            },
        )
        .returning(table.c.generation)
    )
    return await connection.scalar(statement)


async def read_attachment(
    connection: AsyncConnection, identity: tuple[str, str]
) -> tuple[str, source_health.HealthState]:
    """Load the registered workspace and phase after a conditional insert failed.

    Returns
    -------
    tuple of str and HealthState
        For example, a repeated conflict still finds the original workspace.
    """
    table = source_generations
    query = sa.select(table.c.upstream_workspace, table.c.state).where(_scope(identity))
    registered, state = (await connection.execute(query)).one()
    return registered, state


async def disable_conflict(
    connection: AsyncConnection,
    identity: tuple[str, str],
    report: source_health.HealthReport,
) -> int:
    """Persist the journal's conflict decision under the attachment write lock.

    Returns
    -------
    int
        The generation that fences the previous attachment.
    """
    table = source_generations
    scope = _scope(identity)
    result = await connection.execute(
        table
        .update()
        .where(scope)
        .values(
            generation=table.c.generation + 1,
            state=report.state,
            last_error=report.summary,
        )
        .returning(table.c.generation)
    )
    return int(result.scalar_one())


async def update_source(
    connection: AsyncConnection,
    identity: tuple[str, str],
    report: source_health.HealthReport,
) -> typ.Literal["stale", "repeated", "changed"]:
    """Apply one typed report inside the generation-fenced writer transaction.

    Returns
    -------
    str
        A late connecting report is stale after following. A repeated phase
        can replace its diagnostic without announcing a new transition.
    """
    table = source_generations
    scope = _scope(identity)
    previous = (
        await connection.execute(sa.select(table.c.state).where(scope))
    ).scalar_one()
    if not report.accepts_previous(previous):
        return "stale"
    update = (
        table
        .update()
        .where(scope)
        .values(state=report.state, last_error=report.summary)
    )
    await connection.execute(update)
    return "changed" if previous != report.state else "repeated"


async def record_source_cursor(
    connection: AsyncConnection, identity: tuple[str, str], cursor: int
) -> None:
    """Associate a published health event with its source without claiming a receipt."""
    await connection.execute(
        source_generations.update().where(_scope(identity)).values(last_event_id=cursor)
    )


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
        message = (
            f"Missing collector state for {workspace_id!r}. Run Store.initialize()."
        )
        raise RuntimeError(message)
    return row


class Receipt(typ.NamedTuple):
    """Pair a delivery timestamp with the event that advances its heartbeat."""

    received_at: str
    event_id: int


async def record_receipt(
    connection: AsyncConnection,
    identity: tuple[str, str],
    receipt: Receipt,
    *,
    target: source_policy.ReceiptTarget,
) -> None:
    """Advance only the source which delivered a committed session event.

    For example, a local receipt leaves the Lody heartbeat unchanged.
    """
    values: dict[str, object] = {
        "last_received_at": receipt.received_at,
        "last_event_id": receipt.event_id,
    }
    if target == "source":
        await connection.execute(
            source_generations.update().where(_scope(identity)).values(**values)
        )
        return
    if target != "collector":
        typ.assert_never(target)
    await connection.execute(
        collector_state
        .update()
        .where(collector_state.c.workspace_id == identity[0])
        .values(**values)
    )
