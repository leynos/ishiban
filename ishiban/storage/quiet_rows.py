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
from ishiban.storage.models import sessions, settled_sessions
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


def quiet_row(row: dict[str, object], settled_key: str | None) -> QuietRow | None:
    """Decode one stored projection into polling facts.

    ``settled_key`` is the activity that last had a final answer, if any.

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
    activity = SessionActivity(
        state=evidence.state,
        turn=_turn_identity(row.get("latestTurn")),
        last_message_at=_message_time(row.get("lastMessageAt")),
    )
    return QuietRow(
        provider=optional_string_field(row, "providerInstance") or LEGACY_PROVIDER,
        session_id=session_id,
        activity=activity,
        evidence=evidence,
        stage=optional_string_field(row, "stage"),
        has_background_work=isinstance(sources, list)
        and "native_background" in sources,
        is_settled=settled_key == activity.key,
    )


def _is_live(workspace_id: str) -> sa.ColumnElement[bool]:
    """Match the sessions of one workspace that a poll may read.

    Returns
    -------
    ColumnElement
        False in SQL for an archived or removed session.
    """
    projection = sessions.c.projection_json
    return sa.and_(
        sessions.c.workspace_id == workspace_id,
        sa.func.json_extract(projection, "$.archived").is_not(sa.true()),
        sa.func.json_extract(projection, "$.removed").is_not(sa.true()),
    )


async def is_session_live(
    engine: AsyncEngine, workspace_id: str, session_id: str
) -> bool:
    """Check one session again after a poll has waited for its turn.

    Returns
    -------
    bool
        False once the session is archived, removed or absent.
    """
    query = sa.select(sessions.c.session_id).where(
        _is_live(workspace_id), sessions.c.session_id == session_id
    )
    async with engine.connect() as connection:
        return (await connection.execute(query)).first() is not None


async def load_quiet_rows(engine: AsyncEngine, workspace_id: str) -> list[QuietRow]:
    """Load every session that is neither archived nor removed.

    Returns
    -------
    list[QuietRow]
        Typed facts in session order.
    """
    query = (
        sa
        .select(sessions.c.projection_json, settled_sessions.c.activity_key)
        .outerjoin(
            settled_sessions,
            sa.and_(
                settled_sessions.c.workspace_id == sessions.c.workspace_id,
                settled_sessions.c.session_id == sessions.c.session_id,
            ),
        )
        .where(_is_live(workspace_id))
        .order_by(sessions.c.session_id)
    )
    async with engine.connect() as connection:
        stored = (await connection.execute(query)).all()
    rows = (quiet_row(decode_object(value), key) for value, key in stored)
    return [row for row in rows if row is not None]
