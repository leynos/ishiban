"""Read-only access to retained turn evidence for the session viewer.

``Store`` exposes this as ``store.turn_evidence`` in the same way as
``store.enrichment``, so history reads keep their own boundary without adding
another public method to the journal store. Reuse it only for exact-ID turn
lookups made by the session history reader.
"""

import dataclasses as dc
import logging
import typing as typ

import sqlalchemy as sa

from ishiban import diagnostics, domain
from ishiban.storage.collector_boundary import storage_call
from ishiban.storage.models import turns
from ishiban.storage.serialization import decode_object
from ishiban.storage.turn_fields import encode_turn_fields

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.engine import RowMapping
    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

_LOGGER = logging.getLogger(__name__)
_MAX_TURN_EVIDENCE_IDS = 250
_MAX_TURN_EVIDENCE_ID_BYTES = 2 * 1024 * 1024


@dc.dataclass(frozen=True, slots=True)
class TurnEvidenceScope:
    """Selected workspace, session and journal revision for one lookup."""

    workspace_id: str
    session_id: str
    revision: int


def _limited_evidence(
    outcome: typ.Literal[
        "turn_evidence.empty_scope",
        "turn_evidence.oversize",
        "turn_evidence.incomplete",
        "turn_evidence.ambiguous",
    ],
) -> None:
    """Count a lookup that cannot decorate every requested message."""
    diagnostics.record_read_outcome(outcome)
    category = outcome.removeprefix("turn_evidence.")
    _LOGGER.debug("operation=turn_evidence category=%s", category)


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
) -> tuple[dict[str, dict[str, object]], list[str]]:
    """Find only requested retained turn IDs within one selected revision.

    Returns
    -------
    tuple[dict[str, dict[str, object]], list[str]]
        Bounded public facts and ambiguous visible author IDs.
    """
    wanted = {turn_id for turn_id in turn_ids if turn_id}
    if not wanted:
        _limited_evidence("turn_evidence.empty_scope")
        return {}, []
    if _exceeds_evidence_limits(wanted):
        _limited_evidence("turn_evidence.oversize")
        return {}, sorted(wanted)
    rows = (
        (await connection.execute(_turn_evidence_statement(scope, wanted)))
        .mappings()
        .all()
    )
    if len(rows) > 2 * len(wanted):
        _limited_evidence("turn_evidence.incomplete")
        return {}, sorted(wanted)
    matches, ambiguous = _unambiguous_turn_matches(rows, wanted)
    if ambiguous:
        _limited_evidence("turn_evidence.ambiguous")
    return matches, ambiguous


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
    error = decode_object(row.projection_json).get("error")
    return encode_turn_fields(
        domain.Turn(
            user_turn_id=row.user_turn_id,
            state=row.state,
            assistant_turn_id=row.assistant_turn_id,
            duration_ms=row.duration_ms,
            error=error if isinstance(error, str) else None,
        ),
        include_empty_error=True,
    )


@dc.dataclass(frozen=True, slots=True)
class StoreTurnEvidence:
    """Bind one workspace's journal engine to bounded turn-evidence reads."""

    engine: AsyncEngine
    workspace_id: str
    require_initialized: cabc.Callable[[], None]

    async def read(
        self, session_id: str, revision: int, turn_ids: frozenset[str]
    ) -> tuple[dict[str, dict[str, object]], list[str]]:
        """Read bounded historical turn facts for exact selected author IDs.

        For example, ``await store.turn_evidence.read("s1", 4, frozenset({"t1"}))``
        returns the public facts for turn ``t1`` at revision 4.

        Returns
        -------
        tuple[dict[str, dict[str, object]], list[str]]
            Matching public turn facts and ambiguous IDs, without message text.
            ``storage_call`` reports an unreadable journal as
            ``StorageUnavailableError``.
        """
        self.require_initialized()
        scope = TurnEvidenceScope(self.workspace_id, session_id, revision)
        return await storage_call(self._read(scope, turn_ids))

    async def _read(
        self, scope: TurnEvidenceScope, turn_ids: frozenset[str]
    ) -> tuple[dict[str, dict[str, object]], list[str]]:
        """Run one lookup inside its own read transaction.

        Returns
        -------
        tuple[dict[str, dict[str, object]], list[str]]
            For example, an ID with no retained turn appears in neither value.
        """
        async with self.engine.connect() as connection, connection.begin():
            return await read_turn_evidence(connection, scope, turn_ids)
