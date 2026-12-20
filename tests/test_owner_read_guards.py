"""Cover provider-confirmed absence, shared limits and private read evidence."""

import asyncio
import dataclasses as dc
import logging
import typing as typ
from unittest import mock

import msgspec
import pytest
import test_collector_enrichment_unknown_fence as fences
from storage_support import observed_session, opened_store
from test_collector_enrichment import _catalogue_entry
from test_live_background_regressions import _recent_session
from test_session_reads import _owner_row, _remote

from ishiban import diagnostics, session_reads
from ishiban.collector import Collector, CollectorOptions
from ishiban.domain import SessionShowMetadata
from ishiban.enrichment_readers import InjectedReaderPorts
from ishiban.session_read_diagnostics import READ_EVENTS
from ishiban.session_reads import ReadCapabilities, ReadStatus, SessionReads
from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.storage.session_queries import session_queries

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ishiban.storage import Store


async def _change_evidence(store: Store, kind: str, generation: int) -> None:
    """Change private execution or cycle the stored message timestamp."""
    if kind == "activity":
        await store.ingest(fences._unknown_turn("new-turn"), generation)
    else:
        await fences._set_child_message_at(store, generation, 1234)
        await fences._set_child_message_at(store, generation, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["activity", "recency"])
async def test_superseded_private_evidence(
    tmp_path: Path, kind: str, caplog: pytest.LogCaptureFixture
) -> None:
    """An unchanged public watermark cannot authorize either stale response."""
    async with opened_store(tmp_path) as store:
        generation, basis = await fences._seed_child(store)
        row = await session_queries(store).projection("child")
        assert row, "Seed the original child."
        entered = asyncio.Event()
        resume = asyncio.Event()

        async def read(*_args: object) -> object:
            """Pause until private evidence changes.

            Returns
            -------
            object
                Old activity or metadata still carrying the original identity.
            """
            entered.set()
            await resume.wait()
            if kind == "activity":
                return msgspec.structs.replace(observed_session(), session_id="child")
            return SessionShowMetadata("child", None, None, None)

        callback = mock.AsyncMock(side_effect=read)
        ports = ReadCapabilities(activity=callback, recency=callback)
        reads = SessionReads(
            session_queries(store), {(LEGACY_PROVIDER, "w1"): ports}, events=READ_EVENTS
        )
        task = asyncio.create_task(
            reads.lookup(
                "child", row, lambda p: getattr(p, kind), show=kind == "recency"
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=2)
        await _change_evidence(store, kind, generation)
        with caplog.at_level(logging.DEBUG, logger="ishiban.session_reads"):
            resume.set()
            result = await task
        assert "category=stale reason=evidence" in caplog.text, (
            "Explain changed evidence."
        )
        assert result.basis == basis, "Preserve the public watermark."
        assert result.status == ReadStatus.STALE, "Reject superseded private evidence."


@pytest.mark.asyncio
async def test_oversized_history_is_not_available(tmp_path: Path) -> None:
    """Apply the timestamp contract before an injected result can escape."""
    async with opened_store(tmp_path) as store:
        public, row = await _owner_row(store)
        read = mock.AsyncMock(
            return_value=SessionShowMetadata("s1", None, None, "x" * 65)
        )
        reads = SessionReads(
            session_queries(store),
            {("local", "remote"): ReadCapabilities(recency=read)},
        )
        result = await reads.lookup(public, row, lambda p: p.recency, show=True)
        assert result.status == ReadStatus.UNAVAILABLE, "Reject oversized timestamps."


def _agent_reads(store: Store, agent: mock.AsyncMock) -> SessionReads:
    """Bind a single agent callback to the provider seeded by _owner_row.

    Returns
    -------
    SessionReads
        A reader with only agent metadata supported, for example no recency.
    """
    return SessionReads(
        session_queries(store),
        {("local", "remote"): ReadCapabilities(agent=agent)},
        events=READ_EVENTS,
    )


@pytest.mark.asyncio
async def test_provider_missing_differs_from_unavailability(tmp_path: Path) -> None:
    """Only a provider that positively confirms absence can report missing."""
    async with opened_store(tmp_path) as store:
        public, row = await _owner_row(store)
        read = mock.AsyncMock(
            side_effect=[session_reads.UpstreamSessionMissingError(), None]
        )
        reads = _agent_reads(store, read)
        missing = await reads.lookup(public, row, lambda p: p.agent, show=True)
        unavailable = await reads.lookup(public, row, lambda p: p.agent, show=True)
        assert missing.status == ReadStatus.MISSING, "Keep verified absence."
        assert unavailable.status == ReadStatus.UNAVAILABLE, "Keep transport failure."


@pytest.mark.asyncio
async def test_shared_budget_and_deadline_cover_waiters(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """One shared permit caps concurrent injected readers including cancellation."""
    async with opened_store(tmp_path) as store:
        public, row = await _owner_row(store)
        caplog.clear()
        active = 0
        peak = 0

        async def block(*_args: object) -> None:
            """Keep each admitted provider callback pending until cancellation."""
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.Event().wait()
            finally:
                active -= 1

        ports = ReadCapabilities(activity=block, agent=block)
        reads = SessionReads(
            session_queries(store),
            {("local", "remote"): ports},
            semaphore=asyncio.Semaphore(1),
            timeout=0.1,
            events=READ_EVENTS,
        )
        outcomes = await asyncio.wait_for(
            asyncio.gather(
                reads.lookup(public, row, lambda p: p.activity, show=False),
                reads.lookup(public, row, lambda p: p.agent, show=True),
            ),
            timeout=2,
        )
        assert all(item.status == ReadStatus.UNAVAILABLE for item in outcomes), (
            "Bound both requests."
        )
        expected = (
            "operation=session_read category=deadline timeout=0.1 "
            f"provider_tag={diagnostics.identity_tag('local')} "
            f"workspace_tag={diagnostics.identity_tag('remote')} "
            f"session_tag={diagnostics.identity_tag('s1')}"
        )
        assert caplog.messages == [expected, expected], "Explain both timeouts safely."
        assert peak == 1, "Share one permit across operations."
        assert active == 0, "Reap cancelled callbacks."


@pytest.mark.asyncio
async def test_collector_routes_foreign_reads_to_owner(tmp_path: Path) -> None:
    """Configured owner reads translate external IDs and avoid all legacy tasks."""
    activity = mock.AsyncMock(return_value=observed_session(state="idle"))
    background = mock.AsyncMock(return_value=True)
    ports = ReadCapabilities(activity=activity, background=background)
    async with opened_store(tmp_path) as store:
        public = await _remote(store, "local")
        collector = Collector.primary(
            store,
            "workspace",
            options=CollectorOptions(
                github=False, provider_readers={("local", "remote"): ports}
            ),
        )
        generation = await store.begin_generation()
        sessions = [_recent_session(public, 2_000_000_000_000)]
        collector.activity_enrichment.replace_catalogue(sessions)
        collector.live_background.note_catalogue(
            sessions, {public: _catalogue_entry(public)}
        )
        legacy = mock.AsyncMock()
        counts = await collector.activity_enrichment.enrich_once(
            generation, readers=InjectedReaderPorts(legacy, legacy)
        )
        await collector.live_background.sweep_once(mock.AsyncMock(), read_status=legacy)
        assert counts.activity_enriched == 1, "Publish verified owner activity."
        row = await store.session_projection(public)
        assert row, "Preserve the owned projection."
        assert row["hasBackgroundTask"] is True, (
            "Persist native status under its owner."
        )
        assert row["state"] == "idle", "Keep the public key after enrichment."
    activity.assert_awaited_once_with("s1", mock.ANY)
    background.assert_awaited_once_with("s1", mock.ANY)
    legacy.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["activity", "recency"])
async def test_private_change_reopens_cache(tmp_path: Path, kind: str) -> None:
    """Cache entries survive repeated reads but never cross private changes."""
    async with opened_store(tmp_path) as store:
        generation, _ = await fences._seed_child(store)
        callback = mock.AsyncMock(return_value=None)
        ports = ReadCapabilities(**{kind: callback})
        reads = SessionReads(session_queries(store), {(LEGACY_PROVIDER, "w1"): ports})
        row = await session_queries(store).projection("child")
        assert row, "Seed the original child."
        for _ in range(2):
            await reads.lookup(
                "child", row, lambda p: getattr(p, kind), show=kind == "recency"
            )
        await _change_evidence(store, kind, generation)
        current = await session_queries(store).projection("child")
        assert current, "Keep the updated child."
        await reads.lookup(
            "child", current, lambda p: getattr(p, kind), show=kind == "recency"
        )
        first, second, third = callback.await_args_list
        assert first == second, "Identical reads must share a cache key."
        assert second != third, "Reopen after private evidence changes."


@pytest.mark.asyncio
@pytest.mark.parametrize("reconnect", [True, False])
async def test_family_recency_uses_owner_generation(
    tmp_path: Path, *, reconnect: bool
) -> None:
    """An independent reconnect fences owner reads despite a stable default."""
    async with opened_store(tmp_path) as store:
        public = await _remote(store, "local")
        journal = store.journal("local", upstream_workspace="remote")
        await journal.begin_generation()

        cache: dict[int, SessionShowMetadata] = {}

        async def read(session_id: str, _revision: int) -> SessionShowMetadata:
            """Return verified empty history after an optional reconnect.

            Returns
            -------
            SessionShowMetadata
                The owner's response for the requested upstream session.
            """
            assert session_id == "s1", "Request the owner's native session ID."
            if reconnect and not cache:
                await journal.begin_generation()
            return cache.setdefault(
                _revision, SessionShowMetadata(session_id, None, None, None)
            )

        options = CollectorOptions(
            github=False,
            provider_readers={("local", "remote"): ReadCapabilities(recency=read)},
        )
        collector = Collector.primary(store, "workspace", options=options)
        collector.activity_enrichment.replace_catalogue([
            _recent_session("parent", 2_000_000_000_000),
            dc.replace(
                _recent_session(public, 2_000_000_000_000), parent_session_id="parent"
            ),
        ])
        legacy = mock.AsyncMock()
        counts = await collector.activity_enrichment.enrich_once(
            await store.begin_generation(), readers=InjectedReaderPorts(legacy, legacy)
        )
        if reconnect:
            retry = await collector.activity_enrichment.enrich_once(
                collector.generation, readers=InjectedReaderPorts(legacy, legacy)
            )
            assert retry.recency_enriched == 1, "Commit fresh history on retry."
            assert len(cache) == 2, "Invalidate the cache key after reconnect."
        assert counts.recency_enriched == int(not reconnect), (
            "Fence the owner's generation."
        )
        legacy.assert_not_awaited()


@pytest.mark.asyncio
async def test_shared_reader_uses_the_selected_cache_policy(tmp_path: Path) -> None:
    """The same callback may serve execution and metadata with different fences."""
    async with opened_store(tmp_path) as store:
        generation, _ = await fences._seed_child(store)
        callback = mock.AsyncMock(return_value=None)
        ports = ReadCapabilities(activity=callback, recency=callback)
        reads = SessionReads(session_queries(store), {(LEGACY_PROVIDER, "w1"): ports})
        for attempt in range(2):
            if attempt:
                await _change_evidence(store, "recency", generation)
            projection = await reads.queries.projection("child")
            assert projection is not None, "Keep the child available."
            await reads.activity_result("child", projection)
            await reads.lookup("child", projection, lambda p: p.recency, show=True)
    activity, metadata, next_activity, next_metadata = callback.await_args_list
    assert activity == next_activity, "Message changes cannot invalidate activity."
    assert metadata != next_metadata, "Metadata must see even reverted messages."
