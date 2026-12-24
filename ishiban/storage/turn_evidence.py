"""Read-only access to retained turn evidence for the session viewer.

``Store`` exposes this as ``store.turn_evidence`` in the same way as
``store.enrichment``, so history reads keep their own boundary without adding
another public method to the journal store. Reuse it only for exact-ID turn
lookups made by the session history reader. A lookup returns the limit that it
met, and its caller decides how to report it.
"""

import dataclasses as dc
import typing as typ

import sqlalchemy as sa

from ishiban import domain
from ishiban.history_facts import TurnEvidence
from ishiban.storage.collector_boundary import storage_call
from ishiban.storage.models import turns
from ishiban.storage.serialization import decode_object
from ishiban.turn_fields import MAX_TURN_ERROR_CHARS

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.engine import RowMapping
    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

_MAX_TURN_EVIDENCE_IDS = 250
_MAX_TURN_EVIDENCE_ID_BYTES = 2 * 1024 * 1024


@dc.dataclass(frozen=True, slots=True)
class TurnEvidenceScope:
    """Selected workspace, session and journal revision for one lookup."""

    workspace_id: str
    session_id: str
    revision: int


def _exceeds_evidence_limits(wanted: set[str]) -> bool:
    """Bound one lookup by its ID count and their combined UTF-8 size.

    Returns
    -------
    bool
        For example, 251 distinct IDs are too many for one lookup.
    """
    if len(wanted) > _MAX_TURN_EVIDENCE_IDS:
        return True
    return sum(len(turn_id.encode()) for turn_id in wanted) > (
        _MAX_TURN_EVIDENCE_ID_BYTES
    )


async def read_turn_evidence(
    connection: AsyncConnection,
    scope: TurnEvidenceScope,
    turn_ids: frozenset[str],
) -> TurnEvidence:
    """Find only requested retained turn IDs within one selected revision.

    Returns
    -------
    TurnEvidence
        Bounded turn facts, the author IDs without any and the limit met.
    """
    wanted = {turn_id for turn_id in turn_ids if turn_id}
    if not wanted:
        return TurnEvidence({}, [], "empty_scope")
    if _exceeds_evidence_limits(wanted):
        return TurnEvidence({}, sorted(wanted), "oversize")
    rows = (
        (await connection.execute(_turn_evidence_statement(scope, wanted)))
        .mappings()
        .all()
    )
    if len(rows) > 2 * len(wanted):
        return TurnEvidence({}, sorted(wanted), "incomplete")
    matches, ambiguous = _unambiguous_turn_matches(rows, wanted)
    return TurnEvidence(matches, ambiguous, "ambiguous" if ambiguous else None)


def _unambiguous_turn_matches(
    rows: cabc.Sequence[RowMapping], wanted: set[str]
) -> tuple[dict[str, domain.Turn], list[str]]:
    """Keep exact turn IDs only when one retained row supplies each ID.

    Returns
    -------
    tuple[dict[str, domain.Turn], list[str]]
        Turn facts and sorted IDs that matched multiple retained rows.
    """
    matches: dict[str, domain.Turn] = {}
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


def _retained_turn_facts(row: RowMapping) -> domain.Turn:
    """Keep only bounded turn facts from one retained turn row.

    Returns
    -------
    domain.Turn
        Turn facts without transcript or provider-private fields. A duration
        that is not an integer is absent.
    """
    error = decode_object(row.projection_json).get("error")
    duration = row.duration_ms
    return domain.Turn(
        user_turn_id=row.user_turn_id,
        state=row.state,
        assistant_turn_id=row.assistant_turn_id,
        duration_ms=duration if isinstance(duration, int) else None,
        # The adapter truncates what it publishes. This also bounds what a
        # lookup of up to 250 IDs holds if a damaged row stores longer text.
        error=error[:MAX_TURN_ERROR_CHARS] if isinstance(error, str) else None,
    )


@dc.dataclass(frozen=True, slots=True)
class StoreTurnEvidence:
    """Bind one workspace's journal engine to bounded turn-evidence reads."""

    engine: AsyncEngine
    workspace_id: str
    require_initialized: cabc.Callable[[], None]

    async def read(
        self, session_id: str, revision: int, turn_ids: frozenset[str]
    ) -> TurnEvidence:
        """Read bounded historical turn facts for exact selected author IDs.

        For example, ``await store.turn_evidence.read("s1", 4, frozenset({"t1"}))``
        returns the facts for turn ``t1`` at revision 4.

        Returns
        -------
        TurnEvidence
            Matching turn facts, without message text.
            ``storage_call`` reports an unreadable journal as
            ``StorageUnavailableError``.
        """
        self.require_initialized()
        scope = TurnEvidenceScope(self.workspace_id, session_id, revision)
        return await storage_call(self._read(scope, turn_ids))

    async def _read(
        self, scope: TurnEvidenceScope, turn_ids: frozenset[str]
    ) -> TurnEvidence:
        """Run one lookup inside its own read transaction.

        Returns
        -------
        TurnEvidence
            For example, an ID with no retained turn appears in neither value.
        """
        async with self.engine.connect() as connection, connection.begin():
            return await read_turn_evidence(connection, scope, turn_ids)
