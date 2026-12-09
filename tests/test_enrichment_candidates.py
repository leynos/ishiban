"""Verify pure candidate selection for collector activity and family recency."""

import asyncio
import json
import operator

import hypothesis as hyp
import pytest
from hypothesis import strategies as st

from ishiban.domain import ObservedSession, Turn
from ishiban.enrichment_candidates import (
    reconcile_idle_contradiction,
    resolve_multi_session_families,
    select_recency_candidates,
    select_unknown_activity_candidates,
)
from ishiban.protocol import RawSession, RawSessionStatus
from ishiban.session_status import decode_confirmed_idle_status
from ishiban.task_ownership import run_bounded_workers


def test_unknown_candidates_prioritize_unarchived_and_recent() -> None:
    """Unarchived recent unknown sessions sort ahead of archived ones."""
    projections: list[dict[str, object]] = [
        {"sessionId": "arch", "state": "unknown", "removed": False, "archived": True},
        {"sessionId": "known", "state": "idle", "removed": False, "archived": False},
        {"sessionId": "gone", "state": "unknown", "removed": True, "archived": False},
        {"sessionId": "older", "state": "unknown", "removed": False, "archived": False},
        {"sessionId": "newer", "state": "unknown", "removed": False, "archived": False},
    ]
    catalogue = [
        RawSession(id="arch", is_archived=True, last_message_at=9_000),
        RawSession(id="known", is_archived=False, last_message_at=8_000),
        RawSession(id="gone", is_archived=False, last_message_at=7_000),
        RawSession(id="older", is_archived=False, last_message_at=1_000),
        RawSession(id="newer", is_archived=False, last_message_at=5_000),
    ]
    selected = select_unknown_activity_candidates(projections, catalogue)
    assert [item.session_id for item in selected] == ["newer", "older", "arch"], (
        "Unknown candidates must skip known or removed rows and prefer "
        "unarchived recent sessions."
    )


def test_recency_candidates_skip_singletons_and_unchanged_members() -> None:
    """Only multi-session family members with missing or stale recency queue."""
    catalogue = [
        RawSession(id="solo", is_archived=False, last_message_at=9_000),
        RawSession(id="root-live", is_archived=False, last_message_at=2_000),
        RawSession(
            id="child-live",
            parent_session_id="root-live",
            is_archived=False,
            last_message_at=5_000,
        ),
        RawSession(id="root-arch", is_archived=True, last_message_at=6_000),
        RawSession(
            id="child-arch",
            parent_session_id="root-arch",
            is_archived=False,
            last_message_at=7_000,
        ),
    ]
    checked = {"removed": False, "recencyChecked": True, "recencyActivityEventId": 1}
    projections: list[dict[str, object]] = [
        {"sessionId": "solo", "removed": False, "lastActivityEventId": 1},
        {"sessionId": "root-live", "lastActivityEventId": 1, **checked},
        {"sessionId": "child-live", "lastActivityEventId": 2, **checked},
        {"sessionId": "root-arch", "removed": False, "lastActivityEventId": 1},
        {"sessionId": "child-arch", "removed": False, "lastActivityEventId": 1},
    ]
    selected = select_recency_candidates(
        projections, catalogue, checked_message_at={"root-live": 2_000.0}
    )
    assert [item.session_id for item in selected] == [
        "child-live",
        "child-arch",
        "root-arch",
    ], "Singletons and checked members skip; unarchived roots sort first."

    bumped = select_recency_candidates(
        projections, catalogue, checked_message_at={"root-live": 1_500.0}
    )
    assert any(item.session_id == "root-live" for item in bumped), (
        "Advancing lastMessageAt must trigger a fresh recency probe."
    )


@hyp.given(
    edges=st.lists(
        st.tuples(
            st.integers(min_value=0, max_value=5),
            st.one_of(st.none(), st.integers(min_value=0, max_value=6)),
        ),
        max_size=6,
        unique_by=operator.itemgetter(0),
    )
)
def test_family_resolution_is_order_independent(
    edges: list[tuple[int, int | None]],
) -> None:
    """Catalogue order never changes multi-session family grouping or cycle roots."""
    sessions = [
        RawSession(
            id=f"s-{node}",
            parent_session_id=f"s-{parent}" if parent is not None else None,
        )
        for node, parent in edges
    ]
    forward = resolve_multi_session_families(sessions)
    backward = resolve_multi_session_families(list(reversed(sessions)))
    assert forward == backward, (
        "Multi-session family resolution must not depend on catalogue ordering."
    )
    assert all(len(members) >= 2 for members in forward.values()), (
        "Single-session families must never enter multi-session family recency."
    )


