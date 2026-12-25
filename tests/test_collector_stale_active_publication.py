"""Guard in-flight targeted reads against collector catalogue publication."""

import asyncio
import contextlib
import dataclasses as dc
import logging
import typing as typ
from unittest import mock

import pytest
import storage_support
from stale_active_reader_support import (
    assert_rejected_commit,
    blocking_reader_factory,
    idle_observation,
    idle_row,
    seed_stale_sessions,
    store_evidence,
    stub_reader_factory,
)
from test_stale_active_reconciler import _seed_stale_running_session

from ishiban import collector as observation
from ishiban.background_state import BackgroundTaskLookup
from ishiban.collector_wiring import CollectorOptions
from ishiban.observation import CataloguePage as Catalogue
from ishiban.observation import DiscoveredSession as RawSession
from ishiban.observation import SessionStatus as RawSessionStatus
from ishiban.session_reads import ReadCapabilities
from ishiban.storage.collector_boundary import StorageUnavailableError
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban import domain
    from ishiban.stale_active_read import TargetedReader


def _idle_row(session_id: str) -> RawSession:
    """Build one idle catalogue row selecting a stale active session.

    Returns
    -------
    RawSession
        Catalogue identity reporting an idle status.
    """
    return RawSession(
        id=session_id,
        title="Catalogue title",
        last_message_at=1_796_840_000_000,
        status=RawSessionStatus(type="idle"),
    )


def _catalogue(*session_ids: str) -> Catalogue:
    """Build a successful catalogue carrying the given session rows.

    Returns
    -------
    Catalogue
        Workspace ``w1`` catalogue for the named sessions.
    """
    return Catalogue(
        ok=True,
        workspace_id="w1",
        sessions=[_idle_row(session_id) for session_id in session_ids],
    )


def _collector_for(
    store: storage_support.Store,
    generation: int,
    reader_factory: cabc.Callable[[], TargetedReader],
) -> observation.Collector:
    """Create a collector wired to the blocking targeted reader.

    Returns
    -------
    observation.Collector
        Collector whose stale-active worker uses the injected reader.
    """
    collector = observation.Collector.primary(
        store,
        "leynos",
        options=CollectorOptions(
            github=False,
            stale_active_reader_factory=reader_factory,
            provider_readers={("peer", "remote"): ReadCapabilities()},
        ),
    )
    collector.generation = generation
    collector.stale_active.note_catalogue([idle_row("s1")])
    return collector


@pytest.mark.asyncio
async def test_the_composed_collector_sweeps_again_on_publication(
    tmp_path: pathlib.Path,
) -> None:
    """The collector's own wiring wakes the worker before its interval ends."""
    reads: asyncio.Queue[str] = asyncio.Queue()

    async def record(session_id: str, _revision: int) -> None:
        """Report the read and leave the session stale."""
        await reads.put(session_id)

    async with storage_support.opened_store(tmp_path) as store:
        generation = await seed_stale_sessions(store, ["s1"])
        collector = _collector_for(store, generation, stub_reader_factory(record))
        worker = asyncio.create_task(
            collector.stale_active.run_forever(lambda: generation)
        )
        try:
            async with asyncio.timeout(5):
                assert await reads.get() == "s1", "Sweep the first catalogue."
                collector.stale_active.note_catalogue([idle_row("s1")])
                assert await reads.get() == "s1", "Sweep the new catalogue."
        finally:
            await cancel_and_reap((worker,))


@contextlib.asynccontextmanager
async def _held_in_flight_sweep(
    store: storage_support.Store,
    generation: int,
    caplog: pytest.LogCaptureFixture,
) -> cabc.AsyncIterator[tuple[observation.Collector, asyncio.Event, asyncio.Task[int]]]:
    """Start a collector sweep and hold it at its targeted read.

    Yields
    ------
    tuple[Collector, Event, Task[int]]
        Collector, release signal for its read, and the running sweep task.
    """
    read_started = asyncio.Event()
    release_read = asyncio.Event()
    collector = _collector_for(
        store,
        generation,
        blocking_reader_factory(read_started, release_read),
    )
    with caplog.at_level(logging.INFO, logger="ishiban.stale_active_reconciler"):
        sweep = asyncio.create_task(collector.stale_active.reconcile_once(generation))
        try:
            await asyncio.wait_for(read_started.wait(), 2)
            yield collector, release_read, sweep
        finally:
            release_read.set()
            await cancel_and_reap((sweep,))


