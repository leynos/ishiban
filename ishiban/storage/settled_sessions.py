"""Remember which sessions Lody has already called ``unknown`` for good.

A settled answer adds no evidence, so it does not belong in the journal. It is
kept in its own table with the activity it answered for. A later change of
state, turn or message time no longer matches that key, so the record lapses
without a delete. ``ishiban.storage.quiet_rows`` reads the keys back.
"""

import typing as typ

from sqlalchemy.dialects.sqlite import insert

from ishiban.storage.models import settled_sessions

if typ.TYPE_CHECKING:
    from ishiban.quiet_queue import QuietSession
    from ishiban.storage.session_registry import StoredSessionRegistry


async def save_settled(registry: StoredSessionRegistry, session: QuietSession) -> None:
    """Record that this session's present activity has its final answer.

    For example, a restarted collector does not ask about it again.
    """
    statement = insert(settled_sessions).values(
        workspace_id=registry.workspace_id,
        session_id=session.session_id,
        activity_key=session.activity.key,
    )
    async with registry.write_lock, registry.engine.begin() as connection:
        await connection.execute(
            statement.on_conflict_do_update(
                index_elements=["workspace_id", "session_id"],
                set_={"activity_key": statement.excluded.activity_key},
            )
        )
