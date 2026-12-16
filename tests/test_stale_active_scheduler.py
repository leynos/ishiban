"""Check stale-active retry pacing and cancellation-owned reader cleanup."""

import asyncio
import logging
import re
import typing as typ
from unittest import mock

import pytest
import storage_support
from diagnostic_assertions import drain
from sqlalchemy.exc import OperationalError
from stale_active_reader_support import stub_reader_factory
from test_stale_active_reconciler import _seed_stale_running_session, _seeded_reconciler

from ishiban import protocol, stale_active_reconciler
from ishiban.domain import ObservedSession
from ishiban.stale_active_read import UnavailableRead

if typ.TYPE_CHECKING:
    import pathlib


def _sweep_summaries(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Read only fixed aggregate reconciliation summaries from captured logs.

    Returns
    -------
    list[str]
        Completed stale-active sweep summaries.
    """
    drain()
    return [
        record.getMessage()
        for record in caplog.records
        if "operation=stale_active_reconcile" in record.getMessage()
    ]


@pytest.mark.asyncio
async def test_storage_outage_retries_and_closes_generation_reader(
    tmp_path: pathlib.Path,
) -> None:
    """One transient store failure is retried and cancellation closes the reader."""
    async with storage_support.opened_store(tmp_path) as store:
        generation, _watermark = await _seed_stale_running_session(store)
        reader = mock.Mock(
            read_outcome=mock.AsyncMock(return_value=UnavailableRead()),
            close=mock.AsyncMock(),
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
    unavailable = mock.AsyncMock(return_value=None)
    async with (
        storage_support.opened_store(tmp_path) as store,
        _seeded_reconciler(store, reader_factory=stub_reader_factory(unavailable)) as (
            reconciler,
            generation,
            _watermark,
        ),
    ):
        with caplog.at_level(logging.INFO, logger="ishiban.stale_active_reconciler"):
            await reconciler.reconcile_once(generation)
    summaries = _sweep_summaries(caplog)
    assert len(summaries) == 1, "Each completed sweep needs one summary."
    assert "unavailable=1" in summaries[0], (
        "An unavailable targeted read must appear as a bounded aggregate count."
    )
    assert "s1" not in summaries[0], "The summary must not reveal session identity."
    assert "w1" not in summaries[0], "The summary must not reveal workspace identity."


@pytest.mark.asyncio
async def test_store_rejection_has_generic_redacted_sweep_outcome(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A store no-op need not mean that the execution watermark moved."""
    observed = mock.AsyncMock(
        return_value=ObservedSession(
            session_id="s1",
            machine_id="m1",
            title="current",
            state="idle",
            source="persisted",
            freshness="synced",
        )
    )
    async with (
        storage_support.opened_store(tmp_path) as store,
        _seeded_reconciler(store, reader_factory=stub_reader_factory(observed)) as (
            reconciler,
            generation,
            _watermark,
        ),
    ):
        with (
            mock.patch.object(
                stale_active_reconciler,
                "reconcile_stale_observation",
                new=mock.AsyncMock(return_value=None),
            ),
            caplog.at_level(logging.INFO, logger="ishiban.stale_active_reconciler"),
        ):
            await reconciler.reconcile_once(generation)
    summaries = _sweep_summaries(caplog)
    assert len(summaries) == 1, "One completed sweep produces one summary."
    assert re.fullmatch(
        r"operation=stale_active_reconcile candidates=1 committed=0 "
        r"unavailable=0 ineligible=0 not_synced=0 catalogue_changed=0 "
        r"rejected=1 elapsed_ms=\d+",
        summaries[0],
    ), "The summary must use the generic rejection label and fixed safe fields."


@pytest.mark.asyncio
async def test_catalogue_refresh_wakes_an_active_sweep(tmp_path: pathlib.Path) -> None:
    """A new catalogue during a read must bypass the next minute of waiting."""
    async with storage_support.opened_store(tmp_path) as store:
        generation, _ = await _seed_stale_running_session(store)
        rows = [
            protocol.RawSession(id="s1", status=protocol.RawSessionStatus(type="idle"))
        ]
        revisited = asyncio.Event()

        def refresh(_session: str, _revision: int) -> None:
            """Publish once, then signal the first read of the replacement page."""
            if callback.await_count == 1:
                reconciler.note_catalogue(rows)
            else:
                revisited.set()

        callback = mock.AsyncMock(side_effect=refresh)
        reconciler = stale_active_reconciler.StaleActiveReconciler(
            store,
            "leynos",
            stale_active_reconciler.StaleActiveOptions(
                reader_factory=stub_reader_factory(callback)
            ),
        )
        reconciler.note_catalogue(rows)
        task = asyncio.create_task(reconciler.run_forever(lambda: generation))
        try:
            async with asyncio.timeout(3):
                await revisited.wait()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert callback.await_count == 2, "One replacement catalogue wakes one sweep."
