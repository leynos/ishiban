"""Prove native polling task ownership and probe routing by session owner."""

import asyncio
import dataclasses as dc
import typing as typ
from unittest import mock

import msgspec
import pytest
import storage_support
from quiet_poll_support import VirtualTime, probe_all
from sqlalchemy.exc import OperationalError
from test_collector_enrichment import _catalogue_entry
from test_collector_startup import _ready_observer_stream

from ishiban import collector as observation
from ishiban.background_state import BackgroundTaskTracker
from ishiban.domain import Envelope, ObservedSession
from ishiban.live_background_probe import (
    LiveBackgroundSweeper,
    SweepRouting,
    epoch_ms,
)
from ishiban.quiet_queue import PollOutcome
from ishiban.read_pacer import ReadPacer
from ishiban.storage.collector_boundary import StorageUnavailableError

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ishiban.storage import Store


async def _seed_quiet_session(store: Store) -> None:
    """Store an idle session that has been quiet long enough to be due."""
    generation = await store.begin_generation()
    entry = msgspec.structs.replace(
        _catalogue_entry("s1"), last_message_at=epoch_ms() - 3_600_000
    )
    await store.catalogue(entry, generation)
    session = ObservedSession(
        session_id="s1",
        machine_id=entry.machine_id,
        title=entry.title,
        state="idle",
        source="persisted",
        freshness="synced",
    )
    await store.ingest(
        Envelope(1, "stream-1", 1, epoch_ms(), "w1", "session.changed", "s1", session),
        generation,
    )


def _pacer_blocking_after(
    polled: asyncio.Event, started: asyncio.Event, cancelled: asyncio.Event
) -> ReadPacer:
    """Run virtual time until the first poll, then hold the pacer's next wait.

    Returns
    -------
    ReadPacer
        Its blocked wait ends only when the owning collector cancels it.
    """
    time = VirtualTime()

    async def sleep(delay: float) -> None:
        """Advance until a poll happens, then block."""
        if not polled.is_set():
            await time.sleep(delay)
            return
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    return ReadPacer(lambda: time.now, sleep)


def _assert_owner_routing(factory: mock.Mock, collector: observation.Collector) -> None:
    """Require the injected factory to receive the collector's own readers."""
    sweeper = collector.live_background
    factory.assert_called_once_with(
        workspace="leynos",
        executable="lody",
        tracker=collector.background_tasks,
        routing=sweeper.routing,
    )
    assert sweeper.owner_reads is not None, "Bind owner reads at construction."
    assert sweeper.routing is not None, "Bind the ownership policy."
    assert sweeper.routing.owner_reads is sweeper.owner_reads, "Share the reader."


