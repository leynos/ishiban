"""Exercise owner-scoped read invariants across inputs and completion orders.

Check the history adapter, shared CLI permit and SQLite sidecar through their
public interfaces so that the generated cases also cover persistence and
cancellation behaviour.
"""

import asyncio
import datetime as dt
import tempfile
from pathlib import Path

import hypothesis
import pytest
from hypothesis import strategies as st
from test_activity_cache import _initialized_cache, _journal_url, _projection

from ishiban.history_time import MAX_TIMESTAMP_CHARS, valid_history_time
from ishiban.task_ownership import read_permit, shield_read


@hypothesis.given(st.text(), st.datetimes(), st.integers(min_value=0, max_value=100))
def test_history_time_retains_only_bounded_aware_inputs(
    arbitrary: str, instant: dt.datetime, digits: int
) -> None:
    """Only unchanged, timezone-aware history timestamps can cross the adapter."""
    naive = instant.isoformat(timespec="seconds")
    assert valid_history_time(naive) is None, "Reject missing timezones."
    fraction = "." + "1" * digits if digits else ""
    aware = f"{naive}{fraction}Z"
    expected = aware if len(aware) <= MAX_TIMESTAMP_CHARS else None
    assert valid_history_time(aware) == expected, "Enforce the bound before parsing."
    parsed = valid_history_time(arbitrary)
    if parsed is not None:
        assert parsed == arbitrary, "Keep the original metadata."
        assert len(parsed) <= MAX_TIMESTAMP_CHARS, "Bound retained input."
        assert dt.datetime.fromisoformat(parsed).tzinfo is not None, "Require a zone."


@pytest.mark.asyncio
@hypothesis.given(
    order=st.permutations(("finish", "cancel", "resume")), cancel_loader=st.booleans()
)
async def test_one_permit_per_shielded_read(
    order: list[str], *, cancel_loader: bool
) -> None:
    """A cancelled waiter cannot release capacity ahead of its live loader."""
    semaphore = asyncio.BoundedSemaphore(1)
    start = asyncio.Event()
    finish = asyncio.Event()
    loader = asyncio.create_task(finish.wait())

    async def request() -> None:
        """Enter the lease before allowing the generated sequence to start."""
        async with read_permit(semaphore):
            start.set()
            await shield_read(loader)

    waiter = asyncio.create_task(request())
    try:
        await start.wait()
        for action in order:
            match action:
                case "finish" if cancel_loader:
                    loader.cancel()
                case "finish":
                    finish.set()
                case "cancel":
                    waiter.cancel()
                case _:
                    await asyncio.sleep(0)
            if not loader.done() or not waiter.done():
                assert semaphore.locked(), "Hold the permit while work is outstanding."
        await asyncio.gather(waiter, loader, return_exceptions=True)
        # A completed loader can still have its release callback queued.
        await asyncio.sleep(0)
        assert not semaphore.locked(), "Return the permit on final completion."
        async with semaphore:
            assert semaphore.locked(), "Exactly one permit must be available."
    finally:
        waiter.cancel()
        loader.cancel()
        await asyncio.gather(waiter, loader, return_exceptions=True)


@pytest.mark.asyncio
@hypothesis.settings(max_examples=36, deadline=None)
@hypothesis.given(
    st.integers(1, 2**31),
    st.integers(1, 2**31),
    st.lists(
        st.tuples(st.integers(-2, 4), st.integers(-2, 4)), min_size=5, max_size=16
    ),
)
async def test_cache_rejects_either_older_fence(
    first: int, gap: int, writes: list[tuple[int, int]]
) -> None:
    """Each write competes with the last accepted pair, including after rejection."""
    current = first + gap
    attempts = [(first, current + 1), (current + 1, first), (current, current)]
    attempts.extend((current + rev, current + gen) for rev, gen in writes)
    with tempfile.TemporaryDirectory() as directory:
        cache = await _initialized_cache(_journal_url(Path(directory) / "state.db"))
        try:
            accepted = await cache.remember(
                _projection(
                    state="idle", lastEventId=current, _sourceGeneration=current
                )
            )
            assert accepted, "Seed a known revision and generation."
            last_revision = last_generation = current
            for revision, generation in attempts:
                saved = await cache.remember(
                    _projection(
                        state="running",
                        lastEventId=revision,
                        _sourceGeneration=generation,
                    )
                )
                expected = revision >= last_revision and generation >= last_generation
                assert saved is expected, "Both independent fences must hold."
                if expected:
                    last_revision, last_generation = revision, generation
        finally:
            await cache.close()
