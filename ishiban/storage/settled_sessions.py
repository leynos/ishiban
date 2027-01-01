"""Remember what the quiet-session queue has already learned from Lody.

A settled answer adds no evidence, so it does not belong in the journal. It is
kept in its own table with the activity it answered for. A later update no
longer matches that key, so the record lapses without a delete. A finished
turn that had its early check is kept in the same way in ``checked_turns``.
``ishiban.storage.quiet_rows`` reads the keys back.
"""

import typing as typ

import sqlalchemy as sa
from sqlalchemy.dialects.sqlite import insert

from ishiban.storage.models import checked_turns, sessions, settled_sessions
from ishiban.storage.serialization import decode_object
from ishiban.storage.session_activity import activity_key, session_activity

if typ.TYPE_CHECKING:
    from ishiban.quiet_queue import QuietSession
    from ishiban.storage.session_registry import StoredSessionRegistry


async def save_settled(registry: StoredSessionRegistry, session: QuietSession) -> bool:
    """Record that this session's activity has its final answer.

    For example, a restarted collector does not ask about it again.

    Returns
    -------
    bool
        False when the session changed during the read, so that the answer is
        already out of date.
    """
    current = sa.select(sessions.c.projection_json).where(
        sessions.c.workspace_id == registry.workspace_id,
        sessions.c.session_id == session.session_id,
    )
    statement = insert(settled_sessions).values(
        workspace_id=registry.workspace_id,
        session_id=session.session_id,
        activity_key=activity_key(session.activity),
    )
    async with registry.write_lock, registry.engine.begin() as connection:
        stored = (await connection.execute(current)).scalar_one_or_none()
        if (
            stored is None
            or session_activity(decode_object(stored)) != session.activity
        ):
            return False
        await connection.execute(
            statement.on_conflict_do_update(
                index_elements=["workspace_id", "session_id"],
                set_={"activity_key": statement.excluded.activity_key},
            )
        )
    return True


async def save_checked_turn(
    registry: StoredSessionRegistry, session: QuietSession
) -> None:
    """Record that this session's latest finished turn has had its check.

    A turn that ends during the read has another identity, so an overtaken
    record is harmless. For example, the next scan still finds that new turn.
    """
    statement = insert(checked_turns).values(
        workspace_id=registry.workspace_id,
        session_id=session.session_id,
        turn=session.activity.turn,
    )
    async with registry.write_lock, registry.engine.begin() as connection:
        await connection.execute(
            statement.on_conflict_do_update(
                index_elements=["workspace_id", "session_id"],
                set_={"turn": statement.excluded.turn},
            )
        )
