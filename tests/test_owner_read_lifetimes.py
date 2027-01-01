"""Exercise owner reads through cached tasks and journal-backed sweep membership."""

import asyncio
import typing as typ
from unittest import mock

import msgspec
import pytest
from quiet_poll_support import VirtualTime, enrich_unknown, probe_all
from storage_support import EventOptions, envelope, observed_session, opened_store
from test_collector_enrichment import _catalogue_entry
from test_observation_ports import MemorySource
from test_session_reads import _remote

from ishiban.cached_lody_reads import CachedLodyReads, CachedReadPolicy
from ishiban.collector import Collector, CollectorOptions
from ishiban.domain import SessionShowMetadata
from ishiban.enrichment_readers import InjectedReaderPorts
from ishiban.observation import CataloguePage, DiscoveredSession, SourcePorts
from ishiban.session_reads import ReadCapabilities, SessionReads
from ishiban.session_registry import ExternalSessionRef
from ishiban.storage.session_queries import session_queries
from ishiban.task_ownership import run_bounded_workers

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ishiban.storage import Store


@pytest.mark.asyncio
async def test_cancelled_waiter_does_not_release_loader_budget(tmp_path: Path) -> None:
    """A shielded cached read occupies its slot until its loader finishes."""
    started = asyncio.Event()
    finish = asyncio.Event()

    async def load(_key: str) -> bool:
        """Hold the sole shared permit.

        Returns
        -------
        bool
            A successful status after teardown is permitted.
        """
        started.set()
        await finish.wait()
        return True

    cached = CachedLodyReads(
        CachedReadPolicy(4, 4, 10, 1), asyncio.get_running_loop().time, load
    )
    second = mock.AsyncMock(return_value=True)
    providers = {
        ("first", "remote"): ReadCapabilities(
            background=lambda key, _rev: cached.read(key)
        ),
        ("second", "remote"): ReadCapabilities(background=second),
    }
    async with opened_store(tmp_path) as store:
        reads = SessionReads(session_queries(store), providers, asyncio.Semaphore(1))
        first = await _remote(store, "first")
        peer = await _remote(store, "second")
        waiter = asyncio.create_task(_background(reads, first))
        await asyncio.wait_for(started.wait(), timeout=2)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        try:
            assert reads.semaphore.locked(), "The loader is still running."
            next_read = asyncio.create_task(_background(reads, peer))
            await asyncio.sleep(0)
            second.assert_not_awaited()
            finish.set()
            assert await asyncio.wait_for(next_read, timeout=2), (
                "Hand the permit to the other source."
            )
        finally:
            finish.set()
            await cached.close()


async def _background(reads: SessionReads, public: str) -> bool | None:
    """Query a published session using the shared reader pool.

    Returns
    -------
    bool or None
        The verified background status.
    """
    row = await reads.queries.projection(public)
    assert row, "The session must be projected."
    return (await reads.lookup(public, row, lambda p: p.background, show=False)).value


async def _publish_family(store: Store) -> str:
    """Publish peer catalogue entries with their durable bindings.

    Returns
    -------
    str
        The assigned public child ID.
    """
    journal = store.journal("local", upstream_workspace="remote")
    generation = await journal.begin_generation()
    ids = await store.registry.bind(
        ExternalSessionRef("local", "remote", "child"), parent_external_id="parent"
    )
    assert ids.parent_session_id, "Reserve the late parent."
    for entry in (
        _catalogue_entry(ids.session_id, parent_session_id=ids.parent_session_id),
        _catalogue_entry(ids.parent_session_id),
    ):
        await journal.catalogue(
            msgspec.structs.replace(entry, last_message_at=2_000_000_000_000),
            generation,
        )
    return ids.session_id


async def _observe_idle_child(store: Store) -> None:
    """Record idle execution, without which a background answer shows nothing."""
    journal = store.journal("local", upstream_workspace="remote")
    generation = await journal.current_generation()
    assert generation is not None, "Publish the family first."
    session = msgspec.structs.replace(
        observed_session(state="idle"), session_id="child"
    )
    event = envelope(1, options=EventOptions(session=session))
    await journal.ingest(
        msgspec.structs.replace(event, workspace_id="remote", session_id="child"),
        generation,
    )


