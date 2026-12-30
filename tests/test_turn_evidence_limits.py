"""Prove that a retained-turn lookup decorates only IDs it fully resolved."""

import contextlib
import dataclasses as dc
import json
import sqlite3
import typing as typ
from unittest import mock

import pytest
import sqlalchemy as sa
from batch_activity_support import seed_unknown_sessions
from hypothesis import example, given, settings
from hypothesis import strategies as st
from read_count_assertions import counted_reads
from sqlalchemy.ext.asyncio import create_async_engine
from storage_support import opened_store

from ishiban.domain import Turn
from ishiban.history_facts import attribute_turns, check_turn_scope
from ishiban.storage.models import turns
from ishiban.storage.turn_evidence import TurnEvidenceScope, read_turn_evidence
from ishiban.turn_fields import encode_turn_fields

if typ.TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncConnection

BYTE_BUDGET = 2 * 1024 * 1024
SCOPE = TurnEvidenceScope("w1", "s1", 5)


@dc.dataclass(frozen=True, slots=True)
class RetainedTurn:
    """One generated journal row and the scope that owns it."""

    user: str
    assistant: str | None
    session: str
    event: int
    workspace: str = "w1"

    @property
    def ids(self) -> set[str]:
        """The identities that can match a visible author."""
        return {self.user} | ({self.assistant} if self.assistant else set())

    @property
    def is_in_scope(self) -> bool:
        """Whether the lookup for ``SCOPE`` may read this row."""
        return (
            self.workspace == SCOPE.workspace_id
            and self.session == SCOPE.session_id
            and self.event <= SCOPE.revision
        )


def _empty_connection() -> mock.Mock:
    """Answer every query with no rows and record whether one ran.

    Returns
    -------
    mock.Mock
        A stand-in whose ``execute`` can be inspected.
    """
    result = mock.Mock()
    result.mappings.return_value.all.return_value = []
    return mock.Mock(execute=mock.AsyncMock(return_value=result))


@example(count=0)
@example(count=1)
@example(count=250)
@example(count=251)
@settings(max_examples=20)
@given(count=st.integers(min_value=0, max_value=400))
@pytest.mark.asyncio
async def test_id_count_boundary(count: int) -> None:
    """Too many IDs stop the lookup, and every unchecked ID is reported."""
    wanted = frozenset(f"turn-{index}" for index in range(count))
    connection = _empty_connection()
    facts, blocked, _ = await read_turn_evidence(connection, SCOPE, wanted)
    assert facts == {}, "No retained row can supply a fact."
    assert blocked == (sorted(wanted) if count > 250 else []), (
        "Report every ID that the lookup did not check."
    )
    assert connection.execute.await_count == (1 if 0 < count <= 250 else 0), (
        "Query only a non-empty request within the limit."
    )


