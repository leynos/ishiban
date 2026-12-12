"""Regressions for fair and consistent native background observation."""

import asyncio
import typing as typ
from unittest import mock

import pytest
from storage_support import as_snapshot, opened_store

import ishiban.collector as collector_module
from ishiban.background_tasks import BackgroundTaskTracker
from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_enrichment import read_catalogue_facts
from ishiban.live_background_probe import (
    MAX_LIVE_STATUS_PROBES,
    LiveBackgroundSweeper,
    decode_native_background_status,
)
from ishiban.protocol import Catalogue, RawSession, RawSessionStatus

if typ.TYPE_CHECKING:
    import pathlib

    from ishiban.domain import CatalogueEntry
    from ishiban.primary_pr import PersistedCatalogueFacts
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
        collector = Collector(
            store, "workspace", options=CollectorOptions(github=False)
        )
        collector.generation = await store.begin_generation()
        await collector.reconcile(_catalogue(store.workspace_id, "Old title", now_ms))
        entered = asyncio.Event()
        release = asyncio.Event()
        facts_read = asyncio.Event()

        async def _delayed_persist(entry: CatalogueEntry) -> bool:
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

        async def _read_facts(
            source: Store, catalogue: Catalogue
        ) -> dict[str, PersistedCatalogueFacts | None]:
            """Signal after reconciliation passes its pre-publication read.

            Returns
            -------
            dict[str, PersistedCatalogueFacts | None]
                Facts read by the production catalogue helper.
            """
            facts = await read_catalogue_facts(source, catalogue)
            facts_read.set()
            return facts

        with mock.patch.object(collector_module, "read_catalogue_facts", _read_facts):
            reconcile = asyncio.create_task(
                collector.reconcile(_catalogue(store.workspace_id, "New title", now_ms))
            )
            await asyncio.wait_for(facts_read.wait(), 2)
        was_blocked = False
        try:
            await asyncio.wait_for(asyncio.shield(reconcile), 0.1)
        except TimeoutError:
            was_blocked = True
        finally:
            release.set()
        await asyncio.gather(sweep, reconcile)
        assert was_blocked, (
            "Reconciliation must wait while an older native publication holds the lock."
        )
        row = as_snapshot(await store.snapshot())["sessions"][0]
        assert row["title"] == "New title", (
            "An older sweep must not replace metadata from the latest reconciliation."
        )
