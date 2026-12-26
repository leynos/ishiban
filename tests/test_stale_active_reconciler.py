"""Persistence and race tests for stale-active reconciliation."""

import asyncio
import contextlib
import json
import typing as typ
from unittest import mock

import pytest
import storage_support
from stale_active_reader_support import (
    _SeededReconcilerSetup,
    _SeededSession,
    owned_blocked_reconcile,
    stub_reader_factory,
)

from ishiban.domain import Envelope, ObservedSession, Turn
from ishiban.stale_active_candidates import IdleCatalogueRow
from ishiban.stale_active_reconciler import (
    StaleActiveOptions,
    StaleActiveReconciler,
)
from ishiban.stale_active_scheduler import StaleActiveScheduler

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from cmd_mox import CmdMox

    from ishiban.stale_active_read import TargetedReader


async def _seed_stale_running_session(
    store: storage_support.Store, *, latest_turn: Turn | None = None
) -> tuple[int, int]:
    """Commit a gen-1 running session followed by a gen-2 metadata reconnect.

    Returns
    -------
    tuple[int, int]
        The new generation number and the stale ``lastActivityEventId`` watermark.
    """
    gen1 = await store.begin_generation()
    previous_turn = latest_turn or Turn(
        "t-old", "running", assistant_turn_id="assistant:t-old"
    )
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
                latest_turn=previous_turn,
                active_turns=[previous_turn]
                if previous_turn.state == "running"
                else [],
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
    store: storage_support.Store,
    *,
    setup: _SeededReconcilerSetup | None = None,
    reader_factory: cabc.Callable[[], TargetedReader] | None = None,
    sleep: cabc.Callable[[float], cabc.Awaitable[None]] = asyncio.sleep,
) -> cabc.AsyncIterator[tuple[StaleActiveReconciler, int, int]]:
    """Seed one stale-running session and open a matching idle-catalogue reconciler.

    Yields
    ------
    tuple[StaleActiveReconciler, int, int]
        Reconciler, current generation, and stale execution watermark.
    """
    selected = setup if setup is not None else _SeededReconcilerSetup()
    selected_seed = selected.seed if selected.seed is not None else _SeededSession()
    gen2, stale_watermark = await _seed_stale_running_session(
        store, latest_turn=selected_seed.latest_turn
    )
    reconciler = StaleActiveReconciler(
        store,
        "leynos",
        StaleActiveOptions(
            clock_ms=lambda: 1_796_840_000_000,
            reader_factory=reader_factory,
            scheduler=StaleActiveScheduler(sleep),
            publication_scope=selected.publication_scope,
        ),
    )
    reconciler.note_catalogue([
        IdleCatalogueRow(
            session_id="s1",
            is_archived=False,
            last_message_at=float(selected_seed.last_message_at or 0),
        )
    ])
    yield reconciler, gen2, stale_watermark


def _stub_final_observation(
    cmd_mox: CmdMox, observed_state: str, turn_state: str
) -> dict[str, object]:
    """Mock a persisted final turn returned by one targeted Lody observe.

    Returns
    -------
    dict[str, object]
        The final turn payload supplied to the mocked observation response.
    """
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
    return latest_turn


@pytest.mark.parametrize(
    "case",
    [("idle", "failed", True), ("unknown", "completed", False)],
    ids=["persisted-idle-failed-turn", "persisted-unknown-completed-turn"],
)
@pytest.mark.asyncio
async def test_reconciler_clears_stale_running_via_persisted_observe(
    tmp_path: Path,
    cmd_mox: CmdMox,
    case: tuple[str, str, bool],
) -> None:
    """Targeted observe replaces stale running state with real persisted outcome."""
    observed_state, turn_state, advances_watermark = case
    latest_turn = _stub_final_observation(cmd_mox, observed_state, turn_state)

    async with storage_support.opened_store(tmp_path) as store:
        async with _seeded_reconciler(
            store,
            setup=_SeededReconcilerSetup(
                seed=_SeededSession(last_message_at=1_796_615_661_718)
            ),
        ) as (
            reconciler,
            gen2,
            stale_watermark,
        ):
            before = storage_support.as_snapshot(await store.snapshot())["sessions"][0]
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

        after = storage_support.as_snapshot(await store.snapshot())["sessions"][0]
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
        events = storage_support.as_events(await store.events(after=stale_watermark))
        assert any(
            event["source"] == "lody.observe"
            and event["projection"].get("state") == observed_state
            for event in events
        ), "Reconciled state must be journalled as a replayable observe event."


