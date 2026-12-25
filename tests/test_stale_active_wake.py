"""Check that a new catalogue wakes reconciliation and fences the old one.

The signal and scheduler tests cover pacing on its own. The reconciler tests use
the production pause, which every other ``run_forever`` test replaces, and change
the catalogue at each point of a sweep.
"""

import asyncio
import contextlib
import logging
import typing as typ
from unittest import mock

import pytest
import storage_support
from stale_active_reader_support import (
    idle_observation,
    idle_row,
    seed_stale_sessions,
    stub_reader_factory,
    sweep_summaries,
)

from ishiban.stale_active_reconciler import (
    STALE_ACTIVE_CONCURRENCY,
    StaleActiveOptions,
    StaleActiveReconciler,
)
from ishiban.stale_active_scheduler import (
    STALE_ACTIVE_SWEEP_INTERVAL_SECONDS,
    CatalogueSignal,
    StaleActiveScheduler,
)
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.domain import ObservedSession
    from ishiban.storage.enrichment_writer import WatermarkObservation

_SESSIONS = [f"s-{index}" for index in range(6)]
_CHANGES: dict[str, cabc.Callable[[StaleActiveReconciler], None]] = {
    "published": lambda active: active.note_catalogue(list(map(idle_row, _SESSIONS))),
    "invalidated": lambda active: active.invalidate_catalogue(),
    "touched": lambda active: active.invalidate_sessions(frozenset({_SESSIONS[-1]})),
}


@pytest.mark.asyncio
async def test_a_published_catalogue_ends_the_pause() -> None:
    """Return early for a catalogue published before or during the pause."""
    signal = CatalogueSignal()
    async with asyncio.timeout(5):
        signal.set()
        await signal.pause(STALE_ACTIVE_SWEEP_INTERVAL_SECONDS)
        signal.clear()
        pausing = asyncio.create_task(signal.pause(STALE_ACTIVE_SWEEP_INTERVAL_SECONDS))
        await asyncio.sleep(0)
        assert not pausing.done(), "An earlier catalogue must not end this pause."
        signal.set()
        await pausing


@pytest.mark.asyncio
async def test_a_quiet_pause_ends_after_its_delay() -> None:
    """Without a catalogue, the pause runs its full delay and does not raise."""
    loop = asyncio.get_running_loop()
    started = loop.time()
    async with asyncio.timeout(5):
        await CatalogueSignal().pause(0.05)
    assert loop.time() - started >= 0.04, "Wait for the delay."


@pytest.mark.asyncio
async def test_the_scheduler_owns_every_wait_between_sweeps() -> None:
    """Wait for a catalogue, keep one from mid-sweep, and forget on request."""
    scheduler = StaleActiveScheduler()
    sweeps: asyncio.Queue[int] = asyncio.Queue()
    republish = iter([scheduler.published.set])

    async def sweep() -> int:
        """Publish once more inside the first sweep only.

        Returns
        -------
        int
            No committed observations.
        """
        for publish in republish:
            publish()
        await sweeps.put(1)
        return 0

    async with asyncio.timeout(5):
        scheduler.published.set()
        scheduler.published.clear()
        worker = asyncio.create_task(scheduler.run(sweep))
        try:
            await _stays_empty(sweeps, "A forgotten catalogue starts no sweep.")
            scheduler.published.set()
            await sweeps.get()
            await sweeps.get()
            await _stays_empty(sweeps, "One publication ends one pause.")
        finally:
            await cancel_and_reap((worker,))


async def _stays_empty(sweeps: asyncio.Queue[int], reason: str) -> None:
    """Fail when another sweep starts within a fraction of the interval.

    Raises
    ------
    AssertionError
        If a sweep starts.
    """
    await asyncio.sleep(0.1)
    if not sweeps.empty():
        raise AssertionError(reason)


@contextlib.asynccontextmanager
async def _worker(
    tmp_path: pathlib.Path,
    read: cabc.Callable[[StaleActiveReconciler, str], cabc.Awaitable[None]],
) -> cabc.AsyncIterator[StaleActiveReconciler]:
    """Run the worker over one stale session, with its first catalogue published.

    Yields
    ------
    StaleActiveReconciler
        The running reconciler, which keeps its production pause.
    """

    async def observe(session_id: str, _revision: int) -> None:
        """Pass on the read and leave the session stale for the next sweep."""
        await read(reconciler, session_id)

    async with storage_support.opened_store(tmp_path) as store:
        generation = await seed_stale_sessions(store, _SESSIONS[:1])
        reconciler = StaleActiveReconciler(
            store,
            "leynos",
            StaleActiveOptions(reader_factory=stub_reader_factory(observe)),
        )
        reconciler.note_catalogue([idle_row(_SESSIONS[0])])
        worker = asyncio.create_task(reconciler.run_forever(lambda: generation))
        try:
            async with asyncio.timeout(5):
                yield reconciler
        finally:
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker


