"""Exercise source admission through native probes and routed provider reads."""

import asyncio
import contextlib
import dataclasses as dc
import typing as typ
from unittest import mock

import pytest
from quiet_poll_support import shared_permits
from storage_support import opened_store
from test_collector_enrichment import _catalogue_entry
from test_live_background_regressions import _recent_session
from test_owner_read_lifetimes import _background
from test_session_reads import _remote
from test_source_replay import _snapshot
from test_source_supervision import _Source

from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_health import SourceHealth
from ishiban.enrichment_readers import InjectedReaderPorts
from ishiban.quiet_queue import PollKind
from ishiban.session_read_ports import COLLECTOR_LODY_CONCURRENCY
from ishiban.session_reads import ReadCapabilities
from ishiban.session_registry import ExternalSessionRef
from ishiban.source_supervision import AdditionalSource, SourceSupervision
from ishiban.source_workers import build_worker
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ishiban.session_reads import SessionReads
    from ishiban.storage import Store


@dc.dataclass(slots=True)
class _Barrier:
    """Hold admitted operations until cancellation and count their cleanup."""

    target: int
    ready: asyncio.Event = dc.field(default_factory=asyncio.Event)
    started: int = 0
    stopped: int = 0

    async def read(self, *_args: object) -> None:
        """Signal once the source owns its full share of slots."""
        self.started += 1
        if self.started == self.target:
            self.ready.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.stopped += 1


def _source(instance: str) -> AdditionalSource:
    """Bind a controllable observer to a separate instance.

    Returns
    -------
    AdditionalSource
        For example, two remote observers may share upstream names.
    """
    return AdditionalSource(instance, "remote", _Source("remote").ports)


def _reads(worker: Collector) -> SessionReads:
    """Use the worker's real routing and a short test deadline.

    Returns
    -------
    SessionReads
        A lookup that must reach its reader before a barrier is released.
    """
    reads = worker.activity_enrichment.owner_reads
    assert reads is not None, "Every collector must route its configured readers."
    return dc.replace(reads, timeout=0.5)


async def _check_released(
    budget: asyncio.Semaphore, capacity: int = COLLECTOR_LODY_CONCURRENCY
) -> None:
    """Acquire all expected slots to detect leaks after a cancelled read."""
    async with asyncio.timeout(2), contextlib.AsyncExitStack() as stack:
        for _ in range(capacity):
            await stack.enter_async_context(budget)
        assert budget.locked(), "The shared budget cannot grow after cancellation."


async def _native_page(store: Store) -> list[str]:
    """Seed many sessions with durable execution evidence for admission tests.

    Returns
    -------
    list[str]
        Distinct primary IDs eligible for the native probe.
    """
    page = [str(index) for index in range(64)]
    generation = await store.begin_generation()
    for session_id in page:
        await store.catalogue(_catalogue_entry(session_id), generation)
    return page


@pytest.mark.asyncio
async def test_many_native_probes_cannot_block_a_healthy_peer(tmp_path: Path) -> None:
    """A peer reaches its reader while all admitted primary probes are blocked."""
    source = _source("local")
    healthy = mock.AsyncMock(return_value=True)
    budget = asyncio.BoundedSemaphore(COLLECTOR_LODY_CONCURRENCY)
    options = CollectorOptions(
        supervision=SourceSupervision(additional_sources=(source,), read_budget=budget),
        provider_readers={("local", "remote"): ReadCapabilities(background=healthy)},
    )
    async with opened_store(tmp_path) as store:
        primary = Collector.primary(store, "selector", options=options)
        peer = build_worker(primary, source)
        public = await _remote(store, "local")
        native = primary.live_background
        assert native.routing is not None, "Bind native probes to the primary budget."
        # Keep admission simultaneous while retaining the real execution check.
        native = dc.replace(
            native,
            routing=dc.replace(
                native.routing, owns_session=mock.AsyncMock(return_value=True)
            ),
        )
        gate = _Barrier(2)
        tasks = [
            asyncio.create_task(
                native.probe(key, mock.AsyncMock(), read_status=gate.read)
            )
            for key in await _native_page(store)
        ]
        try:
            await asyncio.wait_for(gate.ready.wait(), timeout=2)
            assert await _background(_reads(peer), public), (
                "The peer lost its deadline."
            )
            healthy.assert_awaited_once_with("s1", mock.ANY)
            assert gate.started == 2, "Only two primary reads can reach the barrier."
        finally:
            await cancel_and_reap(tasks)
        assert gate.stopped == gate.started, "Reap every admitted native read."
        await _check_released(budget)


