"""Read collector and attachment health within the caller's transaction.

Snapshots can display an initial workspace before the first generation.
Journal commands and generation fences require their stored prerequisites
and must abort the transaction when one disappears.
"""

import typing as typ

import sqlalchemy as sa

from ishiban.storage.models import collector_state, source_generations

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

    from ishiban.source_health import HealthState


class MissingHealthError(RuntimeError):
    """A required health row is missing from an initialized workspace."""


class Attachment(typ.NamedTuple):
    """Stored facts for checking a peer conflict or accepting a phase update."""

    upstream_workspace: str
    state: HealthState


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


async def read_attachment(
    connection: AsyncConnection, identity: tuple[str, str]
) -> Attachment | None:
    """Read the registered upstream workspace and phase without writing.

    Returns
    -------
    Attachment or None
        For example, a never-attached peer has no registered identity.
        Database failures propagate independently of a missing row.
    """
    table = source_generations.c
    query = sa.select(table.upstream_workspace, table.state).filter_by(
        workspace_id=identity[0], provider_instance=identity[1]
    )
    row = (await connection.execute(query)).one_or_none()
    return None if row is None else Attachment(row.upstream_workspace, row.state)


async def require_attachment(
    connection: AsyncConnection, identity: tuple[str, str]
) -> Attachment:
    """Require an existing attachment before acting on a conflict or health report.

    Returns
    -------
    Attachment
        For example, a repeated conflict still finds the original workspace.

    Raises
    ------
    MissingHealthError
        If the attachment is absent under the journal lock.
    """
    attachment = await read_attachment(connection, identity)
    if attachment is None:
        message = "Missing source attachment in the active journal transaction."
        raise MissingHealthError(message)
    return attachment


async def read_collector_row(
    connection: AsyncConnection, workspace_id: str
) -> sa.RowMapping | None:
    """Read the shared collector projection without initializing it.

    Returns
    -------
    sqlalchemy.engine.RowMapping or None
        For example, a snapshot can distinguish a missing row from a stopped
        generation. Database failures propagate separately.
    """
    query = sa.select(collector_state).where(
        collector_state.c.workspace_id == workspace_id
    )
    return (await connection.execute(query)).mappings().one_or_none()


async def require_collector(
    connection: AsyncConnection, workspace_id: str
) -> sa.RowMapping:
    """Load collector state or fail when initialization was skipped.

    Returns
    -------
    sqlalchemy.engine.RowMapping
        The configured workspace's collector state.

    Raises
    ------
    MissingHealthError
        If initialization did not seed this workspace.
    """
    row = await read_collector_row(connection, workspace_id)
    if row is None:
        message = (
            f"Missing collector state for {workspace_id!r}. Run Store.initialize()."
        )
        raise MissingHealthError(message)
    return row
