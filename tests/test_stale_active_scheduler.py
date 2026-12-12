"""Check stale-active retry pacing and cancellation-owned reader cleanup."""

import asyncio
import logging
import typing as typ
from unittest import mock

import pytest
import storage_support
from sqlalchemy.exc import OperationalError
from test_stale_active_reconciler import _seed_stale_running_session, _seeded_reconciler

from ishiban import protocol, stale_active_reconciler

if typ.TYPE_CHECKING:
    import pathlib


@pytest.mark.asyncio
async def test_storage_outage_retries_and_closes_generation_reader(
    tmp_path: pathlib.Path,
) -> None:
    """One transient store failure is retried and cancellation closes the reader."""
    async with storage_support.opened_store(tmp_path) as store:
        generation, _watermark = await _seed_stale_running_session(store)
        reader = mock.Mock(
            read=mock.AsyncMock(return_value=None), close=mock.AsyncMock()
        )
        second_sweep = asyncio.Event()
        sleeps = 0

        async def sleep(_seconds: float) -> None:
            """Release the first retry and hold the worker after its next sweep."""
            nonlocal sleeps
            sleeps += 1
            if sleeps == 2:
                second_sweep.set()
                await asyncio.Event().wait()

        reconciler = stale_active_reconciler.StaleActiveReconciler(
            store,
            "leynos",
            stale_active_reconciler.StaleActiveOptions(
                reader_factory=lambda: reader, sleep=sleep
            ),
        )
        reconciler.note_catalogue([
            protocol.RawSession(id="s1", status=protocol.RawSessionStatus(type="idle"))
        ])
        original_snapshot = store.snapshot
        calls = 0

        async def snapshot_once_unavailable() -> dict[str, object]:
            """Fail one real store-boundary call before returning saved state.

            Returns
            -------
            dict[str, object]
                The current public snapshot after the injected outage.

            Raises
            ------
            OperationalError
                On the first attempt, before the retry can read the store.
            """
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OperationalError("SELECT", {}, Exception("unavailable"))
            return await original_snapshot()

        with mock.patch.object(
            store, "snapshot", side_effect=snapshot_once_unavailable
        ):
            task = asyncio.create_task(reconciler.run_forever(lambda: generation))
            try:
                await asyncio.wait_for(second_sweep.wait(), 2)
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
        assert calls == 2, "The scheduler must retry after a neutral storage error."
        reader.close.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_sweep_diagnostic_has_only_bounded_aggregate_outcomes(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The summary explains skipped reads without exposing session identity."""
    async with (
        storage_support.opened_store(tmp_path) as store,
        _seeded_reconciler(store) as (reconciler, generation, _watermark),
    ):
        with caplog.at_level(logging.INFO, logger="ishiban.stale_active_reconciler"):
            await reconciler.reconcile_once(
                generation, read_session=mock.AsyncMock(return_value=None)
            )
    summaries = [
        record.getMessage()
        for record in caplog.records
        if "operation=stale_active_reconcile" in record.getMessage()
    ]
    assert len(summaries) == 1, "Each completed sweep needs one summary."
    assert "unavailable=1" in summaries[0], (
        "An unavailable targeted read must appear as a bounded aggregate count."
    )
    assert "s1" not in summaries[0], "The summary must not reveal session identity."
    assert "w1" not in summaries[0], "The summary must not reveal workspace identity."
