"""Persist secondary health and receipt times in ``source_generations``.

``with_sources`` attaches source health to replay and snapshots. ``collector_row``
loads the shared projection. ``update_source`` uses the startup order from
``ishiban.source_health`` and leaves reactivation to the generation command.
``record_receipt`` uses ``source_policy`` to decide which source owns the shared
collector projection and routes other receipts to the delivering source.
"""

import typing as typ

import sqlalchemy as sa

from ishiban import diagnostics
from ishiban.source_health import HealthReport, HealthState, conflict_report
from ishiban.source_policy import owns_collector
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


def log_transition(provider: str, state: HealthState) -> None:
    """Report a fenced secondary health decision without disclosing its details."""
    diagnostics.get_logger(diagnostics.COLLECTOR).info(
        "operation=source.health decision=independent "
        f"provider_tag={diagnostics.identity_tag(provider)} state={state}"
    )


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


async def disable_conflict(
    connection: AsyncConnection, identity: tuple[str, str], requested: str
) -> tuple[int, HealthReport] | None:
    """Apply the conflict decision under the failed attachment's write lock.

    Returns
    -------
    tuple of int and HealthReport or None
        For example, a repeated conflict does not require a new health event.
    """
    table = source_generations
    scope = _scope(identity)
    row = (await connection.execute(sa.select(table).where(scope))).mappings().one()
    report = conflict_report(row["upstream_workspace"], requested, row["state"])
    if report is None:
        return None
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
    return int(result.scalar_one()), report


async def update_source(
    connection: AsyncConnection,
    identity: tuple[str, str],
    report: HealthReport,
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
        await connection.execute(
            source_generations.update().where(_scope(identity)).values(**values)
        )
        return
    await connection.execute(
        collector_state
        .update()
        .where(collector_state.c.workspace_id == identity[0])
        .values(**values)
    )
