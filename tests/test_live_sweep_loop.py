"""Prove the native sweep loop's cadence and collector task ownership."""

import asyncio
import dataclasses as dc
import logging
import typing as typ
from unittest import mock

import hypothesis as hyp
import hypothesis.strategies as st
import pytest
import storage_support
from diagnostic_assertions import drain
from sqlalchemy.exc import OperationalError
from test_collector_enrichment import _catalogue_entry
from test_collector_startup import _ready_observer_stream
from test_live_background_regressions import _recent_session

from ishiban import collector as observation
from ishiban.background_state import BackgroundTaskTracker
from ishiban.collector_retry import (
    LIVE_STATUS_SWEEP_INTERVAL_SECONDS,
    run_live_sweeps,
)
from ishiban.live_background_probe import (
    MAX_LIVE_STATUS_PROBES,
    LiveBackgroundSweeper,
    SweepRouting,
)
from ishiban.native_sweep_batch import LIVE_STATUS_CONCURRENCY
from ishiban.storage.collector_boundary import StorageUnavailableError

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from ishiban.domain import NativeUpdate


@dc.dataclass(slots=True)
class RecordingSweeper:
    """Record lifecycle order while failing one sweep before cancellation."""

    calls: list[str] = dc.field(default_factory=list)

    async def wait_for_catalogue(self) -> None:
        """Mark the prerequisite before a sweep begins."""
        self.calls.append("catalogue")

    async def sweep_once(
        self,
        _persist: cabc.Callable[[NativeUpdate], cabc.Awaitable[object]],
        *,
        owner_reads: object,
    ) -> typ.NoReturn:
        """Fail once, then cancel the bounded loop after its next sweep.

        Raises
        ------
        StorageUnavailableError
            On the first sweep to exercise retry.
        asyncio.CancelledError
            On the second sweep to stop the test loop.
        """
        assert owner_reads is None, "Standalone sweeps use their own routing."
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
        factory = mock.Mock(wraps=LiveBackgroundSweeper)

        collector = observation.Collector.primary(
            store,
            "leynos",
            options=observation.CollectorOptions(
                github=False,
                live_sweeper_factory=factory,
                live_sweep_sleep=lambda delay: _blocked_native_sleep(
                    delay, sleep_started, sweep_cancelled
                ),
            ),
        )
        sweeper = collector.live_background
        factory.assert_called_once_with(
            workspace="leynos",
            executable="lody",
            tracker=collector.background_tasks,
            routing=sweeper.routing,
        )
        assert sweeper.owner_reads is not None, "Bind owner reads at construction."
        assert sweeper.routing is not None, "Bind the ownership policy."
        assert sweeper.routing.owner_reads is sweeper.owner_reads, "Share the reader."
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

        async def sweep(_persist: object, *, owner_reads: object) -> int:
            """Complete one sweep so its injected cadence can be observed.

            Returns
            -------
            int
                No changed projections in the empty catalogue.
            """
            assert owner_reads is not None, "The generation must supply its readers."
            assert owner_reads is not sweeper.owner_reads, (
                "Give the native sweep this generation's private binding."
            )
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


@pytest.mark.asyncio
async def test_sweeper_without_owner_reads_skips_peer_status() -> None:
    """A missing peer reader never redirects a secondary probe to the primary."""
    owns = mock.AsyncMock(return_value=False)
    publish = mock.AsyncMock()
    now = 2_000_000_000_000
    sweeper = LiveBackgroundSweeper(
        "selector",
        "lody",
        BackgroundTaskTracker(),
        clock_ms=lambda: now,
        routing=SweepRouting(
            owner_reads=None, owns_session=owns, publish_native=publish
        ),
    )
    sweeper.note_catalogue(
        [_recent_session("peer", now)], {"peer": _catalogue_entry("peer")}
    )
    reader = mock.AsyncMock(return_value=True)
    persist = mock.AsyncMock()
    assert await sweeper.sweep_once(persist, read_status=reader) == 0, "Skip the peer."
    owns.assert_awaited_once_with("peer")
    reader.assert_not_called()
    persist.assert_not_called()
    publish.assert_not_called()


@pytest.mark.asyncio
async def test_unbound_primary_probe_has_no_execution_basis() -> None:
    """A standalone probe can report a result without fabricating a durable basis."""
    now = 2_000_000_000_000
    sweeper = LiveBackgroundSweeper(
        "selector", "lody", BackgroundTaskTracker(), clock_ms=lambda: now
    )
    sweeper.note_catalogue([_recent_session("s1", now)], {"s1": _catalogue_entry("s1")})
    reader = mock.AsyncMock(return_value=True)
    persist = mock.AsyncMock(return_value=True)
    assert await sweeper.sweep_once(persist, read_status=reader) == 1, "Probe primary."
    reader.assert_awaited_once_with("selector", "s1", "lody")
    persist.assert_awaited_once()
    assert persist.await_args is not None, "Capture the primary update."
    assert persist.await_args.args[0].basis is None, (
        "No authoritative storage evidence."
    )