@pytest.mark.asyncio
async def test_a_new_catalogue_starts_the_next_sweep_early(
    tmp_path: pathlib.Path,
) -> None:
    """The worker sweeps on publication, well before its 60-second interval."""
    reads: asyncio.Queue[str] = asyncio.Queue()

    async def record(_active: StaleActiveReconciler, session_id: str) -> None:
        """Report each read."""
        await reads.put(session_id)

    async with _worker(tmp_path, record) as reconciler:
        assert await reads.get() == _SESSIONS[0], "Sweep the first catalogue."
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(reads.get(), 0.2)
        reconciler.note_catalogue([idle_row(_SESSIONS[0])])
        assert await reads.get() == _SESSIONS[0], "Sweep the new catalogue."


@pytest.mark.asyncio
async def test_a_catalogue_published_during_a_sweep_ends_the_next_pause(
    tmp_path: pathlib.Path,
) -> None:
    """Keep a signal that arrives mid-sweep, so the new catalogue is not lost."""
    reads: asyncio.Queue[str] = asyncio.Queue()
    is_published = False

    async def publish_once(active: StaleActiveReconciler, session_id: str) -> None:
        """Publish a new catalogue inside the first read only."""
        nonlocal is_published
        if not is_published:
            is_published = True
            active.note_catalogue([idle_row(session_id)])
        await reads.put(session_id)

    async with _worker(tmp_path, publish_once):
        assert await reads.get() == _SESSIONS[0], "Sweep the first catalogue."
        assert await reads.get() == _SESSIONS[0], "Sweep the one that followed."


@pytest.mark.parametrize("change", _CHANGES.values(), ids=_CHANGES)
@pytest.mark.parametrize("change_at", range(len(_SESSIONS)))
@pytest.mark.asyncio
async def test_a_superseded_sweep_stops_reading_and_never_commits(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    change: cabc.Callable[[StaleActiveReconciler], None],
    change_at: int,
) -> None:
    """Change the catalogue during each read of a sweep in turn.

    One read per other worker can already be past the first check. Every later
    candidate must be skipped, and no result may reach the store. The summary
    must count every candidate that the sweep did not commit.
    """
    reads: list[str] = []
    late_reads: list[str] = []
    late_commits: list[object] = []
    is_changed = False

    async def observe(session_id: str, _revision: int) -> ObservedSession:
        """Change the catalogue during the chosen read, then report it idle.

        Returns
        -------
        ObservedSession
            A result that only the original catalogue may publish.
        """
        nonlocal is_changed
        (late_reads if is_changed else reads).append(session_id)
        is_chosen = not is_changed and len(reads) == change_at + 1
        await asyncio.sleep(0)
        if is_chosen:
            change(reconciler)
            is_changed = True
        return idle_observation(session_id)

    async with storage_support.opened_store(tmp_path) as store:
        generation = await seed_stale_sessions(store, _SESSIONS)
        reconciler = StaleActiveReconciler(
            store,
            "leynos",
            StaleActiveOptions(reader_factory=stub_reader_factory(observe)),
        )
        reconciler.note_catalogue([idle_row(name) for name in _SESSIONS])
        commit = store.reconcile_stale_observation

        async def guarded(observation: WatermarkObservation) -> object:
            """Record a commit that starts after the change.

            Returns
            -------
            object
                The store's own result.
            """
            if is_changed:
                late_commits.append(observation)
            return await commit(observation)

        with (
            mock.patch.object(store, "reconcile_stale_observation", new=guarded),
            caplog.at_level(logging.INFO, logger="ishiban.stale_active_reconciler"),
        ):
            committed = await reconciler.reconcile_once(generation)
    assert is_changed, "The chosen read must happen."
    assert len(late_reads) < STALE_ACTIVE_CONCURRENCY, "Skip the later candidates."
    assert not late_commits, "Commit nothing from the superseded catalogue."
    (summary,) = sweep_summaries(caplog)
    superseded = len(_SESSIONS) - committed
    assert f"catalogue_changed={superseded} " in summary, "Count each refusal."
