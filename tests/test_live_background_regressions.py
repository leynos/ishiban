"""Regressions for fair and consistent native background observation."""

import asyncio
import json
import typing as typ
from unittest import mock

import pytest
import sqlalchemy as sa
from storage_support import as_snapshot, opened_store

from ishiban import collector_enrichment
from ishiban.background_tasks import BackgroundTaskTracker
from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_publication import CataloguePublication, sweep_publication
from ishiban.domain import Envelope, NativeUpdate, ObservedSession
from ishiban.live_background_probe import (
    MAX_LIVE_STATUS_PROBES,
    LiveBackgroundSweeper,
    decode_native_background_status,
)
from ishiban.native_sweep_batch import NativePublication
from ishiban.observation import CataloguePage as Catalogue
from ishiban.observation import DiscoveredSession as RawSession
from ishiban.observation import SessionStatus as RawSessionStatus
from ishiban.storage.collector_boundary import StorageUnavailableError
from ishiban.storage.models import source_events

if typ.TYPE_CHECKING:
    import contextlib
    import pathlib

    from ishiban.domain import CatalogueEntry
    from ishiban.storage import Store


def _recent_session(
    session_id: str, now_ms: int, *, title: str = "Session"
) -> RawSession:
    """Build one recent persisted-idle catalogue row.

    Returns
    -------
    RawSession
        A row eligible for bounded native-status probing.
    """
    return RawSession(
        id=session_id,
        title=title,
        last_message_at=now_ms - 1_000,
        status=RawSessionStatus(type="idle"),
    )


def _catalogue(workspace_id: str, title: str, now_ms: int) -> Catalogue:
    """Build one-session catalogue for an observed title revision.

    Returns
    -------
    Catalogue
        A catalogue containing the recent idle session.
    """
    return Catalogue(
        ok=True,
        workspace_id=workspace_id,
        sessions=[_recent_session("s1", now_ms, title=title)],
    )


async def _seed_collector(store: Store, now_ms: int) -> Collector:
    """Start a collector with an idle session eligible for native probing.

    Returns
    -------
    Collector
        A collector with its initial catalogue persisted.
    """
    collector = Collector.primary(
        store, "workspace", options=CollectorOptions(github=False)
    )
    collector.generation = await store.begin_generation()
    await collector.reconcile(_catalogue(store.workspace_id, "Old title", now_ms))
    return collector


async def _sweep_confirmed_native_status(collector: Collector) -> int:
    """Probe and publish a confirmed native status for the seeded session.

    Returns
    -------
    int
        Number of accepted native status changes.
    """
    return await collector.live_background.sweep_once(
        collector._persist_catalogue_entry,
        read_status=mock.AsyncMock(return_value=True),
    )


def test_native_background_requires_confirmed_persisted_idle() -> None:
    """Machine presence without a persisted status cannot assert native work."""
    raw = (
        b'{"ok":true,"sessionId":"s1","liveStatus":'
        b'{"state":"running","source":"machine"}}'
    )
    assert decode_native_background_status(raw, expected_session_id="s1") is None, (
        "A missing persisted status must remain unverified."
    )


@pytest.mark.asyncio
async def test_live_sweeps_rotate_beyond_first_bounded_page() -> None:
    """Repeated sweeps eventually probe every eligible recent session."""
    now_ms = 2_000_000_000_000
    tracker = BackgroundTaskTracker()
    sweeper = LiveBackgroundSweeper(
        "workspace", "lody", tracker, clock_ms=lambda: now_ms
    )
    sessions = [
        _recent_session(f"s-{index:03d}", now_ms)
        for index in range(MAX_LIVE_STATUS_PROBES + 1)
    ]
    sweeper.note_catalogue(sessions, {})
    read_status = mock.AsyncMock(return_value=None)
    assert await sweeper.sweep_once(mock.AsyncMock(), read_status=read_status) == 0, (
        "Unknown status must leave tracker and storage untouched."
    )
    first_ids = {call.args[1] for call in read_status.await_args_list}
    assert len(first_ids) == MAX_LIVE_STATUS_PROBES, (
        "One sweep must retain the per-sweep probe bound."
    )
    read_status.reset_mock()
    await sweeper.sweep_once(mock.AsyncMock(), read_status=read_status)
    second_ids = {call.args[1] for call in read_status.await_args_list}
    assert len(second_ids) <= MAX_LIVE_STATUS_PROBES, (
        "Rotation must not increase per-sweep probe volume."
    )
    assert len(first_ids | second_ids) == len(sessions), (
        "The next sweep must reach the session skipped by the first bounded page."
    )


