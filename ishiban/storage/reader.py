"""Consistent read queries for snapshots, detail and event replay."""

import dataclasses as dc
import typing as typ

import sqlalchemy as sa

from ishiban import domain
from ishiban.detail_pagination import (
    TURN_CURSOR_VERSION,
    TURN_PAGE_SIZE,
    TurnPageCursor,
    cursor_scope_digest,
    encode_turn_cursor,
)
from ishiban.storage.health_queries import read_collector_row, with_sources
from ishiban.storage.models import sessions, source_events, turns
from ishiban.storage.projection_writer import load_session_projection
from ishiban.storage.projections import encode_turn_fields
from ishiban.storage.serialization import decode_object

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.engine import RowMapping
    from sqlalchemy.ext.asyncio import AsyncConnection

_MAX_TURN_EVIDENCE_IDS = 250
_MAX_TURN_EVIDENCE_ID_BYTES = 2 * 1024 * 1024
_MAX_JS_SAFE_INTEGER = 9_007_199_254_740_991


async def read_snapshot(
    connection: AsyncConnection, workspace_id: str
) -> dict[str, object]:
    """Read cursor, collector and all sessions within the caller's transaction.

    Returns
    -------
    dict[str, object]
        The contract snapshot assembled from one read transaction.
    """
    cursor = await read_cursor(connection, workspace_id)
    collector_row = await read_collector_row(connection, workspace_id)
    session_rows = (
        await connection.execute(
            sa
            .select(sessions.c.projection_json)
            .where(sessions.c.workspace_id == workspace_id)
            .order_by(sessions.c.session_id)
        )
    ).scalars()
    projection_rows = [decode_object(value) for value in session_rows]
    return {
        "version": 1,
        "workspaceId": workspace_id,
        "cursor": cursor,
        "collector": await with_sources(
            connection, workspace_id, _collector_projection(collector_row)
        ),
        "sessions": projection_rows,
    }


async def read_cursor(connection: AsyncConnection, workspace_id: str) -> int:
    """Read only the maximum journal ID belonging to one workspace.

    Example
    -------
    cursor = await read_cursor(connection, "workspace-1")
    assert cursor >= 0  # An empty workspace has cursor zero.

    Returns
    -------
    int
        The workspace's latest local journal cursor, or zero before its first
        event.
    """
    cursor = await connection.scalar(
        sa.select(sa.func.coalesce(sa.func.max(source_events.c.id), 0)).where(
            source_events.c.workspace_id == workspace_id
        )
    )
    return int(cursor or 0)


async def read_detail(
    connection: AsyncConnection,
    workspace_id: str,
    session_id: str,
    after: TurnPageCursor | None = None,
) -> dict[str, object] | None:
    """Read one projection, a bounded turn page and recent provenance.

    For example, a continuation after ``u099`` starts with the next ordered
    turn, even when both turns have the same last event ID.

    Returns
    -------
    dict[str, object] or None
        The session detail record, or ``None`` when the session is unknown.
    """
    session_projection = await load_session_projection(
        connection, workspace_id, session_id
    )
    if session_projection is None:
        return None

    turn_page, next_cursor = await _read_turn_page(
        connection, workspace_id, session_id, after
    )
    recent_rows = (
        await connection.execute(
            sa
            .select(source_events)
            .where(
                source_events.c.workspace_id == workspace_id,
                source_events.c.session_id == session_id,
            )
            .order_by(source_events.c.id.desc())
            .limit(30)
        )
    ).mappings()
    return {
        "session": session_projection,
        "turns": turn_page,
        "nextTurnCursor": next_cursor,
        "recentEvents": [
            {
                "cursor": event.id,
                "source": event.source,
                "eventType": event.event_type,
                "observedAt": event.observed_at,
            }
            for event in recent_rows
        ],
    }


@dc.dataclass(frozen=True, slots=True)
class TurnEvidenceScope:
    """Selected workspace, session and journal revision for one lookup."""

    workspace_id: str
    session_id: str
    revision: int


async def read_turn_evidence(
    connection: AsyncConnection,
    scope: TurnEvidenceScope,
    turn_ids: frozenset[str],
) -> tuple[dict[str, dict[str, object]], list[str]]:
    """Find only requested retained turn IDs within one selected revision.

    Returns
    -------
    tuple[dict[str, dict[str, object]], list[str]]
        Bounded public facts and ambiguous visible author IDs.
    """
    wanted = {turn_id for turn_id in turn_ids if turn_id}
    if not wanted or len(wanted) > _MAX_TURN_EVIDENCE_IDS:
        return {}, []
    if sum(len(turn_id.encode()) for turn_id in wanted) > _MAX_TURN_EVIDENCE_ID_BYTES:
        return {}, sorted(wanted)
    rows = (
        (await connection.execute(_turn_evidence_statement(scope, wanted)))
        .mappings()
        .all()
    )
    if len(rows) > 2 * len(wanted):
        return {}, sorted(wanted)
    return _unambiguous_turn_matches(rows, wanted)


def _unambiguous_turn_matches(
    rows: cabc.Sequence[RowMapping], wanted: set[str]
) -> tuple[dict[str, dict[str, object]], list[str]]:
    """Keep exact turn IDs only when one retained row supplies each ID.

    Returns
    -------
    tuple[dict[str, dict[str, object]], list[str]]
        Public facts and sorted IDs that matched multiple retained rows.
    """
    matches: dict[str, dict[str, object]] = {}
    ambiguous: set[str] = set()
    for row in rows:
        facts = _retained_turn_facts(row)
        for turn_id in {row.user_turn_id, row.assistant_turn_id} & wanted:
            if turn_id in matches:
                ambiguous.add(turn_id)
            else:
                matches[turn_id] = facts
    return (
        {
            turn_id: facts
            for turn_id, facts in matches.items()
            if turn_id not in ambiguous
        },
        sorted(ambiguous),
    )


