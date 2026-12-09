"""Unit, property, race, and persistence tests for stale-active reconciliation."""

import asyncio
import contextlib
import json
import typing as typ
from unittest import mock

import pytest
from hypothesis import given
from hypothesis import strategies as st
from storage_support import as_events, as_snapshot, opened_store

from ishiban.domain import Envelope, ObservedSession, Turn
from ishiban.protocol import RawSession, RawSessionStatus
from ishiban.runtime_evidence import STALE_ACTIVE_STATES, is_stale_active_projection
from ishiban.stale_active_reconciler import (
    MAX_STALE_ACTIVE_RECONCILES,
    StaleActiveReconciler,
    select_stale_active_candidates,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from cmd_mox import CmdMox

    from ishiban.storage import Store


def _projection(**overrides: object) -> dict[str, object]:
    """Build one stale-running projection dict with targeted overrides.

    Returns
    -------
    dict[str, object]
        Session projection payload suitable for ``is_stale_active_projection``.
    """
    row: dict[str, object] = {
        "state": "running",
        "removed": False,
        "lastEvidenceGeneration": 1,
        "lastActivityEventId": 10,
    }
    row.update(overrides)
    return row


@pytest.mark.parametrize(
    ("projection", "expected"),
    [
        (None, False),
        (_projection(), True),
        (_projection(lastEvidenceGeneration=2), False),
        (_projection(state="idle"), False),
        (_projection(removed=True), False),
        (_projection(lastActivityEventId=11), False),
    ],
    ids=[
        "missing-projection",
        "stale-running-matching-watermark",
        "fresh-current-generation",
        "already-idle",
        "removed-tombstone",
        "watermark-moved-on",
    ],
)
def test_is_stale_active_projection_enforces_generation_and_watermark(
    projection: dict[str, object] | None, *, expected: bool
) -> None:
    """Only non-removed active states from older generations match the guard."""
    assert (
        is_stale_active_projection(
            projection, generation=2, expected_activity_event_id=10
        )
        is expected
    ), "Stale-active guard must enforce state, generation, and watermark."


@given(
    rows=st.lists(
        st.tuples(
            st.sampled_from(["running", "pending", "waiting", "idle", "unknown"]),
            st.sampled_from(["idle", "running", None]),
            st.integers(min_value=1, max_value=2),
            st.booleans(),
            st.integers(min_value=0, max_value=1_000_000),
        ),
        min_size=0,
        max_size=MAX_STALE_ACTIVE_RECONCILES + 15,
    )
)
def test_select_stale_active_candidates_bounds_and_prioritizes_unarchived(
    rows: list[tuple[str, str | None, int, bool, int]],
) -> None:
    """Selection enforces bound, idle-catalogue check, and unarchived-first order."""
    by_id = {f"s-{idx:03d}": row for idx, row in enumerate(rows)}
    projections = [
        {
            "sessionId": sid,
            "state": row[0],
            "removed": False,
            "lastEvidenceGeneration": row[2],
            "lastActivityEventId": idx + 1,
        }
        for idx, (sid, row) in enumerate(by_id.items())
    ]
    catalogue = [
        RawSession(
            id=sid,
            is_archived=row[3],
            last_message_at=row[4],
            status=RawSessionStatus(type=row[1]) if row[1] is not None else None,
        )
        for sid, row in by_id.items()
    ]
    selected = select_stale_active_candidates(projections, catalogue, generation=2)
    assert len(selected) <= MAX_STALE_ACTIVE_RECONCILES, (
        "Candidate list must respect the per-sweep bound."
    )
    for item in selected:
        row = by_id[item.session_id]
        assert row[0] in STALE_ACTIVE_STATES, "Only stale active states qualify."
        assert row[1] == "idle", "Catalogue must contradict stale state with idle."
        assert row[2] != 2, "Current-generation evidence must not be selected."
    archived_flags = [item.is_archived for item in selected]
    assert archived_flags == sorted(archived_flags), (
        "Unarchived sessions must precede archived sessions."
    )


async def _seed_stale_running_session(store: Store) -> tuple[int, int]:
    """Commit a gen-1 running session followed by a gen-2 metadata reconnect.

    Returns
    -------
    tuple[int, int]
        The new generation number and the stale ``lastActivityEventId`` watermark.
    """
    gen1 = await store.begin_generation()
    running_turn = Turn("t-old", "running", assistant_turn_id="assistant:t-old")
    cursor1 = await store.ingest(
        Envelope(
            1,
            "stream-gen1",
            1,
            1_796_494_697_707,
            "w1",
            "session.changed",
            "s1",
            ObservedSession(
                session_id="s1",
                machine_id="m1",
                title="Parallelize core distance",
                state="running",
                source="persisted",
                freshness="synced",
                latest_turn=running_turn,
                active_turns=[running_turn],
            ),
        ),
        gen1,
    )
    gen2 = await store.begin_generation()
    await store.ingest(
        Envelope(
            1,
            "stream-gen2",
            1,
            1_796_839_875_441,
            "w1",
            "snapshot",
            "s1",
            ObservedSession(
                session_id="s1",
                machine_id="m1",
                title="Parallelize core distance",
                state="unknown",
                source="metadata",
                freshness="synced",
            ),
        ),
        gen2,
    )
    return gen2, cursor1


@contextlib.asynccontextmanager
async def _seeded_reconciler(
    store: Store, *, last_message_at: int | None = None
) -> cabc.AsyncIterator[tuple[StaleActiveReconciler, int, int]]:
    """Seed one stale-running session and open a matching idle-catalogue reconciler.

    Yields
    ------
    tuple[StaleActiveReconciler, int, int]
        Reconciler, current generation, and stale execution watermark.
    """
    gen2, stale_watermark = await _seed_stale_running_session(store)
    reconciler = StaleActiveReconciler(
        store, "leynos", clock_ms=lambda: 1_796_840_000_000
    )
    reconciler.note_catalogue([
        RawSession(
            id="s1",
            machine_id="m1",
            title="Parallelize core distance",
            last_message_at=last_message_at,
            status=RawSessionStatus(type="idle"),
        )
    ])
    try:
        yield reconciler, gen2, stale_watermark
    finally:
        await reconciler.reader.close()


@pytest.mark.parametrize(
    "case",
    [("idle", "failed", True), ("unknown", "completed", False)],
    ids=["persisted-idle-failed-turn", "persisted-unknown-completed-turn"],
)
@pytest.mark.asyncio
async def test_reconciler_clears_stale_running_via_persisted_observe(
    tmp_path: pathlib.Path,
    cmd_mox: CmdMox,
    case: tuple[str, str, bool],
) -> None:
    """Targeted observe replaces stale running state with real persisted outcome."""
    observed_state, turn_state, advances_watermark = case
    latest_turn: dict[str, object] = {
        "userTurnId": "t-final",
        "assistantTurnId": "assistant:t-final",
        "state": turn_state,
    }
    if turn_state == "failed":
        latest_turn["error"] = "Provider timed out"
    observe_json = json.dumps({
        "ok": True,
        "version": 1,
        "workspaceId": "w1",
        "session": {
            "sessionId": "s1",
            "machineId": "m1",
            "title": "Parallelize core distance",
            "archived": False,
            "state": observed_state,
            "source": "persisted",
            "freshness": "synced",
            "latestTurn": latest_turn,
            "activeTurns": [],
        },
    })
    cmd_mox.mock("lody").with_args(
        "session", "observe", "--workspace", "leynos", "--json", "--", "s1"
    ).returns(stdout=observe_json)

    async with opened_store(tmp_path) as store:
        async with _seeded_reconciler(store, last_message_at=1_796_615_661_718) as (
            reconciler,
            gen2,
            stale_watermark,
        ):
            before = as_snapshot(await store.snapshot())["sessions"][0]
            assert before["state"] == "running", (
                "Metadata-only reconnect must initially leave the stale running state."
            )
            assert before["lastEvidenceGeneration"] == 1, (
                "Stale running session retains its prior evidence generation."
            )
            assert await reconciler.reconcile_once(gen2) == 1, (
                "Reconciler must commit the targeted persisted observation."
            )
            assert await reconciler.reconcile_once(gen2) == 0, (
                "A freshly reconciled session must not be re-observed."
            )

        after = as_snapshot(await store.snapshot())["sessions"][0]
        assert after["state"] == observed_state, (
            "Reconciled session must preserve Lody's persisted activity state."
        )
        assert after["activeTurns"] == [], (
            "Stale active turns must be cleared by the persisted snapshot."
        )
        assert after["latestTurn"] is not None, (
            "Persisted final turn outcome must be retained."
        )
        assert after["latestTurn"]["state"] == latest_turn["state"], (
            "Targeted observe preserves the final turn state and diagnostics."
        )
        assert after["lastEvidenceGeneration"] == gen2, (
            "Evidence generation must advance to the current collector generation."
        )
        assert (after["lastActivityEventId"] > stale_watermark) is advances_watermark, (
            "Execution watermark advances only for known persisted states."
        )
        events = as_events(await store.events(after=stale_watermark))
        assert any(
            event["source"] == "lody.observe"
            and event["projection"].get("state") == observed_state
            for event in events
        ), "Reconciled state must be journalled as a replayable observe event."


@pytest.mark.asyncio
async def test_reconciler_refuses_to_overwrite_newer_live_observation(
    tmp_path: pathlib.Path,
) -> None:
    """A live turn arriving during an in-flight read prevents stale overwrite."""
    async with opened_store(tmp_path) as store:
        started = asyncio.Event()
        release = asyncio.Event()

        async def _slow_observe(
            _session_id: str, _revision: int
        ) -> ObservedSession | None:
            """Hold the targeted read open while the live observer commits.

            Returns
            -------
            ObservedSession or None
                An older persisted idle snapshot released after the live turn.
            """
            started.set()
            await release.wait()
            return ObservedSession(
                session_id="s1",
                machine_id="m1",
                title="Parallelize core distance",
                state="idle",
                source="persisted",
                freshness="synced",
                latest_turn=Turn("t-old-done", "completed"),
                active_turns=[],
            )

        async with _seeded_reconciler(store) as (reconciler, gen2, _watermark):
            task = asyncio.create_task(
                reconciler.reconcile_once(gen2, read_session=_slow_observe)
            )
            await started.wait()
            new_turn = Turn("t-fresh", "running", assistant_turn_id="assistant:t-fresh")
            await store.ingest(
                Envelope(
                    1,
                    "stream-gen2",
                    2,
                    1_796_840_005_000,
                    "w1",
                    "session.changed",
                    "s1",
                    ObservedSession(
                        session_id="s1",
                        machine_id="m1",
                        title="Parallelize core distance",
                        state="running",
                        source="persisted",
                        freshness="synced",
                        latest_turn=new_turn,
                        active_turns=[new_turn],
                    ),
                ),
                gen2,
            )
            release.set()
            assert await task == 0, (
                "An in-flight reconcile must abort when live evidence arrives first."
            )

        current = as_snapshot(await store.snapshot())["sessions"][0]
        assert current["state"] == "running", (
            "Newer live running state must survive an older targeted idle read."
        )
        assert current["latestTurn"] is not None, (
            "The newer running turn must remain intact."
        )
        assert current["latestTurn"]["userTurnId"] == "t-fresh", (
            "The newer live turn ID must not be clobbered."
        )


@pytest.mark.asyncio
async def test_reconciler_preserves_state_when_observe_is_unavailable(
    tmp_path: pathlib.Path,
) -> None:
    """Unavailable targeted observe must not fabricate an idle transition."""
    async with opened_store(tmp_path) as store:
        unavailable = mock.AsyncMock(return_value=None)
        async with _seeded_reconciler(store) as (reconciler, gen2, _watermark):
            assert (
                await reconciler.reconcile_once(gen2, read_session=unavailable) == 0
            ), "Failed or unavailable targeted observes must leave state unchanged."

        current = as_snapshot(await store.snapshot())["sessions"][0]
        assert current["state"] == "running", (
            "Unavailable observe must never manufacture an idle transition."
        )