@pytest.mark.asyncio
async def test_sweeper_cannot_restore_stale_catalogue_metadata(
    tmp_path: pathlib.Path,
) -> None:
    """A concurrent reconciliation must win over an older status publication."""
    now_ms = 2_000_000_000_000
    async with opened_store(tmp_path) as store:
        collector = await _seed_collector(store, now_ms)
        entered = asyncio.Event()
        release = asyncio.Event()
        waiting = asyncio.Event()

        async def _delayed_persist(entry: NativeUpdate) -> bool:
            """Delay one old native-status write while reconciliation advances.

            Returns
            -------
            bool
                Whether the collector accepted the native update.
            """
            entered.set()
            await release.wait()
            return await collector._persist_catalogue_entry(entry)

        sweep = asyncio.create_task(
            collector.live_background.sweep_once(
                _delayed_persist,
                read_status=mock.AsyncMock(return_value=True),
            )
        )
        await asyncio.wait_for(entered.wait(), 2)

        native = collector.live_background
        scope = native.publication_scope

        def signal_waiter() -> contextlib.AbstractAsyncContextManager[None]:
            """Signal the attempt to enter the locked publication phase.

            Returns
            -------
            contextlib.AbstractAsyncContextManager[None]
                The real lock scope shared with the delayed native write.
            """
            waiting.set()
            return scope()

        with (
            mock.patch.object(native, "publication_scope", signal_waiter),
            mock.patch.object(
                collector_enrichment,
                "read_catalogue_facts",
                wraps=collector_enrichment.read_catalogue_facts,
            ) as load,
        ):
            reconcile = asyncio.create_task(
                collector.reconcile(_catalogue(store.workspace_id, "New title", now_ms))
            )
            try:
                await asyncio.wait_for(waiting.wait(), 2)
                load.assert_not_awaited()
            finally:
                release.set()
                await asyncio.gather(sweep, reconcile)
            load.assert_awaited_once()
        row = as_snapshot(await store.snapshot())["sessions"][0]
        assert row["title"] == "New title", (
            "An older sweep must not replace metadata from the latest reconciliation."
        )


@pytest.mark.asyncio
async def test_native_sweep_preserves_newer_observer_metadata(
    tmp_path: pathlib.Path,
) -> None:
    """A native status change must not restore catalogue metadata over an event."""
    now_ms = 2_000_000_000_000
    async with opened_store(tmp_path) as store:
        collector = await _seed_collector(store, now_ms)
        await store.ingest(
            Envelope(
                1,
                "observer-stream",
                1,
                now_ms,
                store.workspace_id,
                "session.changed",
                "s1",
                ObservedSession(
                    session_id="s1",
                    machine_id="new-machine",
                    title="Observer title",
                    archived=True,
                    state="idle",
                    source="persisted",
                    freshness="synced",
                ),
            ),
            collector.generation,
        )
        changed = await _sweep_confirmed_native_status(collector)
        row = as_snapshot(await store.snapshot())["sessions"][0]
        async with store._engine.connect() as connection:
            raw_payload = await connection.scalar(
                sa.select(source_events.c.payload_json).where(
                    source_events.c.source == "lody.status"
                )
            )
    assert changed == 1, "A confirmed native update must publish provenance."
    stored = typ.cast("dict[str, object]", row)
    assert (stored["title"], stored["machineId"], stored["archived"]) == (
        "Observer title",
        "new-machine",
        True,
    ), "Native publication must preserve newer observer metadata."
    assert raw_payload is not None, "Native provenance must append a source event."
    assert json.loads(raw_payload) == {
        "sessionId": "s1",
        "hasBackgroundTask": True,
        "backgroundTaskSources": ["native_background"],
    }, "The source payload must describe provenance without stale catalogue metadata."


@pytest.mark.asyncio
async def test_native_sweep_does_not_restore_removed_session(
    tmp_path: pathlib.Path,
) -> None:
    """A removed observer row cannot be revived by cached native candidates."""
    now_ms = 2_000_000_000_000
    async with opened_store(tmp_path) as store:
        collector = await _seed_collector(store, now_ms)
        await store.ingest(
            Envelope(
                1,
                "observer-stream",
                1,
                now_ms,
                store.workspace_id,
                "session.removed",
                "s1",
                None,
            ),
            collector.generation,
        )
        changed = await _sweep_confirmed_native_status(collector)
        row = as_snapshot(await store.snapshot())["sessions"][0]
    assert changed == 0, "A native candidate must not publish onto a removed row."
    assert row["removed"] is True, "The native sweep must preserve the tombstone."