@example(spare=0, others=0)
@example(spare=-1, others=0)
@settings(max_examples=20, deadline=None)
@given(
    spare=st.integers(min_value=-3, max_value=3),
    others=st.integers(min_value=0, max_value=5),
)
@pytest.mark.asyncio
async def test_combined_byte_boundary(spare: int, others: int) -> None:
    """The budget counts UTF-8 bytes across all IDs, not characters."""
    short = {f"{index}" for index in range(others)}
    size = BYTE_BUDGET - spare - others
    wanted = frozenset(short | {"é" * (size // 2) + "x" * (size % 2)})
    connection = _empty_connection()
    _, blocked, limit = await read_turn_evidence(connection, SCOPE, wanted)
    is_blocked = spare < 0
    assert blocked == (sorted(wanted) if is_blocked else []), (
        "One byte over the budget must block every requested ID."
    )
    assert limit == ("oversize" if is_blocked else None), "Name the limit met."
    assert connection.execute.await_count == (0 if is_blocked else 1), (
        "Never send an oversized request to the database."
    )


async def _store_turns(connection: AsyncConnection, rows: list[RetainedTurn]) -> None:
    """Write generated rows directly, so impossible journals stay reachable."""
    await connection.run_sync(turns.metadata.create_all)
    if rows:
        await connection.execute(
            sa.insert(turns),
            [
                {
                    "workspace_id": row.workspace,
                    "session_id": row.session,
                    "user_turn_id": row.user,
                    "assistant_turn_id": row.assistant,
                    "state": "completed",
                    "duration_ms": 1,
                    "last_event_id": row.event,
                    "projection_json": "{}",
                }
                for row in rows
            ],
        )


_IDS = st.sampled_from("abcdef")


def _expected_owners(
    rows: list[RetainedTurn], wanted: frozenset[str]
) -> tuple[dict[str, str], list[str]]:
    """Work out which wanted IDs have one owner and which must stay undecorated.

    Returns
    -------
    tuple[dict[str, str], list[str]]
        The owning user turn by ID, then the IDs that are ambiguous or, when
        more turns match than the lookup reads, every wanted ID.
    """
    matching = [row for row in rows if row.is_in_scope and row.ids & wanted]
    if len(matching) > 2 * len(wanted):
        return {}, sorted(wanted)
    owners = {
        turn_id: [row.user for row in matching if turn_id in row.ids]
        for turn_id in wanted
    }
    unique = {turn_id: users[0] for turn_id, users in owners.items() if len(users) == 1}
    return unique, sorted(key for key, users in owners.items() if len(users) > 1)


@example(
    rows=[RetainedTurn("a", "b", "s1", 1, "w2"), RetainedTurn("a", "c", "s1", 1)],
    wanted=frozenset({"a", "b", "c"}),
)
@settings(max_examples=60, deadline=None)
@given(
    rows=st.lists(
        st.builds(
            RetainedTurn,
            workspace=st.sampled_from(["w1", "w2"]),
            user=_IDS,
            assistant=st.none() | _IDS,
            session=st.sampled_from(["s1", "s1", "other"]),
            event=st.integers(min_value=1, max_value=6),
        ),
        max_size=8,
        unique_by=lambda row: (row.workspace, row.session, row.user),
    ),
    wanted=st.frozensets(_IDS, min_size=1),
)
@pytest.mark.asyncio
async def test_only_uniquely_matched_ids_carry_facts(
    rows: list[RetainedTurn], wanted: frozenset[str]
) -> None:
    """An ID gets facts only when one in-scope row supplies it."""
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as connection:
            await _store_turns(connection, rows)
            facts, blocked, _ = await read_turn_evidence(connection, SCOPE, wanted)
    finally:
        await engine.dispose()
    users = {turn_id: fact.user_turn_id for turn_id, fact in facts.items()}
    assert (users, blocked) == _expected_owners(rows, wanted), (
        "Attach one turn's facts and report each ID that several turns supply."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("duration", [-1, 2**53])
@pytest.mark.parametrize("error", [{"code": 5}, ["failed"], 5])
async def test_damaged_turn_facts_are_omitted(
    tmp_path: Path, duration: int, error: object
) -> None:
    """An unusable duration or error does not hide the turn's state."""
    async with opened_store(tmp_path) as store:
        await seed_unknown_sessions(store, ["s1"])
        with (
            contextlib.closing(
                sqlite3.connect(tmp_path / "ishiban.sqlite3")
            ) as connection,
            connection,
        ):
            connection.execute(
                "INSERT INTO turns VALUES ('w1', 's1', 't1', NULL, 'failed', ?, 1, ?)",
                (duration, json.dumps({"error": error})),
            )
        facts, blocked, limit = await store.turn_evidence.read(
            "s1", 99, frozenset({"t1"})
        )
    published = {
        turn_id: encode_turn_fields(turn, include_empty_error=True)
        for turn_id, turn in facts.items()
    }
    assert published == {"t1": {"userTurnId": "t1", "state": "failed"}}, (
        "Publish only the facts that the browser can accept."
    )
    assert (blocked, limit) == ([], None), (
        "A damaged detail does not make the ID ambiguous."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rows", "wanted", "category"),
    [
        ([], frozenset(), "empty_scope"),
        ([], frozenset(map(str, range(251))), "oversize"),
        ("abc", frozenset({"z"}), "incomplete"),
        ("ab", frozenset({"z"}), "ambiguous"),
    ],
)
async def test_limited_lookups_name_their_limit(
    rows: str, wanted: frozenset[str], category: str
) -> None:
    """Storage returns a fixed reason and leaves the counting to its caller."""
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as connection:
            await _store_turns(
                connection, [RetainedTurn(user, "z", "s1", 1) for user in rows]
            )
            with counted_reads():
                evidence = await read_turn_evidence(connection, SCOPE, wanted)
    finally:
        await engine.dispose()
    assert evidence.limit == category, "Name why some IDs stay undecorated."


@pytest.mark.parametrize(
    ("wanted", "limit"),
    [
        (set(), "empty_scope"),
        (set(map(str, range(250))), None),
        (set(map(str, range(251))), "oversize"),
        ({"é" * (BYTE_BUDGET // 2)}, None),
        ({"é" * (BYTE_BUDGET // 2), "x"}, "oversize"),
    ],
    ids=["empty", "full-count", "over-count", "full-bytes", "over-bytes"],
)
def test_turn_scope_before_query(wanted: set[str], limit: str | None) -> None:
    """The domain enforces both bounds before a repository is involved."""
    rejected = check_turn_scope(wanted)
    assert (rejected.limit if rejected else None) == limit, "Apply both ID budgets."


def test_attribution_preserves_unique_ids_in_ambiguous_rows() -> None:
    """An assistant collision does not hide a distinct user ID."""
    first = Turn("a", "failed", assistant_turn_id="shared")
    second = Turn("b", "completed", assistant_turn_id="shared")
    evidence = attribute_turns({"a", "shared"}, (first, second), row_count=2)
    assert evidence.facts == {"a": first}, "Keep only the unique requested ID."
    assert evidence.undecorated == ["shared"], "Suppress the shared assistant."
    assert evidence.limit == "ambiguous", "Name the conflicting rows."


def test_incomplete_turn_selection_blocks_every_id() -> None:
    """The sentinel row makes every match unsafe, even a unique one."""
    candidates = [Turn(str(i), "failed", assistant_turn_id="shared") for i in range(5)]
    evidence = attribute_turns({"0", "shared"}, candidates, row_count=len(candidates))
    assert evidence.limit == "incomplete", "Five rows exceed the two-ID limit."
    assert evidence.undecorated == ["0", "shared"], "Block both requested IDs."
    assert not evidence.facts, "No attribution is safe after a partial lookup."


@pytest.mark.parametrize("field", ["state", "user_turn_id"])
def test_turn_facts_are_immutable(field: str) -> None:
    """A caller cannot change the facts shared by two matching turn IDs."""
    turn = Turn("a", "completed")
    with pytest.raises(AttributeError):
        setattr(turn, field, "changed")
