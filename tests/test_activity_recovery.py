"""Exercise catalogue contradictions during backoff and after reconnect."""

import asyncio
import typing as typ
from unittest import mock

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
        assert await reconciler.reconcile_once(generation) == 1, (
            "A synced running observation should commit."
        )
        running = storage_support.as_snapshot(await store.snapshot())
        assert running["sessions"][0]["state"] == "running", (
            "The selected session must reappear as running."
        )
        assert running["collector"]["lastReceivedAt"] == before["lastReceivedAt"], (
            "Polling must not simulate observer traffic."
        )
        assert await reconciler.reconcile_once(generation) == 0, (
            "A matching row needs no further write."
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
