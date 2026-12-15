"""Exercise catalogue contradictions during backoff and after reconnect."""

import asyncio
import typing as typ
from unittest import mock

import msgspec
import pytest
import storage_support
from stale_active_reader_support import stub_reader_factory
from test_stale_active_reconciler import _seeded_reconciler

from ishiban.collector_retry import RefreshLoop
from ishiban.domain import ObservedSession, Turn
from ishiban.protocol import RawSession, RawSessionStatus
from ishiban.storage.collector_boundary import StorageUnavailableError

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ishiban.stale_active_reconciler import StaleActiveReconciler
    from tests.storage_contracts import Snapshot


async def _confirmed_transition(
    reconciler: StaleActiveReconciler, generation: int, expected: str
) -> Snapshot:
    """Check that exactly one write confirms the selected activity.

    Returns
    -------
    Snapshot
        The board after the confirmed transition.
    """
    assert await reconciler.reconcile_once(generation) == 1, (
        f"Confirm the transition to {expected}."
    )
    snapshot = storage_support.as_snapshot(await reconciler.store.snapshot())
    assert snapshot["sessions"][0]["state"] == expected, (
        f"The board should show {expected}."
    )
    assert await reconciler.reconcile_once(generation) == 0, (
        "Do not repeat a confirmed transition."
    )
    return snapshot


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["completed", "failed"])
@pytest.mark.parametrize("reconnect", [False, True])
async def test_catalogue_recovers_running_and_terminal_activity(
    tmp_path: Path, outcome: str, *, reconnect: bool
) -> None:
    """Only exact reads can reverse activity, without simulating observer traffic."""
    terminal = ObservedSession(
        session_id="s1",
        state="idle",
        source="persisted",
        freshness="synced",
        latest_turn=Turn("old", outcome),
    )
    turn = Turn("new", "running")
    active = ObservedSession(
        session_id="s1",
        state="running",
        source="persisted",
        freshness="synced",
        latest_turn=turn,
        active_turns=[turn],
    )
    reader = mock.AsyncMock(side_effect=[terminal, None, active, terminal])
    async with (
        storage_support.opened_store(tmp_path) as store,
        _seeded_reconciler(store, reader_factory=stub_reader_factory(reader)) as (
            reconciler,
            generation,
            _,
        ),
    ):
        await store.health("disconnected", generation, "Observer exited")
        before = storage_support.as_snapshot(await store.snapshot())["collector"]
        assert await reconciler.reconcile_once(generation) == 1, (
            "The stale running row must reconcile."
        )
        idle = storage_support.as_snapshot(await store.snapshot())
        assert idle["sessions"][0]["state"] == "idle", (
            "A terminal turn leaves no active work."
        )
        latest = idle["sessions"][0]["latestTurn"]
        assert latest is not None, "The latest outcome must survive reconciliation."
        assert latest["state"] == outcome, "Failure and completion must stay distinct."
        if reconnect:
            generation = await store.begin_generation()
            await store.health("following", generation, None)
        reconciler.note_catalogue([
            RawSession(id="s1", status=RawSessionStatus(type="running"))
        ])
        assert await reconciler.reconcile_once(generation) == 0, (
            "An unavailable read cannot confirm running."
        )
        running = await _confirmed_transition(reconciler, generation, "running")
        assert running["collector"]["lastReceivedAt"] == before["lastReceivedAt"], (
            "Polling must not simulate observer traffic."
        )
        if not reconnect:
            reconciler.note_catalogue([
                RawSession(id="s1", status=RawSessionStatus(type="idle"))
            ])
            assert await reconciler.reconcile_once(generation) == 1, (
                "Backoff must catch a later terminal turn."
            )


@pytest.mark.asyncio
async def test_retry_during_refusal_preserves_disconnect(tmp_path: Path) -> None:
    """Even a periodic catalogue storage fault cannot claim a live observer."""
    async with storage_support.opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await store.health("disconnected", generation, "Observer refused")
        refresh = RefreshLoop(
            store,
            generation,
            mock.AsyncMock(side_effect=StorageUnavailableError()),
            mock.AsyncMock(side_effect=[None, asyncio.CancelledError]),
            disconnected=True,
        )
        with pytest.raises(asyncio.CancelledError):
            await refresh.run(None, start_immediately=False)
        snapshot = storage_support.as_snapshot(await store.snapshot())
        assert snapshot["collector"]["state"] == "disconnected", (
            "A storage retry cannot restore the observer."
        )
        assert snapshot["collector"]["lastError"] == "Observer refused", (
            "Retain the disconnect cause through retries."
        )


@pytest.mark.asyncio
async def test_permission_request_needs_a_synced_waiting_read(tmp_path: Path) -> None:
    """Polling confirms a permission wait and its resumption without guessing."""
    turn = Turn("active", "running")
    running = ObservedSession(
        session_id="s1",
        state="running",
        source="persisted",
        freshness="synced",
        latest_turn=turn,
        active_turns=[turn],
    )
    waiting = msgspec.structs.replace(running, state="waiting")
    reader = mock.AsyncMock(side_effect=[running, waiting, running])
    async with (
        storage_support.opened_store(tmp_path) as store,
        _seeded_reconciler(store, reader_factory=stub_reader_factory(reader)) as (
            reconciler,
            generation,
            _,
        ),
    ):
        await store.health("disconnected", generation, "Polling")
        transitions = (("requestPermission", "waiting"), ("running", "running"))
        for status, expected in transitions:
            reconciler.note_catalogue([
                RawSession(id="s1", status=RawSessionStatus(type=status))
            ])
            if status == "requestPermission":
                assert await reconciler.reconcile_once(generation) == 0, (
                    "Reject a running observation that contradicts the permission wait."
                )
            await _confirmed_transition(reconciler, generation, expected)