@pytest.mark.asyncio
async def test_scheduled_peer_catalogue_reaches_both_sweeps(tmp_path: Path) -> None:
    """A complete primary page admits a published peer family to both schedules."""
    async with opened_store(tmp_path) as store:
        public = await _publish_family(store)
        background = mock.AsyncMock(return_value=True)
        show = mock.AsyncMock(
            side_effect=lambda key, _rev: SessionShowMetadata(key, None, None, None)
        )
        ports = ReadCapabilities(recency=show, background=background)
        options = CollectorOptions(
            github=False, provider_readers={("local", "remote"): ports}
        )
        worker = Collector.primary(store, "workspace", options=options)
        worker.generation = await store.begin_generation()
        await worker.reconcile(CataloguePage(workspace_id="w1", sessions=[]))
        legacy = mock.AsyncMock()
        readers = InjectedReaderPorts(legacy, legacy)
        await enrich_unknown(
            worker.activity_enrichment, worker.generation, readers=readers
        )
        await worker.activity_enrichment.enrich_once(worker.generation, readers=readers)
        await probe_all(worker.live_background, mock.AsyncMock(), read_status=legacy)
        row = await store.session_projection(public)
        assert row, "Retain the child."
        assert row["recencyChecked"], "Record recency."
        assert row["hasBackgroundTask"], "Record native background status."
        legacy.assert_not_awaited()
        show.assert_any_await("child", mock.ANY)
        background.assert_any_await("child", mock.ANY)
        await _refresh_active_peer(store, worker, public, background)


async def _refresh_active_peer(
    store: Store, worker: Collector, public: str, background: mock.AsyncMock
) -> None:
    """Only an explicit negative native read may clear the retained badge."""
    journal = store.journal("local", upstream_workspace="remote")
    generation = await journal.current_generation()
    assert generation is not None, "The peer has an active generation."
    entry = msgspec.structs.replace(
        _catalogue_entry(public), title="Updated", last_message_at=2_000_000_000_000
    )
    await journal.catalogue(entry, generation)
    refreshed = await store.session_projection(public)
    assert refreshed, "Retain the refreshed peer."
    assert refreshed["title"] == "Updated", "Accept fresh metadata."
    assert refreshed["backgroundTaskSources"] == ["native_background"], (
        "A metadata refresh must preserve the native source."
    )
    for active in (True, False):
        background.reset_mock()
        background.configure_mock(return_value=active)
        await worker.reconcile(CataloguePage(workspace_id="w1", sessions=[]))
        await probe_all(
            worker.live_background, mock.AsyncMock(), read_status=mock.AsyncMock()
        )
        background.assert_any_await("child", mock.ANY)
        row = await store.session_projection(public)
        assert row, "Retain the peer after the probe."
        assert row["hasBackgroundTask"] is active, "Respect native status."


@pytest.mark.asyncio
async def test_injected_collector_schedules_only_configured_reads(
    tmp_path: Path,
) -> None:
    """Exercise both real loops after readiness, without starting CLI readers."""
    status = asyncio.Event()
    recency = asyncio.Event()

    async def background(key: str, _revision: int) -> bool:
        """Signal a peer status query.

        Returns
        -------
        bool
            Explicit membership of the child.
        """
        if key == "child":
            status.set()
            await recency.wait()
        return True

    async def show(key: str, _revision: int) -> SessionShowMetadata:
        """Signal a family recency query.

        Returns
        -------
        SessionShowMetadata
            An empty transcript for the queried member.
        """
        if key == "child":
            recency.set()
            await status.wait()
        return SessionShowMetadata(key, None, None, None)

    source = MemorySource(
        CataloguePage(workspace_id="w1", sessions=[DiscoveredSession(id="legacy")])
    )
    ports = ReadCapabilities(recency=show, background=background)
    options = CollectorOptions(
        source_ports=SourcePorts(source, source.observe),
        github=False,
        provider_readers={("local", "remote"): ports},
        poll_pacer=VirtualTime().pacer(),
    )
    async with opened_store(tmp_path) as store:
        await _publish_family(store)
        await _observe_idle_child(store)
        worker = Collector.primary(store, "workspace", options=options)
        worker.generation = await store.begin_generation()
        with mock.patch("ishiban.activity_enrichment.create_owned_readers") as legacy:
            async with asyncio.TaskGroup() as tasks:
                follow = tasks.create_task(worker._follow())
                async with asyncio.timeout(3):
                    await status.wait()
                    await recency.wait()
                follow.cancel()
            legacy.assert_not_called()


@pytest.mark.asyncio
async def test_cancelled_sweep_drains_inflight_reader_cleanup() -> None:
    """A fast sibling must not cause a second cancellation during reader close."""
    ready = asyncio.Event()
    closing = asyncio.Event()
    release = asyncio.Event()
    closed = asyncio.Event()

    async def read(child: str) -> None:
        """Keep one teardown pending after the first reader exits."""
        if child == "fast":
            await asyncio.Event().wait()
        ready.set()
        try:
            await asyncio.Event().wait()
        finally:
            closing.set()
            await release.wait()
            closed.set()

    sweep = asyncio.create_task(
        run_bounded_workers(["fast", "slow"], read, concurrency=2)
    )
    async with asyncio.timeout(2):
        await ready.wait()
        sweep.cancel()
        await closing.wait()
        # Let gather propagate the fast reader's cancellation to the owner.
        asyncio.get_running_loop().call_soon(release.set)
        with pytest.raises(asyncio.CancelledError):
            await sweep
    assert closed.is_set(), "Wait for the slower reader's cleanup to finish."