async def _assert_first_row_persisted(
    store: storage_support.Store, session_id: str
) -> None:
    """Assert the first catalogue row committed before the second failed."""
    snapshot = storage_support.as_snapshot(await store.snapshot())
    rows = [row for row in snapshot["sessions"] if row["sessionId"] == session_id]
    assert len(rows) == 1, "The first catalogue row must belong to one session."
    assert rows[0]["title"] == "Catalogue title", (
        "The first catalogue write must persist before the second fails."
    )
    events = storage_support.as_events(await store.events(after=0))
    assert any(
        event["source"] == "lody.catalogue"
        and event["projection"].get("sessionId") == session_id
        and event["projection"].get("title") == "Catalogue title"
        for event in events
    ), "The first catalogue write must journal its change before the second fails."


async def _assert_rejected_in_flight_read(
    store: storage_support.Store,
    release_read: asyncio.Event,
    sweep: asyncio.Task[int],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Release a held read and assert the sweep rejects without writing."""
    published = await store_evidence(store)
    release_read.set()
    try:
        result = await asyncio.wait_for(sweep, 2)
    finally:
        await cancel_and_reap((sweep,))
    assert result == 0, "A catalogue change must refuse the in-flight commit."
    await assert_rejected_commit(store, published, caplog)


@pytest.mark.asyncio
@pytest.mark.parametrize("complete", [True, False])
async def test_successful_publication_refuses_an_in_flight_targeted_read(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, *, complete: bool
) -> None:
    """A successful catalogue publish advances the revision past an active read."""
    async with storage_support.opened_store(tmp_path) as store:
        generation, _watermark = await _seed_stale_running_session(store)
        async with _held_in_flight_sweep(store, generation, caplog) as (
            collector,
            release_read,
            sweep,
        ):
            row = dc.replace(_idle_row("s1"), status=RawSessionStatus(type="running"))
            await collector.reconcile(
                Catalogue(workspace_id="w1", sessions=[row], complete=complete)
            )
            assert collector.live_background.catalogue_revision == 1, (
                "Native decisions must be fenced on partial changes too."
            )
            await _assert_rejected_in_flight_read(store, release_read, sweep, caplog)
    assert collector.stale_active.catalogue_revision == 2, (
        "A successful publication records one new catalogue revision."
    )


@pytest.mark.asyncio
async def test_partial_publication_failure_refuses_an_in_flight_targeted_read(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A failure after one committed row invalidates an in-flight read."""
    async with storage_support.opened_store(tmp_path) as store:
        generation, _watermark = await _seed_stale_running_session(store)
        original_catalogue = store.catalogue
        writes = 0

        async def fail_second_write(
            entry: domain.CatalogueEntry, write_generation: int
        ) -> int | None:
            """Commit only the first catalogue row, then deny the second.

            Returns
            -------
            int or None
                The first row's write result, before the second call fails.

            Raises
            ------
            StorageUnavailableError
                On the second row write, after the first row has committed.
            """
            nonlocal writes
            writes += 1
            if writes == 2:
                raise StorageUnavailableError
            return await original_catalogue(entry, write_generation)

        async with _held_in_flight_sweep(store, generation, caplog) as (
            collector,
            release_read,
            sweep,
        ):
            with (
                mock.patch.object(
                    store,
                    "catalogue",
                    new=mock.AsyncMock(side_effect=fail_second_write),
                ),
                pytest.raises(StorageUnavailableError),
            ):
                await collector.reconcile(_catalogue("s1", "s2"))
            assert writes == 2, (
                "The first row commits before the second row write fails."
            )
            await _assert_first_row_persisted(store, "s1")
            await _assert_rejected_in_flight_read(store, release_read, sweep, caplog)
    assert writes == 2, "Only the first of two catalogue rows was attempted."


@pytest.mark.asyncio
async def test_rediscovery_supersedes_a_targeted_read(tmp_path: pathlib.Path) -> None:
    """A metadata return after removal requires a new read and cache key."""
    async with storage_support.opened_store(tmp_path) as store:
        generation, watermark = await _seed_stale_running_session(store)
        revisions: list[int] = []

        async def observe(_session_id: str, revision: int) -> domain.ObservedSession:
            """Replay observer events while the first stale-active read waits.

            Returns
            -------
            ObservedSession
                The same idle result before and after rediscovery.
            """
            revisions.append(revision)
            if len(revisions) == 1:
                metadata = storage_support.observed_session(
                    source="metadata", state="unknown"
                )
                events = (
                    storage_support.EventOptions(event_type="session.removed"),
                    storage_support.EventOptions(
                        event_type="snapshot", session=metadata
                    ),
                )
                for sequence, event in enumerate(events, 2):
                    options = dc.replace(event, stream_id="stream-gen2")
                    await store.ingest(
                        storage_support.envelope(sequence, options=options), generation
                    )
            return idle_observation()

        worker = _collector_for(store, generation, stub_reader_factory(observe))
        sweep = worker.stale_active.reconcile_once
        assert await sweep(generation) == 0, "Reject the pre-removal result."
        current = await store.session_projection("s1")
        assert current, "The session returned before the reader completed."
        assert current["lastActivityEventId"] == watermark, (
            "A metadata return preserves the public execution watermark."
        )
        assert await sweep(generation) == 1, "Accept a new targeted observation."
        assert revisions[1] > revisions[0], "Discard the pre-removal cache key."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operation", "complete"),
    [
        ("sweep_entries", True),
        ("catalogue_facts", True),
        ("catalogue_facts", False),
        ("catalogue", True),
    ],
)
async def test_refresh_failure_fences_both_in_flight_reads(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    operation: str,
    *,
    complete: bool,
) -> None:
    """A failed refresh fences both readers and discards proposed membership."""
    async with storage_support.opened_store(tmp_path) as store:
        generation, _ = await _seed_stale_running_session(store)
        async with _held_in_flight_sweep(store, generation, caplog) as (
            collector,
            release_read,
            sweep,
        ):
            native = collector.live_background
            row = _idle_row("s1")
            native.note_catalogue([row], {"s1": collector._resolved_entry(row, None)})
            before = await store_evidence(store)

            async def refresh_during_probe(
                _workspace: str, _session_id: str, _executable: str
            ) -> bool:
                """Fail the refresh after both readers have captured their revisions.

                Returns
                -------
                bool
                    A positive native decision based on the old catalogue.
                """
                lookup = BackgroundTaskLookup(
                    schedule_available=True, schedule_sessions=frozenset({"s1"})
                )
                with (
                    mock.patch.object(
                        type(store.registry) if operation == "sweep_entries" else store,
                        operation,
                        side_effect=StorageUnavailableError,
                    ) as failed,
                    pytest.raises(StorageUnavailableError),
                ):
                    await collector.reconcile(
                        dc.replace(_catalogue("s1", "s2"), complete=complete),
                        background_tasks=lookup,
                    )
                failed.assert_awaited_once()
                return True

            persist = mock.AsyncMock(return_value=True)
            probe = mock.AsyncMock(side_effect=refresh_during_probe)
            with mock.patch.object(native, "clock_ms", return_value=1_796_840_000_000):
                changed = await native.sweep_once(persist, read_status=probe)
            probe.assert_awaited_once()
            release_read.set()
            repaired = await asyncio.wait_for(sweep, 2)
            assert (changed, repaired) == (0, 0), "Reject both obsolete decisions."
            persist.assert_not_awaited()
            await assert_rejected_commit(store, before, caplog)
            assert not collector.background_tasks.schedule_sessions, (
                "A failed refresh must discard its proposed schedule."
            )
