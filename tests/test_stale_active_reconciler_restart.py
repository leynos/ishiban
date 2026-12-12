"""Prevent old catalogue readiness from crossing a collector worker restart."""

import asyncio
import typing as typ
from unittest import mock

import pytest
import test_stale_active_reconciler_reconnect as reconnect_support
from storage_support import as_snapshot

from ishiban import protocol, stale_active_reconciler

if typ.TYPE_CHECKING:
    import pathlib


@pytest.mark.asyncio
async def test_restarted_worker_waits_for_current_catalogue_before_stale_reads(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A delayed non-idle refresh revokes the previous generation's idle row."""
    async with reconnect_support._reconnected_reconciler(tmp_path, monkeypatch) as (
        store,
        reconciler,
        gen1,
        gen2,
    ):
        reader = mock.Mock(
            read=mock.AsyncMock(return_value=None),
            close=mock.AsyncMock(),
        )
        monkeypatch.setattr(reconciler, "_new_reader", lambda: reader)
        refreshed = asyncio.Event()
        allow_refresh = asyncio.Event()
        swept = asyncio.Event()
        pause = asyncio.Event()

        async def _delayed_refresh() -> None:
            """Publish the current non-idle catalogue only after the test gate."""
            await allow_refresh.wait()
            reconciler.note_catalogue([
                protocol.RawSession(
                    id=reconnect_support.SESSION_ID,
                    status=protocol.RawSessionStatus(type="running"),
                )
            ])
            refreshed.set()

        async def _pause_after_sweep(_seconds: float) -> None:
            """Signal a completed worker sweep before the next interval."""
            swept.set()
            await pause.wait()

        monkeypatch.setattr(
            stale_active_reconciler.asyncio, "sleep", _pause_after_sweep
        )
        refresh_task = asyncio.create_task(_delayed_refresh())
        worker = asyncio.create_task(reconciler.run_forever(lambda: gen2))
        try:
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(swept.wait(), 0.1)
            assert reader.read.await_count == 0, (
                "A new worker must not use the old idle catalogue while refresh waits."
            )
            allow_refresh.set()
            await asyncio.wait_for(refreshed.wait(), 2)
            await asyncio.wait_for(swept.wait(), 2)
            assert reader.read.await_count == 0, (
                "Current running status must suppress the stale-active read."
            )
            current = as_snapshot(await store.snapshot())["sessions"][0]
            assert current["lastEvidenceGeneration"] == gen1, (
                "No old idle row may advance evidence to the new generation."
            )
        finally:
            allow_refresh.set()
            worker.cancel()
            with pytest.raises(asyncio.CancelledError):
                await worker
            await refresh_task
