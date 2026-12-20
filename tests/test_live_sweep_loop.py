"""Prove the native sweep loop's cadence and collector task ownership."""

import asyncio
import dataclasses as dc
import logging
import typing as typ
from unittest import mock

import pytest
import storage_support
from diagnostic_assertions import drain
from test_collector_startup import _ready_observer_stream

from ishiban import collector as observation
from ishiban.background_state import BackgroundTaskTracker
from ishiban.collector_retry import (
    LIVE_STATUS_SWEEP_INTERVAL_SECONDS,
    run_live_sweeps,
)
from ishiban.live_background_probe import LiveBackgroundSweeper
from ishiban.storage.collector_boundary import StorageUnavailableError

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from ishiban.domain import CatalogueEntry


@dc.dataclass(slots=True)
class RecordingSweeper:
    """Record lifecycle order while failing one sweep before cancellation."""

    calls: list[str] = dc.field(default_factory=list)

    async def wait_for_catalogue(self) -> None:
        """Mark the prerequisite before a sweep begins."""
        self.calls.append("catalogue")

    async def sweep_once(
        self, _persist: cabc.Callable[[CatalogueEntry], cabc.Awaitable[object]]
    ) -> typ.NoReturn:
        """Fail once, then cancel the bounded loop after its next sweep.

        Raises
        ------
        StorageUnavailableError
            On the first sweep to exercise retry.
        asyncio.CancelledError
            On the second sweep to stop the test loop.
        """
        self.calls.append("sweep")
        if self.calls.count("sweep") == 1:
            raise StorageUnavailableError
        raise asyncio.CancelledError


@pytest.mark.asyncio
async def test_live_sweep_loop_waits_retries_and_uses_injected_cadence(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Wait for a catalogue, then retry after exactly the native interval."""
    sweeper = RecordingSweeper()
    wait_for_catalogue = mock.AsyncMock(wraps=sweeper.wait_for_catalogue)
    delays: list[float] = []

    async def sleep(delay: float) -> None:
        """Record the loop delay without waiting for wall time."""
        delays.append(delay)
        sweeper.calls.append("sleep")
        await asyncio.sleep(0)

    with (
        caplog.at_level(logging.WARNING, logger="ishiban.collector"),
        mock.patch.object(RecordingSweeper, "wait_for_catalogue", wait_for_catalogue),
        pytest.raises(asyncio.CancelledError),
    ):
        await run_live_sweeps(
            typ.cast("LiveBackgroundSweeper", sweeper), mock.AsyncMock(), sleep=sleep
        )
    wait_for_catalogue.assert_awaited_once_with()
    assert sweeper.calls == ["catalogue", "sweep", "sleep", "sweep"], (
        "A failed native sweep must retry after the injected cadence."
    )
    assert delays == [LIVE_STATUS_SWEEP_INTERVAL_SECONDS] == [90.0], (
        "Native sweep pacing must use its 90-second interval."
    )
    drain()
    assert any(
        "Live background sweep storage unavailable; retrying later."
        in record.getMessage()
        for record in caplog.records
    ), "A storage fault must be reported before the next sweep."


async def _blocked_native_sleep(
    delay: float, started: asyncio.Event, cancelled: asyncio.Event
) -> None:
    """Hold injected sweep pacing until its owning collector cancels it."""
    assert delay == LIVE_STATUS_SWEEP_INTERVAL_SECONDS, (
        "Collector wiring must preserve the native sweep interval."
    )
    started.set()
    try:
        await asyncio.Event().wait()
    finally:
        cancelled.set()


@pytest.mark.asyncio
async def test_ready_collector_owns_and_reaps_native_sweep_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ready observer starts native sweeping and cancellation reaps it."""
    _ready_observer_stream(monkeypatch)
    sweep_started = asyncio.Event()
    sleep_started = asyncio.Event()
    sweep_cancelled = asyncio.Event()
    refresh_cancelled = asyncio.Event()
    async with storage_support.opened_store(tmp_path) as store:
        sweeper = LiveBackgroundSweeper("leynos", "lody", BackgroundTaskTracker())

        collector = observation.Collector(
            store,
            "leynos",
            options=observation.CollectorOptions(
                github=False,
                live_sweeper_factory=lambda _workspace, _executable, _tracker: sweeper,
                live_sweep_sleep=lambda delay: _blocked_native_sleep(
                    delay, sleep_started, sweep_cancelled
                ),
            ),
        )
        collector.generation = await store.begin_generation()

        async def refresh(
            _initial: object, *, start_immediately: bool, health: object = None
        ) -> None:
            """Publish a catalogue and hold the companion refresh task."""
            _ = health
            assert start_immediately, "The ready observer must start refresh now."
            sweeper.note_catalogue([], {})
            try:
                await asyncio.Event().wait()
            finally:
                refresh_cancelled.set()

        async def sweep(_persist: object) -> int:
            """Complete one sweep so its injected cadence can be observed.

            Returns
            -------
            int
                No changed projections in the empty catalogue.
            """
            sweep_started.set()
            await asyncio.sleep(0)
            return 0

        monkeypatch.setattr(collector, "_refresh", refresh)
        monkeypatch.setattr(sweeper, "sweep_once", sweep)
        following = asyncio.create_task(collector._follow())
        try:
            await asyncio.wait_for(sleep_started.wait(), timeout=2)
        finally:
            following.cancel()
            await asyncio.gather(following, return_exceptions=True)
        assert sweep_started.is_set(), "The native sweep must run before pacing."
        assert sweep_cancelled.is_set(), "Following teardown must reap sweep pacing."
        assert refresh_cancelled.is_set(), "Following teardown must reap refresh."