@pytest.mark.asyncio
@pytest.mark.parametrize("attached", [False, True])
async def test_busy_peer_leaves_capacity_for_primary_and_sibling(
    tmp_path: Path, *, attached: bool
) -> None:
    """Retained reader sets need the same protection as attached observers."""
    sources = (_source("busy"), _source("healthy"))
    gate = _Barrier(1)
    options = CollectorOptions(
        supervision=SourceSupervision(additional_sources=sources if attached else ()),
        provider_readers={
            ("busy", "remote"): ReadCapabilities(background=gate.read),
            ("healthy", "remote"): ReadCapabilities(
                background=mock.AsyncMock(return_value=True)
            ),
        },
    )
    async with opened_store(tmp_path) as store:
        primary = Collector.primary(store, "selector", options=options)
        busy, sibling = (
            [build_worker(primary, source) for source in sources]
            if attached
            else [primary, primary]
        )
        public = await _remote(store, "busy")
        target = await _remote(store, "healthy")
        readers = dc.replace(_reads(busy), timeout=10)
        tasks = [asyncio.create_task(_background(readers, public)) for _ in range(8)]
        try:
            await asyncio.wait_for(gate.ready.wait(), timeout=2)
            assert await _background(_reads(sibling), target), (
                "The sibling must progress."
            )
            async with asyncio.timeout(2), primary.lody_semaphore:
                assert gate.started == 1, (
                    "One busy owner must leave two peers runnable."
                )
        finally:
            await cancel_and_reap(tasks)
        assert gate.stopped == gate.started, "Cancel all active peer reads."


@pytest.mark.asyncio
async def test_cancelled_global_wait_returns_local_share(tmp_path: Path) -> None:
    """Queued local work cannot flood the shared semaphore or leak slots."""
    shared = asyncio.BoundedSemaphore(4)
    options = CollectorOptions(
        supervision=SourceSupervision(read_budget=shared),
        provider_readers={
            ("peer", "remote"): ReadCapabilities(activity=mock.AsyncMock())
        },
    )
    async with opened_store(tmp_path) as store:
        primary = Collector.primary(store, "selector", options=options)
        gate = primary.lody_semaphore
        assert primary.activity_enrichment.semaphore is gate, "Limit activity reads."
        assert shared_permits(primary.stale_active.semaphore) is gate, (
            "Limit stale reads."
        )
        assert shared_permits(primary.live_background.semaphore) is gate, (
            "Limit native status."
        )
        async with contextlib.AsyncExitStack() as stack:
            for _ in range(4):
                await stack.enter_async_context(shared)
            with mock.patch.object(shared, "acquire", wraps=shared.acquire) as acquire:
                tasks = [asyncio.create_task(gate.acquire()) for _ in range(64)]
                try:
                    await asyncio.sleep(0)
                    assert acquire.await_count == 2, "Queue only the primary share."
                finally:
                    await cancel_and_reap(tasks)
        await _check_released(gate, 2)
        await _check_released(shared)


@pytest.mark.asyncio
async def test_retained_owners_beyond_four_share_the_global_queue(
    tmp_path: Path,
) -> None:
    """Every retained owner can wait once when there are more owners than slots."""
    shared = asyncio.BoundedSemaphore(4)
    options = CollectorOptions(
        supervision=SourceSupervision(read_budget=shared),
        provider_readers={
            (str(index), "remote"): ReadCapabilities(recency=mock.AsyncMock())
            for index in range(5)
        },
    )
    async with opened_store(tmp_path) as store:
        primary = Collector.primary(store, "selector", options=options)
        gates = tuple(primary.source_budgets.values())
        assert len(gates) == 6, "Count the primary and all five retained readers."
        async with asyncio.timeout(2), contextlib.AsyncExitStack() as stack:
            for gate in gates[:4]:
                await stack.enter_async_context(gate)
                assert gate.locked(), "Queue at most one read per owner."
            assert shared.locked(), "Never exceed four active reads."
            queued = [asyncio.create_task(gate.acquire()) for gate in gates[4:]]
            try:
                await asyncio.sleep(0)
                assert not any(task.done() for task in queued), (
                    "Respect global admission."
                )
                await stack.aclose()
                await asyncio.gather(*queued)
            finally:
                await cancel_and_reap(queued)
                for task, gate in zip(queued, gates[4:], strict=True):
                    if not task.cancelled() and task.result():
                        gate.release()
        await _check_released(shared)