@pytest.mark.asyncio
async def test_partial_catalogue_publication_fences_native_decisions(
    tmp_path: pathlib.Path,
) -> None:
    """A failed later catalogue write fences earlier native decisions and cache."""
    now_ms = 2_000_000_000_000
    async with opened_store(tmp_path) as store:
        collector = await _seed_collector(store, now_ms)
        catalogue = Catalogue(
            ok=True,
            workspace_id=store.workspace_id,
            sessions=[_recent_session("s1", now_ms), _recent_session("s2", now_ms)],
        )
        stale_revision = collector.live_background.catalogue_revision
        stale_active_revision = collector.stale_active.catalogue_revision
        cached_entry = collector._resolved_entry(catalogue.sessions[0], None)
        writes = 0

        async def write_entry(entry: CatalogueEntry) -> None:
            """Commit the first row, then fail the later session write.

            Raises
            ------
            StorageUnavailableError
                On the second entry to model a partial publication.
            """
            nonlocal writes
            await asyncio.sleep(0)
            writes += 1
            if writes == 2:
                raise StorageUnavailableError

        on_interrupted = mock.Mock()
        publication = CataloguePublication(
            catalogue,
            lambda: collector_enrichment.read_catalogue_facts(store, catalogue),
            collector._resolved_entry,
            write_entry,
            on_interrupted,
        )
        with pytest.raises(StorageUnavailableError):
            await collector.live_background.publish_catalogue(
                lambda: sweep_publication(publication, None),
                after_failure=collector.stale_active.invalidate_catalogue,
            )
        on_interrupted.assert_called_once_with(catalogue.sessions[:1])
        assert collector.live_background.catalogue_revision != stale_revision, (
            "A failed publication must invalidate the captured revision."
        )
        assert collector.stale_active.catalogue_revision != stale_active_revision, (
            "A failed publication must also invalidate the stale-active revision."
        )
        assert not await collector.live_background.publish_native_status(
            NativePublication("s1", stale_revision, is_active=True),
            mock.AsyncMock(),
        ), "A decision captured before the failure must be rejected."
        assert not collector.live_background.is_current_metadata(cached_entry), (
            "A stale cache must reject native writes until a complete publication."
        )


@pytest.mark.asyncio
async def test_partial_page_reports_committed_members(tmp_path: pathlib.Path) -> None:
    """An incomplete page fences its written rows even when every write succeeds."""
    now_ms = 2_000_000_000_000
    async with opened_store(tmp_path) as store:
        collector = await _seed_collector(store, now_ms)
        row = _recent_session("new", now_ms)
        page = Catalogue(
            workspace_id=store.workspace_id, sessions=[row], complete=False
        )
        write = mock.AsyncMock()
        interrupted = mock.Mock()
        publication = CataloguePublication(
            page,
            mock.AsyncMock(return_value={}),
            collector._resolved_entry,
            write,
            interrupted,
        )
        committed = await publication.publish()
        assert list(committed) == [row.id], "Report only this page's accepted rows."
        write.assert_awaited_once_with(committed[row.id])
        interrupted.assert_not_called()

        activity = collector.activity_enrichment
        with mock.patch.object(
            activity, "note_partial_catalogue", wraps=activity.note_partial_catalogue
        ) as activity_update:
            await collector.reconcile(page)
        activity_update.assert_called_once_with([row])
        assert await store.session_projection(row.id), "Retain the committed row."


@pytest.mark.asyncio
async def test_native_sweep_yields_to_waiting_activity() -> None:
    """A metadata read arriving during a sweep must not wait for its whole page."""
    now_ms = 2_000_000_000_000
    sweeper = LiveBackgroundSweeper(
        "workspace", "lody", BackgroundTaskTracker(), clock_ms=lambda: now_ms
    )
    sweeper.semaphore = asyncio.Semaphore(1)
    sessions = [
        _recent_session(f"s-{index:03d}", now_ms)
        for index in range(MAX_LIVE_STATUS_PROBES)
    ]
    sweeper.note_catalogue(sessions, {})
    started = asyncio.Event()
    resume = asyncio.Event()
    probes: list[str] = []

    async def probe(_workspace: str, session_id: str, _executable: str) -> None:
        """Hold the first permit while an activity reader joins the queue."""
        probes.append(session_id)
        started.set()
        await resume.wait()

    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        group.create_task(sweeper.sweep_once(mock.AsyncMock(), read_status=probe))
        await started.wait()
        resume.set()
        async with sweeper.semaphore:
            ahead = len(probes)
    assert ahead <= 4, "Only the active worker pool may queue before metadata."
    assert len(probes) == len(sessions), "Fairness must not discard selected probes."
