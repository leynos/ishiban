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
    idle_row,
    store_evidence,
)
from test_stale_active_reconciler import _seed_stale_running_session

from ishiban import collector as observation
from ishiban.collector_wiring import CollectorOptions
from ishiban.observation import CataloguePage as Catalogue
from ishiban.observation import DiscoveredSession as RawSession
from ishiban.observation import SessionStatus as RawSessionStatus
from ishiban.storage.collector_boundary import StorageUnavailableError
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.domain import CatalogueEntry
    from ishiban.stale_active_reconciler import TargetedReader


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
    collector = observation.Collector(
        store,
        "leynos",
        options=CollectorOptions(
            github=False, stale_active_reader_factory=reader_factory
        ),
    )
    collector.generation = generation
    collector.stale_active.note_catalogue([idle_row("s1")])
    return collector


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
            entry: CatalogueEntry, write_generation: int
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
