"""Write secondary health, cursor and receipt changes under the journal lock.

The journal provides the conflict decision and receipt target. For updates,
load the previous phase through health_queries on the caller's transaction
and let the supplied HealthReport decide whether the change is admissible.
"""

import enum
import typing as typ

import sqlalchemy as sa
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ishiban import source_health
from ishiban.storage import journal_writer
from ishiban.storage.health_queries import (
    MissingHealthError,
    require_attachment,
    require_collector,
    with_sources,
)
from ishiban.storage.models import collector_state, source_generations
from ishiban.storage.serialization import utc_timestamp

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

    from ishiban import source_policy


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

    Raises
    ------
    MissingHealthError
        If there is no longer an attachment to retire.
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
    generation = result.scalar_one_or_none()
    if generation is None:
        message = "Cannot retire a missing source attachment."
        raise MissingHealthError(message)
    return int(generation)


class HealthTransition(enum.Enum):
    """Distinguish rejected reports from accepted phases and diagnostic updates."""

    STALE = enum.auto()
    REPEATED = enum.auto()
    CHANGED = enum.auto()


async def update_source(
    connection: AsyncConnection,
    identity: tuple[str, str],
    report: source_health.HealthReport,
) -> HealthTransition:
    """Apply one typed report inside the generation-fenced writer transaction.

    MissingHealthError from require_attachment aborts a write without an owner.

    Returns
    -------
    HealthTransition
        A late connecting report is stale after following. A repeated phase
        can replace its diagnostic without announcing a new transition.
    """
    table = source_generations
    scope = _scope(identity)
    previous = (await require_attachment(connection, identity)).state
    if not report.accepts_previous(previous):
        return HealthTransition.STALE
    update = (
        table
        .update()
        .where(scope)
        .values(state=report.state, last_error=report.summary)
    )
    await connection.execute(update)
    if previous == report.state:
        return HealthTransition.REPEATED
    return HealthTransition.CHANGED


async def record_source_cursor(
    connection: AsyncConnection, identity: tuple[str, str], cursor: int
) -> None:
    """Associate a published health event with its source without claiming a receipt."""
    await connection.execute(
        source_generations.update().where(_scope(identity)).values(last_event_id=cursor)
    )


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


async def publish_health(
    connection: AsyncConnection,
    identity: tuple[str, str],
    generation: int,
    report: source_health.HealthReport,
) -> source_health.HealthWrite:
    """Publish an accepted phase alongside the current primary health.

    Returns
    -------
    HealthWrite
        For example, connecting establishes a quiet baseline before replay.
    """
    event = journal_writer.JournalEvent(
        source="collector",
        provider_instance=identity[1],
        event_type="health.changed",
        received_at=utc_timestamp(),
        payload={
            "state": report.state,
            "generation": generation,
            "error": report.summary,
        },
    )
    cursor = await journal_writer.insert_event(connection, identity[0], event)
    await record_source_cursor(connection, identity, cursor)
    current = await require_collector(connection, identity[0])
    projection = await with_sources(
        connection,
        identity[0],
        {
            "state": current["state"],
            "generation": current["generation"],
            "lastError": current["last_error"],
            "lastReceivedAt": current["last_received_at"],
        },
    )
    await journal_writer.finish_event(connection, cursor, projection)
    return source_health.HealthWrite(cursor, is_written=True)
