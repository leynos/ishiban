"""Prevent old catalogue readiness from crossing a generation restart."""

import asyncio
import typing as typ
from unittest import mock

import pytest
import test_stale_active_reconciler_reconnect as reconnect_support
from quiet_poll_support import VirtualTime, reconcile_all
from storage_support import as_snapshot, opened_store

from ishiban import collector as observation
from ishiban.collector_polls import PollGeneration
from ishiban.collector_wiring import CollectorOptions
from ishiban.enrichment_readers import provider_only_readers
from ishiban.stale_active_read import UnavailableRead
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import pathlib

    from ishiban.storage import Store

# Well past the 60 seconds after which a contradicted session is read.
_POLLING_SECONDS = 200.0


def _reader_spy() -> mock.Mock:
    """Build an observable generation-owned reader.

    Returns
    -------
    unittest.mock.Mock
        A reader whose every read is unavailable.
    """
    return mock.Mock(
        read_outcome=mock.AsyncMock(return_value=UnavailableRead()),
        close=mock.AsyncMock(),
    )


async def _seed_reconnect(store: Store) -> tuple[int, int]:
    """Leave a gen-1 running session behind a gen-2 metadata snapshot.

    Returns
    -------
    tuple[int, int]
        The old and the new generation.
    """
    gen1 = await store.begin_generation()
    await reconnect_support._ingest_state(
        store,
        gen1,
        reconnect_support._ObservationSpec(
            stream_id="stream-gen1",
            state="running",
            source="persisted",
            turn_id=reconnect_support.TURN_ID,
        ),
    )
    gen2 = await store.begin_generation()
    await reconnect_support._ingest_state(
        store,
        gen2,
        reconnect_support._ObservationSpec(
            stream_id="stream-gen2", state="unknown", source="metadata"
        ),
    )
    return gen1, gen2


async def _poll_generation(
    collector: observation.Collector, generation: int, time: VirtualTime
) -> None:
    """Run one generation's polls for a while, then cancel like a reconnect."""
    polls = PollGeneration(
        number=generation,
        persist_native=mock.AsyncMock(),
        readers=provider_only_readers(),
    )
    ends_at = time.now + _POLLING_SECONDS
    task = asyncio.create_task(collector.polls.run(polls))
    try:
        async with asyncio.timeout(5):
            while time.now < ends_at:
                assert not task.done(), "The polls must run until cancelled."
                await asyncio.sleep(0.001)
    finally:
        await cancel_and_reap((task,))


@pytest.mark.asyncio
async def test_restarted_worker_waits_for_current_catalogue_before_stale_reads(
    tmp_path: pathlib.Path,
) -> None:
    """A delayed non-idle refresh revokes the previous generation's idle row."""
    reader = _reader_spy()
    time = VirtualTime()
    async with opened_store(tmp_path) as store:
        gen1, gen2 = await _seed_reconnect(store)
        collector = observation.Collector.primary(
            store,
            "leynos",
            options=CollectorOptions(
                github=False,
                stale_active_reader_factory=lambda: reader,
                poll_pacer=time.pacer(),
            ),
        )
        collector.live_background.note_catalogue({})
        collector.stale_active.note_catalogue(frozenset({reconnect_support.SESSION_ID}))
        await _poll_generation(collector, gen1, time)
        await _poll_generation(collector, gen2, time)
        assert reader.read_outcome.await_count == 0, (
            "A new worker must not use the old idle catalogue while refresh waits."
        )
        collector.stale_active.note_catalogue(frozenset())
        await _poll_generation(collector, gen2, time)
        assert reader.read_outcome.await_count == 0, (
            "Current running status must suppress the stale-active read."
        )
        current = as_snapshot(await store.snapshot())["sessions"][0]
        assert current["lastEvidenceGeneration"] == gen1, (
            "No old idle row may advance evidence to the new generation."
        )


@pytest.mark.asyncio
async def test_worker_read_uses_catalogue_revision_that_guarded_selection(
    tmp_path: pathlib.Path,
) -> None:
    """A read uses the revision that guarded its candidate selection."""
    reader = _reader_spy()
    async with reconnect_support._reconnected_reconciler(
        tmp_path, reader_factory=lambda: reader
    ) as (_store, reconciler, _gen1, gen2):
        reconnect_support._note_idle_catalogue(reconciler)
        reconnect_support._note_idle_catalogue(reconciler)
        expected_revision = reconciler.catalogue_revision
        await reconcile_all(reconciler, gen2)

    assert reader.read_outcome.await_count == 1, (
        "The worker must attempt one targeted read for the eligible stale row."
    )
    assert reader.read_outcome.await_args.kwargs == {
        "catalogue_revision": expected_revision
    }, "The worker cache key must use the revision that guarded selection."
