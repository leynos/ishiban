"""Cached runtime outcomes survive real API and collector lifecycle boundaries."""

import asyncio
import dataclasses as dc
import typing as typ
from unittest import mock

import msgspec
import pytest
import pytest_asyncio
import sqlalchemy as sa
from board_replay_support import replay_events
from falcon import testing
from sqlalchemy import event as sa_event
from storage_support import EventOptions, envelope, observed_session
from test_source_replay import _snapshot

from ishiban.api import create_app
from ishiban.domain import Turn
from ishiban.lazy_activity import LazyActivity
from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.storage import Store
from ishiban.storage.collector_boundary import StorageUnavailableError, storage_call
from ishiban.storage.source_journal import SourceJournal

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import sqlite3
    from pathlib import Path


@dc.dataclass(slots=True)
class FailureCase:
    """Own the process identities and read spy for this module's restart cases."""

    url: str
    writer: Store
    generation: int
    lookup: mock.AsyncMock


@pytest_asyncio.fixture
async def collected_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> cabc.AsyncIterator[FailureCase]:
    """Collect one failure through Falcon while checking raw journal immutability.

    Yields
    ------
    FailureCase
        Independent collector identity and an already closed first API process.
    """
    url = f"sqlite+aiosqlite:///{tmp_path / 'journal.sqlite3'}"
    writer = Store(url, "w1")
    await writer.initialize()
    generation = await writer.begin_generation()
    unknown = observed_session(state="unknown", source="metadata")
    await writer.ingest(envelope(1, options=EventOptions(session=unknown)), generation)
    lookup = mock.AsyncMock(
        return_value=observed_session(
            state="idle",
            latest_turn=Turn("failed-turn", "failed", error="Provider failed"),
        )
    )
    monkeypatch.setattr(LazyActivity, "read", lookup)
    baseline = await writer.snapshot()
    events_before = await writer.events(0)
    case = FailureCase(url, writer, generation, lookup)
    try:
        async with testing.ASGIConductor(create_app(Store(url, "w1"))) as conductor:
            assert (await conductor.simulate_get("/api/v1/sessions/s1/activity")).json[
                "session"
            ]["latestTurn"]["state"] == "failed", "The lookup must collect a failure."
            assert await writer.snapshot() == baseline, (
                "The raw journal snapshot stays unchanged."
            )
            assert await writer.events(0) == events_before, (
                "Caching must not append or rewrite events."
            )
        yield case
    finally:
        await case.writer.close()


@pytest.mark.asyncio
async def test_failed_activity_survives_refresh_and_both_process_restarts(
    collected_failure: FailureCase,
) -> None:
    """A fresh API restores failures without another CLI read or journal write."""
    async with testing.ASGIConductor(
        create_app(Store(collected_failure.url, "w1"))
    ) as conductor:
        response = await conductor.simulate_get("/api/v1/snapshot")
        assert response.json["sessions"][0]["latestTurn"] is not None, (
            "A fresh snapshot must retain the on-demand turn outcome."
        )
        assert (
            response.json["sessions"][0]["latestTurn"]["error"] == "Provider failed"
        ), "Refreshing the board must retain the diagnostic."

    await collected_failure.writer.close()
    collected_failure.writer = Store(collected_failure.url, "w1")
    await collected_failure.writer.initialize()
    collected_failure.generation = await collected_failure.writer.begin_generation()
    updated = msgspec.structs.replace(
        observed_session(state="unknown", source="metadata"), title="Updated metadata"
    )
    await collected_failure.writer.ingest(
        envelope(1, options=EventOptions(stream_id="restart", session=updated)),
        collected_failure.generation,
    )
    updated = msgspec.structs.replace(updated, source="persisted", freshness="synced")
    revision = await collected_failure.writer.ingest(
        envelope(2, options=EventOptions(stream_id="restart", session=updated)),
        collected_failure.generation,
    )
    api_store = Store(collected_failure.url, "w1")
    async with testing.ASGIConductor(create_app(api_store)) as conductor:
        response = await conductor.simulate_get("/api/v1/snapshot")
        session = response.json["sessions"][0]
        assert session["state"] == "idle", "Unknown startup state must retain activity."
        assert session["latestTurn"]["state"] == "failed", (
            "Both restarts retain failure."
        )
        assert session["activitySource"] == "lazy", "Keep actual evidence provenance."
        assert session["title"] == "Updated metadata", "Retain newer session metadata."
        assert session["lastEventId"] == revision, (
            "Current collector revisions advance."
        )
        stream = replay_events(api_store).tail(revision - 1)
        try:
            event = await anext(stream)
            session = msgspec.convert(event.json, type=dict[str, object])
            session = msgspec.convert(session["projection"], type=dict[str, object])
            assert (
                msgspec.convert(session["latestTurn"], type=Turn).state == "failed"
            ), "Live replay must retain the same cached failure as a snapshot."
            assert event.event_id == str(revision), "The cache cannot create a cursor."
        finally:
            await stream.aclose()
    collected_failure.lookup.assert_awaited_once()