@pytest.mark.asyncio
@pytest.mark.parametrize("with_unrelated_readers", [False, True])
async def test_catalogue_only_sources_leave_all_slots_to_primary(
    tmp_path: Path, *, with_unrelated_readers: bool
) -> None:
    """A single active reader retains the original native and enrichment capacity."""
    source = _source("catalogue")
    options = CollectorOptions(
        github=False,
        supervision=SourceSupervision(additional_sources=(source,)),
        provider_readers={
            ("catalogue", "remote"): ReadCapabilities(agent=mock.AsyncMock()),
            ("catalogue", "wrong"): ReadCapabilities(background=mock.AsyncMock()),
        }
        if with_unrelated_readers
        else {},
    )
    async with opened_store(tmp_path) as store:
        primary = Collector.primary(store, "selector", options=options)
        peer = build_worker(primary, source)
        assert peer.scope.lifecycle is not store, "Fence the peer independently."
        peer.generation = await peer.scope.lifecycle.begin_generation()
        await peer.reconcile(await peer.ports.catalogue.discover())
        child = await store.registry.bind(
            ExternalSessionRef("catalogue", "remote", "child")
        )
        assert await store.session_projection(child.session_id), (
            "Publish the peer page."
        )
        await _check_released(primary.lody_semaphore)


async def _enrich_selected(
    worker: Collector, generation: int, legacy: mock.AsyncMock
) -> None:
    """Read every session whose activity this worker's own routes select."""
    enricher = worker.activity_enrichment
    scan = await worker.polls.scan(generation)
    ports = InjectedReaderPorts(legacy, mock.AsyncMock())
    async with enricher.opened_readers(ports) as readers:
        for session in scan.sessions:
            if session.kind is PollKind.ACTIVITY:
                await enricher.enrich_session(
                    session.session_id, generation, readers=readers
                )


@pytest.mark.asyncio
@pytest.mark.parametrize("worker", ["primary", "peer", "retained"])
async def test_only_responsible_worker_enriches_each_owner(
    tmp_path: Path, worker: str
) -> None:
    """The same mixed catalogue must yield disjoint reads while attached."""
    source = _source("local")
    activity = mock.AsyncMock(return_value=None)
    legacy = mock.AsyncMock(return_value=None)
    options = CollectorOptions(
        supervision=SourceSupervision(
            additional_sources=() if worker == "retained" else (source,)
        ),
        provider_readers={("local", "remote"): ReadCapabilities(activity=activity)},
    )
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await store.ingest(_snapshot(1), generation)
        public = await _remote(store, "local")
        primary = Collector.primary(store, "selector", options=options)
        selected = build_worker(primary, source) if worker == "peer" else primary
        enricher = selected.activity_enrichment
        enricher.replace_catalogue([
            _recent_session(key, 2_000_000_000_000) for key in ("s1", public)
        ])
        await _enrich_selected(selected, generation, legacy)
        if worker == "primary":
            activity.assert_not_awaited()
        else:
            activity.assert_awaited_once_with("s1", mock.ANY)
        if worker == "peer":
            legacy.assert_not_awaited()
        else:
            legacy.assert_awaited_once_with("s1", mock.ANY, mock.ANY)


@pytest.mark.asyncio
@pytest.mark.parametrize(("enabled", "count"), [(True, 3), (False, 1)])
async def test_attached_peer_inherits_auxiliary_policy(
    tmp_path: Path, *, enabled: bool, count: int
) -> None:
    """A registered peer can refresh without starting native or activity probes."""
    source = _source("local")
    options = CollectorOptions(
        auxiliary_tasks=enabled,
        supervision=SourceSupervision(additional_sources=(source,)),
        provider_readers={
            ("local", "remote"): ReadCapabilities(activity=mock.AsyncMock())
        },
    )
    async with opened_store(tmp_path) as store:
        primary = Collector.primary(store, "selector", options=options)
        peer = build_worker(primary, source)
        tasks = peer._source_tasks(None, SourceHealth())
        try:
            assert len(tasks) == count, "Only enabled peers schedule both probes."
        finally:
            await cancel_and_reap(tasks)
