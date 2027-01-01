"""Check publication coalescing across successful and failed sweeps."""

import asyncio

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from ishiban.stale_active_scheduler import CatalogueSignal, StaleActiveScheduler
from ishiban.storage.collector_boundary import StorageUnavailableError


async def _wait_for_signal(signal: CatalogueSignal, delay: float, count: int) -> None:
    """Exercise the real pause with a burst or a short quiet interval."""
    if signal.is_set():
        await signal.pause(delay)
        return
    async with asyncio.TaskGroup() as tasks:
        pause = tasks.create_task(signal.pause(delay if count else 0.005))
        await asyncio.sleep(0)
        assert not pause.done(), "A quiet scheduler must wait for a signal or expiry."
        for _ in range(count):
            signal.set()
    assert signal.is_set() == bool(count), "A timeout must not invent a publication."


@pytest.mark.asyncio
@example(rounds=[(0, True, 2), (0, True, 0), (1, False, 0), (0, False, 1)])
@settings(deadline=None, max_examples=50)
@given(
    rounds=st.lists(
        st.tuples(st.integers(0, 3), st.booleans(), st.integers(0, 3)),
        min_size=1,
        max_size=20,
    )
)
async def test_publications_only_shorten_the_next_pause(
    rounds: list[tuple[int, bool, int]],
) -> None:
    """A burst during a sweep buys one early wake, even on a storage failure."""
    started = 0
    pauses: list[bool] = []

    async def sweep() -> int:
        """Publish the next burst and optionally fail before the pause.

        Returns
        -------
        int
            No rows were written on success.

        Raises
        ------
        StorageUnavailableError
            When the generated sweep models an outage.
        """
        nonlocal started
        assert not scheduler.published.is_set(), "Consume the previous wake first."
        count, fails, _ = rounds[started]
        started += 1
        await asyncio.sleep(0)
        for _ in range(count):
            scheduler.published.set()
        if fails:
            raise StorageUnavailableError
        return 0

    async def pause(delay: float) -> None:
        """Wait for a sweep signal, a later burst, or a quiet expiry.

        Raises
        ------
        StopAsyncIteration
            After the final generated sweep.
        """
        pending = scheduler.published.is_set()
        pauses.append(pending)
        await _wait_for_signal(scheduler.published, delay, rounds[started - 1][2])
        if len(pauses) == len(rounds):
            raise StopAsyncIteration

    scheduler = StaleActiveScheduler(sleep=pause)
    scheduler.published.set()
    async with asyncio.timeout(5):
        with pytest.raises(StopAsyncIteration):
            await scheduler.run(sweep)
    assert pauses == [count > 0 for count, _, _ in rounds], (
        "Only a publication since the last clear can end this pause early."
    )
    assert started == len(rounds), "Each completed pause admits one more sweep."
