"""Check targeted reads under the same lifetimes as supervised observers.

The controlled sources drive the real collector and its journal. A blocked
provider callback makes cancellation visible even during reconnect backoff.
"""

import asyncio
import contextlib
import dataclasses as dc
import functools
import typing as typ
from unittest import mock

import pytest
from storage_support import opened_store
from test_collector_enrichment import _metadata_envelope
from test_source_supervision import _event, _Pacing, _pair_options, _Source, _wait

from ishiban.cached_lody_reads import CachedLodyReads, CachedReadPolicy
from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_health import SourceHealth
from ishiban.enrichment_candidates import MAX_UNKNOWN_ACTIVITY_PROBES
from ishiban.enrichment_readers import provider_only_readers
from ishiban.observation import SourceDiagnostic
from ishiban.session_reads import ReadCapabilities
from ishiban.source_refresh import RefreshSink
from ishiban.source_supervision import AdditionalSource, SourceSupervision
from ishiban.source_workers import build_worker
from ishiban.task_ownership import (
    ReadGroup,
    cancel_and_reap,
    source_read_scope,
)

if typ.TYPE_CHECKING:
    from pathlib import Path


@dc.dataclass(slots=True)
class _Probe:
    """Hold a read open until its own source stops."""

    started: asyncio.Event = dc.field(default_factory=asyncio.Event)
    cancelled: asyncio.Event = dc.field(default_factory=asyncio.Event)
    calls: int = 0

    async def read(self, key: str, _revision: int) -> None:
        """Observe cancellation of an in-flight child read."""
        assert key == "child", "The provider sees its own external identity."
        self.calls += 1
        self.started.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.cancelled.set()


def _refuse(source: _Source) -> None:
    """End one attachment with a retained refusal diagnostic."""
    source.queue.put_nowait(SourceDiagnostic("refused"))
    source.queue.put_nowait(None)


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", [False, True])
async def test_refusal_stops_only_its_own_reads(
    tmp_path: Path, *, cached: bool
) -> None:
    """The peer owns its reads during a primary outage and its own refusal."""
    primary, peer, pacing = _Source("w1"), _Source("remote"), _Pacing()
    probe = _Probe()
    budget = asyncio.Semaphore(1)
    cache = CachedLodyReads[tuple[str, int], None](
        CachedReadPolicy(4, 4, 10, 1),
        asyncio.get_running_loop().time,
        lambda key: probe.read(*key),
    )
    activity = ReadCapabilities(activity=probe.read)
    if cached:
        activity = ReadCapabilities(
            activity=lambda key, revision: cache.read((key, revision)),
            for_group=lambda group: ReadCapabilities(
                activity=lambda key, revision: cache.read((key, revision), group=group)
            ),
        )
    options = dc.replace(
        _pair_options(primary, peer, pacing, budget),
        provider_readers={("local", peer.workspace): activity},
    )
    async with opened_store(tmp_path) as store, contextlib.AsyncExitStack() as stack:
        stack.push_async_callback(cache.close)
        task = asyncio.create_task(
            Collector.primary(store, "selector", options=options).run()
        )
        try:
            await _wait(store, "following", "following")
            await asyncio.wait_for(probe.started.wait(), timeout=4)
            _refuse(peer)
            await _wait(store, "following", "disconnected")
            assert probe.cancelled.is_set(), "Drain targeted reads before backoff."
            assert not budget.locked(), "Release the shared slot before backoff."
            primary.queue.put_nowait(_event("w1", 2))
            await asyncio.wait_for(primary.accepted.wait(), timeout=4)
            assert probe.calls == 1, "A refused peer receives no replacement read."
            probe.started.clear()
            probe.cancelled.clear()
            pacing.reconnect.set()
            await _wait(store, "following", "following")
            pacing.reconnect.clear()
            await asyncio.wait_for(probe.started.wait(), timeout=4)
            _refuse(primary)
            await _wait(store, "disconnected", "following")
            assert not probe.cancelled.is_set(), "Keep the healthy peer running."
            assert probe.calls == 2, "Resume on peer readiness only."
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert probe.cancelled.is_set(), "Shutdown drains the final peer read."
        assert not budget.locked(), "Shutdown must return the shared permit."
        assert not cache._writers, "Cancelled reads must release their writer tokens."


@pytest.mark.asyncio
async def test_first_peer_page_excludes_competing_unknown_sessions(
    tmp_path: Path,
) -> None:
    """A full page of earlier primary IDs cannot displace the sole local read."""
    peer = _Source("remote")
    source = AdditionalSource("local", peer.workspace, peer.ports)
    activity = mock.AsyncMock(return_value=None)
    options = CollectorOptions(
        github=False,
        supervision=SourceSupervision(additional_sources=(source,)),
        provider_readers={
            ("local", peer.workspace): ReadCapabilities(activity=activity)
        },
    )
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        for sequence in range(1, MAX_UNKNOWN_ACTIVITY_PROBES + 2):
            await store.ingest(
                _metadata_envelope(f"!legacy-{sequence}", sequence), generation
            )
        primary = Collector.primary(store, "selector", options=options)
        worker = build_worker(primary, source)
        worker.generation = await worker.scope.lifecycle.begin_generation()
        await worker.reconcile(await peer.discover())
        await worker.activity_enrichment.enrich_once(
            worker.generation, readers=provider_only_readers()
        )
        activity.assert_awaited_once_with("child", mock.ANY)


