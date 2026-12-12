"""Prevent old catalogue readiness from crossing a collector worker restart."""

import asyncio
import contextlib
import typing as typ
from unittest import mock

import pytest
import test_stale_active_reconciler_reconnect as reconnect_support
from storage_support import as_snapshot

from ishiban import protocol, stale_active_reconciler

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.storage import Store


@contextlib.asynccontextmanager
async def _worker_fixture(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> cabc.AsyncIterator[
    tuple[Store, stale_active_reconciler.StaleActiveReconciler, mock.Mock, int, int]
]:
    """Seed a reconnect and install an observable generation-owned reader.

    Yields
    ------
    tuple[Store, StaleActiveReconciler, Mock, int, int]
        Store, worker, reader spy, old generation, and new generation.
    """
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
        yield store, reconciler, reader, gen1, gen2


@pytest.mark.asyncio
async def test_restarted_worker_waits_for_current_catalogue_before_stale_reads(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A delayed non-idle refresh revokes the previous generation's idle row."""
    async with _worker_fixture(tmp_path, monkeypatch) as (
        store,
        reconciler,
        reader,
        gen1,
        gen2,
    ):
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


@pytest.mark.asyncio
async def test_worker_read_uses_catalogue_revision_captured_after_snapshot(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A worker read uses the revision that guarded its candidate selection."""
    async with _worker_fixture(tmp_path, monkeypatch) as (
        store,
        reconciler,
        reader,
        _gen1,
        gen2,
    ):
        reconnect_support._note_idle_catalogue(reconciler)
        original_snapshot = store.snapshot

        async def snapshot_with_new_catalogue() -> dict[str, object]:
            """Publish a newer eligible revision before candidates are chosen.

            Returns
            -------
            dict[str, object]
                The stored projection read for this sweep.
            """
            snapshot = await original_snapshot()
            reconnect_support._note_idle_catalogue(reconciler)
            return snapshot

        monkeypatch.setattr(store, "snapshot", snapshot_with_new_catalogue)
        expected_revision = reconciler._catalogue_revision + 1
        await reconnect_support._run_one_sweep_then_cancel(
            reconciler, gen2, monkeypatch
        )

    assert reader.read.await_count == 1, (
        "The worker must attempt one targeted read for the eligible stale row."
    )
    assert reader.read.await_args.kwargs == {"catalogue_revision": expected_revision}, (
        "The worker cache key must use the revision captured after the snapshot."
    )
