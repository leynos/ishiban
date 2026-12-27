"""Check publication coalescing across successful and failed sweeps."""

import asyncio

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ishiban.stale_active_scheduler import StaleActiveScheduler
from ishiban.storage.collector_boundary import StorageUnavailableError


@pytest.mark.asyncio
@settings(deadline=None, max_examples=50)
@given(
    rounds=st.lists(
        st.tuples(st.integers(0, 3), st.booleans()), min_size=1, max_size=20
    )
)
async def test_publications_only_shorten_the_next_pause(
    rounds: list[tuple[int, bool]],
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
        count, fails = rounds[started]
        started += 1
        await asyncio.sleep(0)
        for _ in range(count):
            scheduler.published.set()
        if fails:
            raise StorageUnavailableError
        return 0

    async def pause(delay: float) -> None:
        """Advance a quiet interval immediately and exercise real early wakes.

        Raises
        ------
        StopAsyncIteration
            After the final generated sweep.
        """
        pending = scheduler.published.is_set()
        pauses.append(pending)
        if pending:
            await scheduler.published.pause(delay)
        if len(pauses) == len(rounds):
            raise StopAsyncIteration

    scheduler = StaleActiveScheduler(sleep=pause)
    scheduler.published.set()
    async with asyncio.timeout(5):
        with pytest.raises(StopAsyncIteration):
            await scheduler.run(sweep)
    assert pauses == [count > 0 for count, _ in rounds], (
        "Only a publication since the last clear can end this pause early."
    )
    assert started == len(rounds), "Each completed pause admits one more sweep."
