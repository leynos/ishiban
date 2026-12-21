"""Verify refusal scheduling separately from the asynchronous refresh runner."""

import asyncio
from unittest import mock

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ishiban.collector_health import ReconciliationOutcome
from ishiban.refresh_policy import (
    RefreshEvent,
    RefreshOutcome,
    RefreshSchedule,
    refresh_outcome,
)
from ishiban.source_health import HealthState, SourceGeneration
from ishiban.source_refresh import RefreshReports, RefreshRunner, RefreshSink


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        ("provider_failure", "unavailable"),
        ("deadline_expired", "timeout"),
        ("identity_conflict", "disabled"),
        ("early_poll", "deferred"),
    ],
)
def test_refresh_outcome(event: RefreshEvent, expected: RefreshOutcome) -> None:
    """Keep provider errors distinct from an exhausted refresh budget."""
    assert refresh_outcome(event) == expected, "Preserve the originating decision."


@given(
    start=st.integers(min_value=-10_000, max_value=10_000),
    interval=st.integers(min_value=1, max_value=900),
    elapsed=st.integers(min_value=0, max_value=1000),
)
def test_only_a_refused_admission_advances_the_poll(
    start: int, interval: int, elapsed: int
) -> None:
    """Neither a cancelled wait nor a healthy refresh resets a refusal deadline."""
    initial = RefreshSchedule()
    assert initial.delay(start, blocked=True) == 0, "Always admit the first poll."
    schedule = initial.admitted(start, interval, blocked=True)
    now = start + elapsed
    assert schedule.next_refusal_poll == start + interval, "Anchor to admission."
    assert schedule.delay(now, blocked=False) == 0, "Healthy reads bypass deferral."
    resumed = schedule.admitted(now, interval, blocked=False)
    assert resumed == schedule, "A healthy read leaves the refusal deadline intact."
    assert resumed.delay(now, blocked=True) == max(0, interval - elapsed), (
        "A refused reconnect waits only for the unexpired portion."
    )


@pytest.mark.parametrize(
    ("phase", "writable", "current"),
    [
        ("following", 8, 8),
        ("disconnected", 8, None),
        ("stopped", 8, None),
        ("disabled", None, None),
    ],
)
def test_generation_access_for_cached_and_live_reads(
    phase: HealthState, writable: int | None, current: int | None
) -> None:
    """Retain evidence during a disconnect but suppress a disabled attachment."""
    source = SourceGeneration(8, phase)
    assert source.writable == writable, "Guard commits and cached overlays together."
    assert source.current == current, "Reject live probes of inactive generations."


@pytest.mark.asyncio
async def test_slot_wait_does_not_consume_the_next_refusal_interval() -> None:
    """Charge the refusal interval from admission rather than the earlier request."""
    slots = asyncio.Semaphore(1)
    started = asyncio.Event()
    now = 10.0

    def clock() -> float:
        """Signal the initial clock sample before the refresh waits for a slot.

        Returns
        -------
        float
            The monotonic time advanced by the test.
        """
        started.set()
        return now

    def advance(delay: float) -> None:
        """Simulate the entire pacing sleep without waiting in real time."""
        nonlocal now
        now += delay

    runner = RefreshRunner(
        slots,
        RefreshReports(mock.Mock(spec=RefreshSink)),
        mock.AsyncMock(side_effect=advance),
        clock,
    )
    operation = mock.AsyncMock(return_value=ReconciliationOutcome.COMPLETE)
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks, slots:
        queued = tasks.create_task(runner.run(operation, blocked=True))
        await started.wait()
        assert not queued.done(), "Hold the refresh at the occupied slot."
        operation.assert_not_awaited()
        now = 50.0
    operation.assert_awaited_once_with()
    now = 100.0
    await runner.run(operation, blocked=True)
    assert now == pytest.approx(350), (
        "Start the 300-second interval at admission, not at time 10."
    )
    assert operation.await_count == 2, "Admit the second poll when the interval ends."


@pytest.mark.asyncio
async def test_cancelled_pacing_sleep_preserves_the_original_deadline() -> None:
    """A cancelled refusal wait neither runs the operation nor postpones the poll."""
    sleep = mock.AsyncMock(side_effect=asyncio.CancelledError)
    clock = mock.Mock(return_value=50)
    runner = RefreshRunner(
        asyncio.Semaphore(1), RefreshReports(mock.Mock(spec=RefreshSink)), sleep, clock
    )
    operation = mock.AsyncMock(return_value=ReconciliationOutcome.COMPLETE)
    await runner.run(operation, blocked=True)
    for instant in (100, 200):
        clock.return_value = instant
        with pytest.raises(asyncio.CancelledError):
            await runner.run(operation, blocked=True)
    assert sleep.await_args_list == [mock.call(250), mock.call(150)], (
        "Both waits must target the same deadline of 350."
    )
    operation.assert_awaited_once_with()
    clock.return_value = 350
    await runner.run(operation, blocked=True)
    assert operation.await_count == 2, "The next due poll must run without deferral."