def _turn_evidence_statement(
    scope: TurnEvidenceScope, wanted: set[str]
) -> sa.Select[tuple[object]]:
    """Restrict one retained-turn lookup by identity, revision and row count.

    Returns
    -------
    sqlalchemy.Select
        Bounded exact-ID query for the selected board revision.
    """
    return (
        sa
        .select(turns)
        .where(
            turns.c.workspace_id == scope.workspace_id,
            turns.c.session_id == scope.session_id,
            turns.c.last_event_id <= scope.revision,
            sa.or_(
                turns.c.user_turn_id.in_(wanted),
                turns.c.assistant_turn_id.in_(wanted),
            ),
        )
        .order_by(turns.c.last_event_id.desc(), turns.c.user_turn_id)
        .limit(2 * len(wanted) + 1)
    )


def _retained_turn_facts(row: RowMapping) -> dict[str, object]:
    """Expose only bounded public facts from one retained turn row.

    Returns
    -------
    dict[str, object]
        Public turn facts without transcript or provider-private fields.
    """
    duration = row.duration_ms
    if not isinstance(duration, int) or not 0 <= duration <= _MAX_JS_SAFE_INTEGER:
        duration = None
    error = decode_object(row.projection_json).get("error")
    return encode_turn_fields(
        domain.Turn(
            user_turn_id=row.user_turn_id,
            state=row.state,
            assistant_turn_id=row.assistant_turn_id,
            duration_ms=duration,
            error=error if isinstance(error, str) else None,
        ),
        include_empty_error=True,
    )


async def _read_turn_page(
    connection: AsyncConnection,
    workspace_id: str,
    session_id: str,
    after: TurnPageCursor | None,
) -> tuple[list[dict[str, object]], str | None]:
    """Read one keyset page and its continuation, bounded by lookahead.

    For example, 101 retained rows produce 100 turns and a continuation.

    Returns
    -------
    tuple[list[dict[str, object]], str | None]
        The decoded turn page and its optional next position.
    """
    turn_query = (
        sa
        .select(turns.c.projection_json, turns.c.last_event_id, turns.c.user_turn_id)
        .where(
            turns.c.workspace_id == workspace_id,
            turns.c.session_id == session_id,
        )
        .order_by(turns.c.last_event_id, turns.c.user_turn_id)
        .limit(TURN_PAGE_SIZE + 1)
    )
    if after is not None:
        turn_query = turn_query.where(
            turns.c.last_event_id >= after.last_event_id
        ).offset(after.rank)
    turn_rows = (await connection.execute(turn_query)).all()
    page = turn_rows[:TURN_PAGE_SIZE]
    next_cursor = None
    if len(turn_rows) > TURN_PAGE_SIZE:
        last = page[-1]
        rank = await connection.scalar(
            sa
            .select(sa.func.count())
            .select_from(turns)
            .where(
                turns.c.workspace_id == workspace_id,
                turns.c.session_id == session_id,
                turns.c.last_event_id == last.last_event_id,
                turns.c.user_turn_id <= last.user_turn_id,
            )
        )
        next_cursor = encode_turn_cursor(
            TurnPageCursor(
                TURN_CURSOR_VERSION,
                cursor_scope_digest(workspace_id, session_id),
                last.last_event_id,
                int(rank or 0),
            )
        )
    return (
        [
            {
                **decode_object(turn.projection_json),
                "lastEventId": turn.last_event_id,
            }
            for turn in page
        ],
        next_cursor,
    )


async def read_events(
    connection: AsyncConnection,
    workspace_id: str,
    after: int,
    limit: int,
) -> list[dict[str, object]]:
    """Read a bounded, ordered batch of committed source events.

    Returns
    -------
    list[dict[str, object]]
        The SSE payloads ordered by their local cursors.
    """
    rows = (
        await connection.execute(
            sa
            .select(source_events)
            .where(
                source_events.c.workspace_id == workspace_id,
                source_events.c.id > after,
            )
            .order_by(source_events.c.id)
            .limit(limit)
        )
    ).mappings()
    events: list[dict[str, object]] = []
    for row in rows:
        event: dict[str, object] = {
            "cursor": row["id"],
            "workspaceId": workspace_id,
            "source": row["source"],
            "eventType": row["event_type"],
            "projection": decode_object(row["projection_json"]),
        }
        if row["session_id"] is not None:
            event["sessionId"] = row["session_id"]
        if row["source"] in {"lody.observe", "session.observe"}:
            event["receivedAt"] = row["received_at"]
        events.append(event)
    return events


def _collector_projection(row: sa.RowMapping | None) -> dict[str, object]:
    """Normalize persisted or initial collector health to the public contract.

    Returns
    -------
    dict[str, object]
        The required collector fields in the public camel-case shape.
    """
    if row is None:
        return {
            "state": "stopped",
            "generation": 0,
            "lastError": None,
            "lastReceivedAt": None,
        }
    return {
        "state": row["state"],
        "generation": row["generation"],
        "lastError": row["last_error"],
        "lastReceivedAt": row["last_received_at"],
    }