def test_owner_reads_require_a_routing_policy() -> None:
    """Even a route without connected readers must classify each candidate."""
    fields = {field.name: field for field in dc.fields(SweepRouting)}
    policy = fields["owns_session"]
    assert policy.default is dc.MISSING, "Require an explicit ownership policy."
    assert policy.default_factory is dc.MISSING, "Never infer a default route."


@pytest.mark.asyncio
async def test_native_ownership_translates_before_entering_the_sweep(
    tmp_path: Path,
) -> None:
    """A failed ownership check cannot redirect a probe to another provider."""
    async with storage_support.opened_store(tmp_path) as store:
        sweeper = observation.Collector.primary(store, "selector").live_background
        routing = sweeper.routing
        assert routing is not None, "Bind the production ownership adapter."
        fault = OperationalError("private statement", {}, Exception("locked"))
        with mock.patch.object(type(store.registry), "owner", side_effect=fault):
            with pytest.raises(StorageUnavailableError) as translated:
                await routing.owns_session("s1")
            assert translated.value.__cause__ is fault, "Translate at the adapter."
            now = sweeper.clock_ms()
            sweeper.note_catalogue(
                [_recent_session("s1", now)], {"s1": _catalogue_entry("s1")}
            )
            reader = mock.AsyncMock()
            persist = mock.AsyncMock()
            with pytest.raises(StorageUnavailableError):
                await sweeper.sweep_once(persist, read_status=reader)
        reader.assert_not_awaited()
        persist.assert_not_awaited()


def _native_sweeper(session_ids: list[str], *, permits: int) -> LiveBackgroundSweeper:
    """Offer recent sessions to a sweeper that shares ``permits`` with readers.

    Returns
    -------
    LiveBackgroundSweeper
        A sweeper whose catalogue holds every given session.
    """
    now_ms = 2_000_000_000_000
    sweeper = LiveBackgroundSweeper(
        "workspace", "lody", BackgroundTaskTracker(), clock_ms=lambda: now_ms
    )
    sweeper.semaphore = asyncio.Semaphore(permits)
    sweeper.note_catalogue([_recent_session(name, now_ms) for name in session_ids], {})
    return sweeper


@pytest.mark.asyncio
async def test_native_sweep_yields_to_waiting_activity() -> None:
    """A metadata read arriving during a sweep must not wait for its whole page."""
    sessions = [f"s-{index:03d}" for index in range(MAX_LIVE_STATUS_PROBES)]
    sweeper = _native_sweeper(sessions, permits=1)
    started = asyncio.Event()
    resume = asyncio.Event()
    probes: list[str] = []

    async def probe(_workspace: str, session_id: str, _executable: str) -> None:
        """Hold the first permit while an activity reader joins the queue."""
        probes.append(session_id)
        started.set()
        await resume.wait()

    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        group.create_task(sweeper.sweep_once(mock.AsyncMock(), read_status=probe))
        await started.wait()
        resume.set()
        async with sweeper.semaphore:
            ahead = len(probes)
    assert ahead <= LIVE_STATUS_CONCURRENCY, (
        "Only the active worker pool may queue before metadata."
    )
    assert len(probes) == len(sessions), "Fairness must not discard selected probes."


@hyp.given(
    turns=st.lists(st.integers(0, 5), max_size=MAX_LIVE_STATUS_PROBES),
)
@hyp.settings(max_examples=40, deadline=None)
@pytest.mark.asyncio
async def test_native_sweep_bounds_and_completes_every_probe(turns: list[int]) -> None:
    """Whatever order the probes finish in, run each once and few together.

    ``turns`` gives the loop turns that each probe takes. The semaphore admits
    every probe, so that only the worker pool can limit them.
    """
    remaining = {f"s-{index:03d}": count for index, count in enumerate(turns)}
    sweeper = _native_sweeper(list(remaining), permits=MAX_LIVE_STATUS_PROBES)
    active = peak = 0
    probed: list[str] = []

    async def probe(_workspace: str, session_id: str, _executable: str) -> None:
        """Stay active for the chosen number of turns."""
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        for _ in range(remaining[session_id]):
            await asyncio.sleep(0)
        probed.append(session_id)
        active -= 1

    await sweeper.sweep_once(mock.AsyncMock(), read_status=probe)
    assert peak <= LIVE_STATUS_CONCURRENCY, "Bound the active probes."
    assert sorted(probed) == sorted(remaining), "Probe each candidate exactly once."
