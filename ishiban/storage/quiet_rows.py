"""Read the live sessions that the collector may poll, without the archive.

A workspace keeps every archived session, so decoding a full snapshot for each
scan would cost far more than the few hundred live rows. This adapter filters
in SQLite and returns typed facts for ``ishiban.quiet_selection``. It performs
no writes and no policy decisions.
"""

import typing as typ

import sqlalchemy as sa

from ishiban.background_policy import finite_timestamp
from ishiban.quiet_queue import SessionActivity
from ishiban.quiet_selection import QuietRow
from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.storage.models import sessions
from ishiban.storage.projection_evidence import projection_evidence
from ishiban.storage.serialization import decode_object, optional_string_field

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine


def _turn_identity(turn: object) -> str | None:
    """Reduce the latest turn to the facts that change when a turn finishes.

    The duration is left out because a replay can report it again with another
    value.

    Returns
    -------
    str or None
        The turn's identities and state, or None without a stored turn.
    """
    if not isinstance(turn, dict):
        return None
    keys = ("userTurnId", "assistantTurnId", "state")
    return "\x1f".join(str(turn.get(key)) for key in keys)


def _message_time(value: object) -> float | None:
    """Accept only a finite, non-boolean stored message time.

    Returns
    -------
    float or None
        Epoch milliseconds.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return finite_timestamp(value)


def quiet_row(row: dict[str, object]) -> QuietRow | None:
    """Decode one stored projection into polling facts.

    Returns
    -------
    QuietRow or None
        None for a row without a usable session ID.
    """
    session_id = optional_string_field(row, "sessionId")
    if not session_id:
        return None
    evidence = projection_evidence(row)
    sources = row.get("backgroundTaskSources")
    return QuietRow(
        provider=optional_string_field(row, "providerInstance") or LEGACY_PROVIDER,
        session_id=session_id,
        activity=SessionActivity(
            state=evidence.state,
            turn=_turn_identity(row.get("latestTurn")),
            last_message_at=_message_time(row.get("lastMessageAt")),
        ),
        evidence=evidence,
        stage=optional_string_field(row, "stage"),
        has_background_work=isinstance(sources, list)
        and "native_background" in sources,
    )


async def load_quiet_rows(engine: AsyncEngine, workspace_id: str) -> list[QuietRow]:
    """Load every session that is neither archived nor removed.

    Returns
    -------
    list[QuietRow]
        Typed facts in session order.
    """
    projection = sessions.c.projection_json
    query = (
        sa
        .select(projection)
        .where(
            sessions.c.workspace_id == workspace_id,
            sa.func.json_extract(projection, "$.archived").is_not(sa.true()),
            sa.func.json_extract(projection, "$.removed").is_not(sa.true()),
        )
        .order_by(sessions.c.session_id)
    )
    async with engine.connect() as connection:
        stored = (await connection.execute(query)).scalars().all()
    rows = (quiet_row(decode_object(value)) for value in stored)
    return [row for row in rows if row is not None]