def test_reconcile_idle_contradiction_clears_orphaned_running_turn() -> None:
    """Confirmed idle status clears orphaned active turns without dropping terminals."""
    orphaned = ObservedSession(
        session_id="s1",
        state="running",
        source="persisted",
        freshness="synced",
        latest_turn=Turn(user_turn_id="t1", state="running"),
        active_turns=[Turn(user_turn_id="t1", state="running")],
    )
    cleared = reconcile_idle_contradiction(orphaned, is_confirmed_idle=True)
    assert cleared.state == "idle", "Confirmed idle status must clear stale running."
    assert cleared.active_turns == [], "Confirmed idle status must clear activeTurns."
    assert cleared.latest_turn is None, "Orphaned non-terminal turn must be cleared."

    kept = reconcile_idle_contradiction(orphaned, is_confirmed_idle=False)
    assert kept == orphaned, "Unconfirmed status must leave observation unchanged."

    with_terminal = ObservedSession(
        session_id="s2",
        state="pending",
        source="persisted",
        freshness="synced",
        latest_turn=Turn(user_turn_id="t2", state="failed", error="boom"),
        active_turns=[Turn(user_turn_id="t3", state="pending")],
    )
    cleared_terminal = reconcile_idle_contradiction(
        with_terminal, is_confirmed_idle=True
    )
    assert cleared_terminal.state == "idle", "Confirmed idle must clear pending."
    assert cleared_terminal.latest_turn == with_terminal.latest_turn, (
        "Terminal latestTurn evidence must be preserved when clearing orphaned turns."
    )


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            {
                "ok": True,
                "sessionId": "s1",
                "status": {"type": "idle"},
                "activeTurn": None,
            },
            True,
        ),
        (
            {
                "ok": True,
                "sessionId": "s1",
                "status": {"type": "idle"},
                "activeTurn": {"id": "t1"},
            },
            False,
        ),
        (
            {
                "ok": True,
                "sessionId": "s1",
                "status": {"type": "running"},
                "activeTurn": None,
            },
            False,
        ),
        (
            {"ok": True, "sessionId": "other", "status": {"type": "idle"}},
            None,
        ),
    ],
)
def test_decode_confirmed_idle_status(
    payload: dict[str, object], *, expected: bool | None
) -> None:
    """Decode ``lody session status`` idle confirmation strictly by session ID."""
    raw = json.dumps(payload).encode()
    assert decode_confirmed_idle_status(raw, expected_session_id="s1") is expected, (
        "Idle confirmation requires matching sessionId, idle status, and no activeTurn."
    )


def test_unknown_candidates_prioritize_sidecar_active_overlays_first() -> None:
    """Sessions showing active via sidecar overlay sort ahead of newer unknowns."""
    projections: list[dict[str, object]] = [
        {"sessionId": "newer", "state": "unknown", "removed": False},
        {"sessionId": "stale-sidecar", "state": "unknown", "removed": False},
    ]
    catalogue = [
        RawSession(id="newer", last_message_at=9_000),
        RawSession(
            id="stale-sidecar",
            last_message_at=1_000,
            status=RawSessionStatus(type="idle"),
        ),
    ]
    selected = select_unknown_activity_candidates(
        projections, catalogue, prioritized_ids=frozenset({"stale-sidecar"})
    )
    assert [item.session_id for item in selected] == ["stale-sidecar", "newer"], (
        "Prioritized sidecar-active unknowns must sort first."
    )
    assert selected[0].catalogue_idle is True, (
        "Catalogue idle status must propagate onto the candidate."
    )


@pytest.mark.asyncio
async def test_run_bounded_workers_caps_active_concurrency() -> None:
    """Bounded worker pool never exceeds its concurrency cap across queued items."""
    active = 0
    peak = 0
    seen: list[int] = []

    async def work(item: int) -> None:
        """Record concurrent execution depth for one queued item."""
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        seen.append(item)
        active -= 1

    await run_bounded_workers(list(range(8)), work, concurrency=2)
    assert peak == 2, "Bounded worker pool must cap active tasks at concurrency."
    assert sorted(seen) == list(range(8)), "Every queued item must complete."
