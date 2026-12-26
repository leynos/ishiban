"""Exercise journal provenance and source isolation through collector sweeps."""

import asyncio
import typing as typ
from unittest import mock

import pytest
from enrichment_boundary_support import sweep_both
from quiet_poll_support import VirtualTime
from storage_support import observed_session, opened_store
from test_observation_ports import MemorySource
from test_peer_native_status import _publish
from test_session_reads import _remote
from test_source_replay import _snapshot

from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_health import SourceHealth
from ishiban.domain import SessionShowMetadata
from ishiban.enrichment_readers import InjectedReaderPorts, provider_only_readers
from ishiban.lazy_activity import LazyActivity
from ishiban.observation import CataloguePage, DiscoveredSession, SourcePorts
from ishiban.read_pacer import ReadPacer
from ishiban.session_reads import ReadCapabilities
from ishiban.session_show import SessionShowReader
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "expected"), [("peer", "session.enrich"), ("legacy", "lody.enrich")]
)
async def test_enrichment_events_identify_their_owner(
    tmp_path: Path, provider: str, expected: str
) -> None:
    """Both quiet writes carry the source of the candidate they enriched."""
    activity = mock.AsyncMock(return_value=observed_session(state="idle"))
    recency = mock.AsyncMock(return_value=SessionShowMetadata("s1", None, None, None))
    ports = ReadCapabilities(activity=activity, recency=recency)
    options = CollectorOptions(
        github=False, provider_readers={("peer", "remote"): ports}
    )
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        if provider == "peer":
            public = await _remote(store, provider)
            readers = provider_only_readers()
        else:
            await store.ingest(_snapshot(1), generation)
            public = "s1"
            readers = InjectedReaderPorts(activity, recency)
        cursor = await store.current_cursor()
        enricher = Collector.primary(
            store, "selector", options=options
        ).activity_enrichment
        enricher.replace_catalogue([
            DiscoveredSession(id="root"),
            DiscoveredSession(id=public, parent_session_id="root"),
        ])
        await sweep_both(enricher, generation, readers=readers)
        events = await store.events(cursor)
        assert [
            (row["eventType"], row["source"], row["sessionId"]) for row in events
        ] == [
            ("activity.enriched", expected, public),
            ("recency.enriched", expected, public),
        ], "Publish both quiet events under their public identity."


@pytest.mark.asyncio
async def test_peer_catalogue_change_has_one_scoped_event(tmp_path: Path) -> None:
    """A replay of identical metadata cannot advance the durable cursor."""
    async with opened_store(tmp_path) as store:
        public = await _publish(store, [])
        before = await store.current_cursor()
        await _publish(store, ["automation"])
        (changed,) = await store.events(before)
        assert changed["source"] == "session.catalogue", "Identify peer metadata."
        assert changed["eventType"] == "catalogue.changed", "Emit a catalogue update."
        assert changed["sessionId"] == public, "Use the peer's public identity."
        await _publish(store, ["automation"])
        assert await store.events(before) == [changed], "Suppress duplicate events."


def _empty_source_ports() -> SourcePorts:
    """Attach an injected primary that discovers no sessions.

    Returns
    -------
    SourcePorts
        Ports over one empty in-memory catalogue.
    """
    source = MemorySource(CataloguePage(workspace_id="w1", sessions=[]))
    return SourcePorts(source, source.observe)


def _pacer_held_after(polled: asyncio.Event) -> ReadPacer:
    """Run a virtual clock up to the first poll, then hold it.

    Returns
    -------
    ReadPacer
        A pacer that admits no read after ``polled`` is set.
    """
    virtual = VirtualTime()

    async def sleep(delay: float) -> None:
        """Advance virtual time until the poll has happened."""
        if polled.is_set():
            await asyncio.Event().wait()
        await virtual.sleep(delay)

    return ReadPacer(lambda: virtual.now, sleep)


@pytest.mark.asyncio
async def test_provider_only_loop_leaves_legacy_family_unchanged(
    tmp_path: Path,
) -> None:
    """Exercise scheduled reads with a peer and a retained legacy candidate."""
    legacy = mock.AsyncMock(return_value=None)
    polled, completed = asyncio.Event(), asyncio.Event()
    peer = mock.AsyncMock(side_effect=lambda *_: polled.set())
    options = CollectorOptions(
        github=False,
        source_ports=_empty_source_ports(),
        provider_readers={("peer", "remote"): ReadCapabilities(activity=peer)},
        poll_pacer=_pacer_held_after(polled),
    )

    async def pause_after_sweep(_seconds: float) -> None:
        """Hold the loop after one sweep until collector teardown."""
        completed.set()
        await asyncio.Event().wait()

    async with opened_store(tmp_path) as store:
        worker = Collector.primary(store, "selector", options=options)
        worker.generation = await store.begin_generation()
        await store.ingest(_snapshot(1), worker.generation)
        public = await _remote(store, "peer")
        before = await store.snapshot()
        worker.activity_enrichment.replace_catalogue([
            DiscoveredSession(id="root"),
            DiscoveredSession(id="s1", parent_session_id="root"),
            DiscoveredSession(id=public),
        ])
        worker.live_background.note_catalogue({})
        # Keep discovery from replacing retained membership until the sweep ends.
        with (
            mock.patch.object(
                MemorySource, "discover", side_effect=asyncio.Event().wait
            ),
            mock.patch.object(LazyActivity, "read", legacy),
            mock.patch.object(SessionShowReader, "read", legacy),
            mock.patch.object(worker.stale_active, "reconcile_session") as stale,
            mock.patch.object(
                worker.activity_enrichment, "sweep_sleep", pause_after_sweep
            ),
        ):
            tasks = worker._source_tasks(None, SourceHealth())
            try:
                async with asyncio.timeout(5):
                    await completed.wait()
                    await polled.wait()
            finally:
                await cancel_and_reap(tasks)
        assert all(task.cancelled() for task in tasks), "Reap every scheduled task."
        peer.assert_awaited_once_with("s1", mock.ANY)
        legacy.assert_not_awaited()
        stale.assert_not_awaited()
        assert await store.snapshot() == before, (
            "Do not change the journal or projections."
        )