@pytest.mark.asyncio
async def test_new_execution_permanently_supersedes_cached_failure(
    collected_failure: FailureCase,
) -> None:
    """A missed known update then unknown state cannot resurrect an old failure."""
    async with testing.ASGIConductor(
        create_app(Store(collected_failure.url, "w1"))
    ) as conductor:
        await collected_failure.writer.ingest(
            envelope(2, options=EventOptions(session=observed_session())),
            collected_failure.generation,
        )
        await collected_failure.writer.ingest(
            envelope(
                3,
                options=EventOptions(
                    session=observed_session(state="unknown", source="persisted")
                ),
            ),
            collected_failure.generation,
        )
        response = await conductor.simulate_get("/api/v1/snapshot")
        current = response.json["sessions"][0]
        assert current["state"] == "unknown", "New execution invalidates cached facts."
        assert current["latestTurn"] is None, "An old cached failure cannot reappear."
        assert current.get("activitySource") is None, "Discard invalidated provenance."


def _pause_legacy_save(
    api: Store, collector: Store, monkeypatch: pytest.MonkeyPatch
) -> tuple[asyncio.Event, asyncio.Event]:
    """Keep the generation check and commit separate during a real contention test.

    Returns
    -------
    tuple[asyncio.Event, asyncio.Event]
        The check signal and the event that lets the sidecar commit.
    """

    def read_only(connection: sa.Connection) -> None:
        """Require every API journal transaction to be read-only."""
        connection.exec_driver_sql("PRAGMA query_only=ON")

    def short_wait(connection: sqlite3.Connection, _record: object) -> None:
        """Shorten the real SQLite contention timeout for the test."""
        connection.execute("PRAGMA busy_timeout=25")

    sa_event.listen(api._engine.sync_engine, "begin", read_only)
    sa_event.listen(
        collector._activity_cache._engine.sync_engine, "connect", short_wait
    )
    checked = asyncio.Event()
    release = asyncio.Event()
    original = SourceJournal.current_generation

    async def pause_after_check(journal: SourceJournal) -> int | None:
        """Pause after the API has read the owner's current generation.

        Returns
        -------
        int or None
            The generation observed before the collector attempted to reconnect.
        """
        result = await original(journal)
        if journal.engine is api._engine:
            checked.set()
            await release.wait()
        return result

    monkeypatch.setattr(SourceJournal, "current_generation", pause_after_check)
    return checked, release


async def _assert_restart_is_serialized(
    collector: Store,
    advance: cabc.Callable[[], cabc.Awaitable[int]],
    pending: asyncio.Task[dict[str, object] | None],
    signals: tuple[asyncio.Event, asyncio.Event],
) -> None:
    """Require lock contention to abort the restart before any journal write."""
    checked, release = signals
    before = await collector.snapshot()
    try:
        await asyncio.wait_for(checked.wait(), timeout=2)
        with pytest.raises(
            StorageUnavailableError, match="Storage operation unavailable"
        ):
            await storage_call(advance())
        assert await collector.snapshot() == before, "A blocked restart cannot append."
    finally:
        release.set()
        saved = await pending
    assert saved, "The checked result commits before a successful restart."


@pytest.mark.asyncio
@pytest.mark.parametrize("via_handle", [False, True], ids=["store", "journal"])
async def test_generation_cannot_overtake_a_checked_legacy_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, via_handle: bool
) -> None:
    """A collector must wait or retry until a checked API save actually commits."""
    url = f"sqlite+aiosqlite:///{tmp_path / 'journal.sqlite3'}"
    collector = Store(url, "w1")
    api = Store(url, "w1")

    signals = _pause_legacy_save(api, collector, monkeypatch)
    try:
        await collector.initialize()
        await api.initialize(migrate=False)
        first = await collector.begin_generation()
        await collector.ingest(_snapshot(1), first)
        row = await api.session_projection("s1")
        assert row, "Seed an unknown legacy session."
        source = collector.journal(LEGACY_PROVIDER) if via_handle else collector
        save = asyncio.create_task(
            api.remember_activity({**row, "state": "idle", "_sourceGeneration": first})
        )
        await _assert_restart_is_serialized(
            collector, source.begin_generation, save, signals
        )
        assert await source.begin_generation() == first + 1, "Retry after commit."
        assert (await api.restore_activity([row]))[0]["state"] == "idle", (
            "Retain accepted legacy evidence."
        )
    finally:
        await api.close()
        await collector.close()


@pytest.mark.asyncio
async def test_private_memory_generation_guard_releases_after_cancellation() -> None:
    """Private engines must never open a second transaction on the same connection."""
    store = Store("sqlite+aiosqlite:///:memory:", "w1")
    try:
        await store.initialize()
        async with store._activity_cache.generation_guard():
            pending = asyncio.create_task(store.begin_generation())
            await asyncio.sleep(0)
            assert not pending.done(), "The existing in-memory writer owns the guard."
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
        assert await asyncio.wait_for(store.begin_generation(), timeout=2) == 1, (
            "A cancelled waiter must not advance or retain the generation lock."
        )
    finally:
        await store.close()
