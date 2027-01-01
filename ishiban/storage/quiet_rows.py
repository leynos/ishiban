"""Read the live sessions that the collector may poll, without the archive.

A workspace keeps every archived session, so decoding a full snapshot for each
scan would cost far more than the few hundred live rows. This adapter filters
in SQLite and returns typed facts for ``ishiban.quiet_selection``. The domain also
rejects archived or removed sessions in ``ishiban.quiet_selection``.
"""

import datetime as dt
import typing as typ

import sqlalchemy as sa

from ishiban.quiet_selection import QuietRow
from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.storage.models import (
    checked_turns,
    session_bindings,
    sessions,
    settled_sessions,
    source_events,
)
from ishiban.storage.projection_evidence import projection_evidence
from ishiban.storage.serialization import decode_object, optional_string_field
from ishiban.storage.session_activity import (
    FINISHED_TURN_KEY,
    activity_key,
    session_activity,
)

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from ishiban.quiet_queue import SessionActivity


def _received_ms(value: str | None) -> float | None:
    """Convert a journal receipt time to epoch milliseconds.

    Returns
    -------
    float or None
        None without a usable time.
    """
    try:
        return dt.datetime.fromisoformat(value or "").timestamp() * 1000
    except ValueError:
        return None


class PollMetadata(typ.NamedTuple):
    """Keep the extra columns of the polling query in selection order."""

    settled_key: str | None = None
    checked_turn: str | None = None
    changed_at: str | None = None
    upstream_workspace: str | None = None


_NO_METADATA = PollMetadata()


def quiet_row(
    row: dict[str, object], metadata: PollMetadata = _NO_METADATA
) -> QuietRow | None:
    """Decode one stored projection into polling facts.

    ``settled_key`` is the activity that last had a final answer, if any,
    ``checked_turn`` the last finished turn that had its early check, and
    ``changed_at`` the receipt time of the last journalled execution event.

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
    activity = session_activity(row)
    return QuietRow(
        provider=optional_string_field(row, "providerInstance") or LEGACY_PROVIDER,
        session_id=session_id,
        is_archived=row.get("archived") is True,
        upstream_workspace=metadata.upstream_workspace,
        activity=activity,
        evidence=evidence,
        stage=optional_string_field(row, "stage"),
        has_background_work=isinstance(sources, list)
        and "native_background" in sources,
        is_settled=metadata.settled_key == activity_key(activity),
        has_finished_turn=activity.turn is not None
        and row.get(FINISHED_TURN_KEY) == activity.turn,
        is_turn_checked=activity.turn is not None
        and metadata.checked_turn == activity.turn,
        changed_at=_received_ms(metadata.changed_at),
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


async def load_live_activity(
    engine: AsyncEngine, workspace_id: str, session_id: str
) -> SessionActivity | None:
    """Read one session's activity again after a poll has waited for its turn.

    Returns
    -------
    SessionActivity or None
        None once the session is archived, removed or absent.
    """
    query = sa.select(sessions.c.projection_json).where(
        _is_live(workspace_id), sessions.c.session_id == session_id
    )
    async with engine.connect() as connection:
        stored = (await connection.execute(query)).scalar_one_or_none()
    return None if stored is None else session_activity(decode_object(stored))


async def load_quiet_rows(engine: AsyncEngine, workspace_id: str) -> list[QuietRow]:
    """Load every session that is neither archived nor removed.

    Returns
    -------
    list[QuietRow]
        Typed facts in session order.
    """
    query = (
        sa
        .select(
            sessions.c.projection_json,
            settled_sessions.c.activity_key,
            checked_turns.c.turn,
            source_events.c.received_at,
            session_bindings.c.upstream_workspace,
        )
        .outerjoin(
            session_bindings,
            sa.and_(
                session_bindings.c.workspace_id == sessions.c.workspace_id,
                session_bindings.c.session_id == sessions.c.session_id,
            ),
        )
        .outerjoin(
            settled_sessions,
            sa.and_(
                settled_sessions.c.workspace_id == sessions.c.workspace_id,
                settled_sessions.c.session_id == sessions.c.session_id,
            ),
        )
        .outerjoin(
            checked_turns,
            sa.and_(
                checked_turns.c.workspace_id == sessions.c.workspace_id,
                checked_turns.c.session_id == sessions.c.session_id,
            ),
        )
        .outerjoin(
            source_events,
            source_events.c.id
            == sa.func.json_extract(
                sessions.c.projection_json, "$.lastActivityEventId"
            ),
        )
        .where(_is_live(workspace_id))
        .order_by(sessions.c.session_id)
    )
    async with engine.connect() as connection:
        stored = (await connection.execute(query)).all()
    rows = (
        quiet_row(decode_object(value), PollMetadata(*facts))
        for value, *facts in stored
    )
    return [row for row in rows if row is not None]