async def _persist_newer_running_turn(
    store: storage_support.Store, generation: int
) -> None:
    """Commit the live turn that must supersede an in-flight stale read."""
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
        generation,
    )


@pytest.mark.asyncio
async def test_reconciler_refuses_to_overwrite_newer_live_observation(
    tmp_path: Path,
) -> None:
    """A live turn arriving during an in-flight read prevents stale overwrite."""
    async with storage_support.opened_store(tmp_path) as store:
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

        async with _seeded_reconciler(
            store, reader_factory=stub_reader_factory(_slow_observe)
        ) as (reconciler, gen2, _watermark):
            task = asyncio.create_task(reconciler.reconcile_once(gen2))
            async with owned_blocked_reconcile(task, release):
                await asyncio.wait_for(started.wait(), 2)
                await _persist_newer_running_turn(store, gen2)
                release.set()
                assert await task == 0, (
                    "In-flight reconcile must abort when live evidence arrives first."
                )

        current = storage_support.as_snapshot(await store.snapshot())["sessions"][0]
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
    tmp_path: Path,
) -> None:
    """Unavailable targeted observe must not fabricate an idle transition."""
    async with storage_support.opened_store(tmp_path) as store:
        unavailable = mock.AsyncMock(return_value=None)
        async with _seeded_reconciler(
            store, reader_factory=stub_reader_factory(unavailable)
        ) as (reconciler, gen2, _watermark):
            assert await reconciler.reconcile_once(gen2) == 0, (
                "Failed or unavailable targeted observes must leave state unchanged."
            )

        current = storage_support.as_snapshot(await store.snapshot())["sessions"][0]
        assert current["state"] == "running", (
            "Unavailable observe must never manufacture an idle transition."
        )


@pytest.mark.asyncio
async def test_reconciler_refuses_missing_turn_after_failed_outcome(
    tmp_path: Path,
) -> None:
    """An idle result without a turn cannot erase a proven failed outcome."""
    failed_turn = Turn("t-old", "failed", error="Provider timed out")
    missing_turn = mock.AsyncMock(
        return_value=ObservedSession(
            session_id="s1", state="idle", source="persisted", freshness="synced"
        )
    )
    async with (
        storage_support.opened_store(tmp_path) as store,
        _seeded_reconciler(
            store,
            setup=_SeededReconcilerSetup(seed=_SeededSession(latest_turn=failed_turn)),
            reader_factory=stub_reader_factory(missing_turn),
        ) as (
            reconciler,
            generation,
            watermark,
        ),
    ):
        before_cursor = await store.current_cursor()
        assert await reconciler.reconcile_once(generation) == 0, (
            "Missing latest-turn evidence must decline the targeted write."
        )
        assert await store.current_cursor() == before_cursor, (
            "Declined reconciliation must not advance the journal cursor."
        )
        current = storage_support.as_snapshot(await store.snapshot())["sessions"][0]
        assert current["state"] == "running", (
            "The previous active state must survive the incomplete read."
        )
        latest = current["latestTurn"]
        assert latest is not None, "The proven turn must remain present."
        assert latest["state"] == "failed", (
            "The last known failed outcome must remain visible."
        )
        assert current["lastActivityEventId"] == watermark, (
            "Declined reconciliation must retain the execution watermark."
        )