@pytest.mark.asyncio
async def test_ready_collector_owns_and_reaps_native_poll_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ready observer starts native polling and cancellation reaps it."""
    _ready_observer_stream(monkeypatch)
    polled = asyncio.Event()
    sleep_started = asyncio.Event()
    poll_cancelled = asyncio.Event()
    refresh_cancelled = asyncio.Event()
    async with storage_support.opened_store(tmp_path) as store:
        factory = mock.Mock(wraps=LiveBackgroundSweeper)
        await _seed_quiet_session(store)

        collector = observation.Collector.primary(
            store,
            "leynos",
            options=observation.CollectorOptions(
                github=False,
                live_sweeper_factory=factory,
                poll_pacer=_pacer_blocking_after(polled, sleep_started, poll_cancelled),
            ),
        )
        sweeper = collector.live_background
        _assert_owner_routing(factory, collector)
        collector.generation = await store.begin_generation()

        async def refresh(
            _initial: object, *, start_immediately: bool, health: object = None
        ) -> None:
            """Publish a catalogue and hold the companion refresh task."""
            _ = health
            assert start_immediately, "The ready observer must start refresh now."
            sweeper.note_catalogue({"s1": _catalogue_entry("s1")})
            try:
                await asyncio.Event().wait()
            finally:
                refresh_cancelled.set()

        async def probe(
            session_id: str, _persist: object, *, owner_reads: object
        ) -> bool:
            """Complete one probe so the pacer's next wait can be observed.

            Returns
            -------
            bool
                No changed membership.
            """
            assert session_id == "s1", "Poll the quiet session."
            assert owner_reads is not None, "The generation must supply its readers."
            assert owner_reads is not sweeper.owner_reads, (
                "Give the native probe this generation's private binding."
            )
            polled.set()
            await asyncio.sleep(0)
            return False

        monkeypatch.setattr(collector, "_refresh", refresh)
        monkeypatch.setattr(sweeper, "probe", probe)
        # The observer fixture's unknown session is polled first; keep it offline.
        monkeypatch.setattr(
            collector.activity_enrichment,
            "enrich_session",
            mock.AsyncMock(return_value=PollOutcome.UNCHANGED),
        )
        following = asyncio.create_task(collector._follow())
        try:
            await asyncio.wait_for(sleep_started.wait(), timeout=2)
        finally:
            following.cancel()
            await asyncio.gather(following, return_exceptions=True)
        assert polled.is_set(), "The native probe must run before pacing."
        assert poll_cancelled.is_set(), "Following teardown must reap poll pacing."
        assert refresh_cancelled.is_set(), "Following teardown must reap refresh."


@pytest.mark.asyncio
async def test_sweeper_without_owner_reads_skips_peer_status() -> None:
    """A missing peer reader never redirects a secondary probe to the primary."""
    owns = mock.AsyncMock(return_value=False)
    publish = mock.AsyncMock()
    sweeper = LiveBackgroundSweeper(
        "selector",
        "lody",
        BackgroundTaskTracker(),
        routing=SweepRouting(
            owner_reads=None, owns_session=owns, publish_native=publish
        ),
    )
    sweeper.note_catalogue({"peer": _catalogue_entry("peer")})
    reader = mock.AsyncMock(return_value=True)
    persist = mock.AsyncMock()
    assert await probe_all(sweeper, persist, read_status=reader) == 0, "Skip the peer."
    owns.assert_awaited_once_with("peer")
    reader.assert_not_called()
    persist.assert_not_called()
    publish.assert_not_called()


@pytest.mark.asyncio
async def test_unbound_primary_probe_has_no_execution_basis() -> None:
    """A standalone probe can report a result without fabricating a durable basis."""
    sweeper = LiveBackgroundSweeper("selector", "lody", BackgroundTaskTracker())
    sweeper.note_catalogue({"s1": _catalogue_entry("s1")})
    reader = mock.AsyncMock(return_value=True)
    persist = mock.AsyncMock(return_value=True)
    assert await probe_all(sweeper, persist, read_status=reader) == 1, "Probe primary."
    reader.assert_awaited_once_with("selector", "s1", "lody")
    persist.assert_awaited_once()
    assert persist.await_args is not None, "Capture the primary update."
    assert persist.await_args.args[0].basis is None, (
        "No authoritative storage evidence."
    )


def test_owner_reads_require_a_routing_policy() -> None:
    """Even a route without connected readers must classify each candidate."""
    fields = {field.name: field for field in dc.fields(SweepRouting)}
    policy = fields["owns_session"]
    assert policy.default is dc.MISSING, "Require an explicit ownership policy."
    assert policy.default_factory is dc.MISSING, "Never infer a default route."


@pytest.mark.asyncio
async def test_native_ownership_translates_before_entering_the_probe(
    tmp_path: Path,
) -> None:
    """A failed ownership check cannot redirect a probe to another provider."""
    async with storage_support.opened_store(tmp_path) as store:
        sweeper = observation.Collector.primary(store, "selector").live_background
        routing = sweeper.routing
        assert routing is not None, "Bind the production ownership adapter."
        fault = OperationalError("private statement", {}, Exception("locked"))
        with mock.patch.object(type(store.registry), "owner", side_effect=fault):
            with pytest.raises(StorageUnavailableError) as translated:
                await routing.owns_session("s1")
            assert translated.value.__cause__ is fault, "Translate at the adapter."
            sweeper.note_catalogue({"s1": _catalogue_entry("s1")})
            reader = mock.AsyncMock()
            persist = mock.AsyncMock()
            with pytest.raises(StorageUnavailableError):
                await probe_all(sweeper, persist, read_status=reader)
        reader.assert_not_awaited()
        persist.assert_not_awaited()