@pytest.mark.asyncio
@pytest.mark.parametrize("is_peer", [False, True])
async def test_generation_drain_preserves_an_unrelated_cache_waiter(
    *, is_peer: bool
) -> None:
    """A shared adapter cannot transfer ownership of another observer or API flight."""
    started = asyncio.Event()
    release = asyncio.Event()
    probe = _Probe()

    async def load(key: str) -> None:
        """Block the API load until the collector has drained its own loader."""
        if started.is_set():
            await probe.read(key, 1)
        else:
            started.set()
            await release.wait()

    cache = CachedLodyReads(
        CachedReadPolicy(4, 4, 10, 1), asyncio.get_running_loop().time, load
    )
    other = ReadGroup() if is_peer else None
    unrelated = asyncio.create_task(cache.read("child", group=other))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        async with source_read_scope() as group:
            waiter = asyncio.create_task(cache.read("child", group=group))
            try:
                await asyncio.wait_for(probe.started.wait(), timeout=2)
            finally:
                await cancel_and_reap([waiter])
            assert not probe.cancelled.is_set(), "A waiter cannot cancel its loader."
        assert probe.cancelled.is_set(), "The generation must cancel its loader."
        assert not unrelated.done(), "Keep the other generation or API read."
        release.set()
        await asyncio.wait_for(unrelated, timeout=2)
    finally:
        await cache.close()
        await cancel_and_reap([unrelated])


@pytest.mark.asyncio
@pytest.mark.parametrize("old_result", [None, "older"])
@pytest.mark.parametrize("api_first", [False, True])
async def test_late_loader_cannot_replace_a_newer_cache_entry(
    old_result: str | None, *, api_first: bool
) -> None:
    """Each waiter gets its own result, but only the latest load sets the TTL."""
    started = asyncio.Event()
    release = asyncio.Event()
    now = 0.0
    calls = 0

    async def load(_key: str) -> str:
        """Delay the first result until the competing read has succeeded.

        Returns
        -------
        str
            A distinct value for each successful observation.

        Raises
        ------
        OSError
            If the first observation failed.
        """
        nonlocal calls
        calls += 1
        if calls > 1:
            return f"observation-{calls}"
        started.set()
        await release.wait()
        if old_result is None:
            raise OSError
        return old_result

    cache = CachedLodyReads(CachedReadPolicy(1, 2, 10, 1), lambda: now, load)
    collector_read = functools.partial(cache.read, group=ReadGroup())
    first, second = (
        (cache.read, collector_read) if api_first else (collector_read, cache.read)
    )
    old = asyncio.create_task(first("child"))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        fresh = await asyncio.wait_for(second("child"), timeout=2)
        assert fresh == "observation-2", "A distinct scope can refresh."
        now = 5.0
        release.set()
        assert await old == old_result, "The original waiter owns its result."
        assert await cache.read("child") == "observation-2", "Keep the newer result."
        now = 10.0
        assert await cache.read("child") == "observation-3", "Keep the original expiry."
        assert not cache._writers, "Completed reads must release their writer tokens."
    finally:
        await cache.close()
        await cancel_and_reap([old])


@pytest.mark.asyncio
async def test_refusal_suspends_per_session_probes(tmp_path: Path) -> None:
    """Only catalogue polling may run while the observer is rate limited."""
    async with opened_store(tmp_path) as store:
        collector = Collector.primary(
            store, "selector", options=CollectorOptions(github=False)
        )
        collector.generation = await store.begin_generation()
        refresh = mock.AsyncMock()
        blocked = SourceHealth.blocked_by("throttled")
        with mock.patch.object(collector, "_refresh", refresh):
            tasks = collector._source_tasks(None, blocked)
            try:
                assert len(tasks) == 1, "Refusal must suspend every targeted reader."
                await asyncio.gather(*tasks)
                refresh.assert_awaited_once_with(
                    None, start_immediately=True, health=blocked
                )
            finally:
                await cancel_and_reap(tasks)
            resumed = collector._source_tasks(None, SourceHealth())
            try:
                assert len(resumed) == 4, (
                    "A ready generation restores all four workers."
                )
            finally:
                await cancel_and_reap(resumed)


@pytest.mark.asyncio
async def test_refusal_poll_failure_retains_the_disconnection(tmp_path: Path) -> None:
    """Report failed discovery once while preserving the refusal in storage."""
    sink = mock.Mock(spec=RefreshSink)
    error = TimeoutError("private")
    async with opened_store(tmp_path) as store:
        collector = Collector.primary(
            store,
            "selector",
            options=CollectorOptions(github=False, source_ports=_Source("w1").ports()),
        )
        collector.generation = await store.begin_generation()
        collector.scope.refresh.reports.sink = sink
        with mock.patch.object(
            _Source, "discover_offline", side_effect=error, create=True
        ):
            await collector._refresh_once(health=SourceHealth.blocked_by("throttled"))
        sink.failure.assert_called_once_with("unavailable", error)
        state = typ.cast("dict[str, object]", (await store.snapshot())["collector"])
        assert state["state"] == "disconnected", "Keep the refused generation offline."
        assert state["lastError"] == "throttled", "Retain the original refusal."
