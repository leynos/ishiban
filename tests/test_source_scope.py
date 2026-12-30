"""Exercise source admission before any provider can perform work."""

import asyncio
import typing as typ
from unittest import mock

import cyclopts
import pytest
from hypothesis import given
from hypothesis import strategies as st
from storage_support import opened_store
from test_source_supervision import _event, _Source

from ishiban import cli
from ishiban.collector import Collector
from ishiban.collector_health import SourceHealth
from ishiban.collector_wiring import CollectorBinding, CollectorOptions, bind_observer
from ishiban.observation import Observation, ProtocolError, SourceDiagnostic
from ishiban.observer_diagnostics import ObserverErrorRecorder, ObserverKind
from ishiban.observer_generation import ObserverGeneration
from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.source_supervision import (
    MAX_REFRESHES,
    MAX_SOURCES,
    AdditionalSource,
    SourceScope,
    SourceSettings,
    SourceSupervision,
    peer_scope,
    primary_scope,
)
from ishiban.source_workers import refresh_catalogue

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
async def test_corrupt_marker_prevents_peer_startup(tmp_path: Path) -> None:
    """An invalid marker must retain the actionable single-source diagnostic."""
    marker = tmp_path / "workspace.json"
    marker.write_bytes(b"{")
    options = CollectorOptions(
        supervision=SourceSupervision(
            additional_sources=(
                AdditionalSource("local", "peer", _Source("peer").ports),
            )
        )
    )
    with pytest.raises(
        cyclopts.ValidationError, match="Cannot read the saved workspace"
    ):
        await cli.collect_workspace(tmp_path, "selector", options)
    assert marker.read_bytes() == b"{", "Keep the original marker for recovery."


@given(
    st.lists(st.sampled_from([LEGACY_PROVIDER, "a", "b", "c", "d", "e"]), max_size=7)
)
def test_only_distinct_bounded_peers_are_admitted(names: list[str]) -> None:
    """The primary occupies one slot and its name cannot be reclaimed."""
    peers = tuple(AdditionalSource(name, "w", _Source("w").ports) for name in names)
    settings = SourceSettings(additional_sources=peers)
    if len(names) >= MAX_SOURCES or len({LEGACY_PROVIDER, *names}) != len(names) + 1:
        with pytest.raises(ValueError, match="distinct"):
            primary_scope(mock.Mock(), settings, "w1", lambda: False)
    else:
        scope = primary_scope(mock.Mock(), settings, "w1", lambda: False)
        assert scope.settings.additional_sources == peers, "Keep every valid peer."


@pytest.mark.asyncio
@given(
    st.lists(st.integers(min_value=0, max_value=4), min_size=1, max_size=MAX_SOURCES)
)
async def test_refresh_budget_makes_progress(stalls: list[int]) -> None:
    """Every ready worker completes despite interleaved catalogue suspensions."""
    slots = asyncio.Semaphore(MAX_REFRESHES)
    active = peak = 0
    completed: set[int] = set()

    async def run(index: int, pauses: int) -> None:
        """Exercise real refresh admission with a cooperative discovery port."""
        source = _Source(str(index))
        worker = mock.Mock(read_background=None)
        worker.ports = source.ports()
        worker.enrichment.enrichment_error = None
        scope = primary_scope(mock.Mock(), SourceSettings(), str(index), lambda: False)
        scope.refresh.slots = slots

        async def reconcile(_page: object, **_options: object) -> None:
            """Hold admission across a generated number of scheduling turns."""
            nonlocal active, peak
            active += 1
            peak = max(active, peak)
            for _ in range(pauses + 1):
                await asyncio.sleep(0)
            completed.add(index)
            active -= 1

        worker.reconcile = reconcile
        worker.scope = scope
        health = SourceHealth(state="connecting")
        await scope.refresh.run(
            lambda: refresh_catalogue(worker, None, health), blocked=False
        )

    async with asyncio.timeout(2), asyncio.TaskGroup() as group:
        for index, pauses in enumerate(stalls):
            group.create_task(run(index, pauses))
    assert peak == min(MAX_REFRESHES, len(stalls)), "Use only the available slots."
    assert completed == set(range(len(stalls))), "Every waiting source progresses."


@pytest.mark.asyncio
async def test_marker_failure_closes_store_before_releasing_lock(
    tmp_path: Path,
) -> None:
    """A failed marker publication leaves no unowned store or started worker."""
    with (
        mock.patch.object(cli, "Store", autospec=True) as factory,
        mock.patch.object(
            cli.workspace_state,
            "publish_workspace_config",
            side_effect=OSError("disk full"),
        ),
        mock.patch.object(cli, "Collector") as collector,
        pytest.raises(OSError, match="disk full"),
    ):
        await cli.collect_workspace(
            tmp_path, "selector", CollectorOptions(), workspace_id="w1"
        )
    factory.return_value.initialize.assert_awaited_once()
    factory.return_value.close.assert_awaited_once()
    collector.primary.assert_not_called()
    with cli.collector_lock(tmp_path):
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize("pending", [False, True])
async def test_attachment_failure_uses_injected_cancellation(
    tmp_path: Path, *, pending: bool
) -> None:
    """The same transport failure maps differently when teardown masks cancellation."""
    source = _Source("w1", unavailable=True)
    options = CollectorOptions(source_ports=source.ports())
    async with opened_store(tmp_path) as store:
        worker = Collector.primary(
            store, "local", options, cancellation_probe=lambda: pending
        )
        expected = asyncio.CancelledError if pending else ProtocolError
        with pytest.raises(expected) as caught:
            await worker._follow()
        if not pending:
            assert "Observer unavailable" in str(caught.value), (
                "Map the transport failure."
            )


@pytest.mark.asyncio
async def test_peer_validation_precedes_reservation(tmp_path: Path) -> None:
    """A foreign catalogue must never start the peer's identity transaction."""
    source = _Source("remote")
    journal = mock.Mock(reserve_catalogue_identities=mock.AsyncMock())
    options = CollectorOptions(source_ports=source.ports())
    scope = peer_scope(
        journal,
        AdditionalSource("peer", source.workspace, source.ports),
        primary_scope(mock.Mock(), SourceSettings(), "w1", lambda: False),
    )
    async with opened_store(tmp_path) as store:
        binding = CollectorBinding("remote", options, bind_observer(options, "remote"))
        worker = Collector(store, scope, binding)
        with pytest.raises(ProtocolError):
            await worker.reconcile(await _Source("foreign").discover())
    journal.reserve_catalogue_identities.assert_not_awaited()


@pytest.mark.parametrize("names", [("lody-default",), ("a", "a"), ("a", "b", "c", "d")])
def test_reject_competing_or_unbounded_observers(names: tuple[str, ...]) -> None:
    """Reserve a stream slot per instance and prevent competing generations."""
    sources = tuple(
        AdditionalSource(name, "remote", _Source("remote").ports) for name in names
    )
    with pytest.raises(ValueError, match="distinct"):
        Collector.primary(
            mock.Mock(),
            "workspace",
            options=CollectorOptions(
                supervision=SourceSupervision(additional_sources=sources)
            ),
        )


def _finite_scope(
    source: _Source, record: Observation | SourceDiagnostic
) -> tuple[SourceScope, mock.Mock]:
    """Finish the queued observer script after its final record.

    Returns
    -------
    tuple[SourceScope, mock.Mock]
        A primary scope and the lifecycle that records its committed events.
    """
    for item in (record, None):
        source.queue.put_nowait(item)
    lifecycle = mock.Mock(ingest=mock.AsyncMock(return_value=1))
    scope = primary_scope(lifecycle, SourceSettings(), source.workspace, lambda: False)
    return scope, lifecycle


@pytest.mark.asyncio
async def test_replayed_readiness_starts_one_owned_task_after_ingest() -> None:
    """Both records reach the journal but only the first can start a child."""
    source = _Source("w1")
    scope, lifecycle = _finite_scope(source, _event(source.workspace, 1))
    generation = ObserverGeneration(scope, 7, ObserverKind.INJECTED)
    children: list[asyncio.Task[None]] = []

    def start(health: SourceHealth) -> list[asyncio.Task[None]]:
        """Assert the first ready event has committed before starting work.

        Returns
        -------
        list of Task
            A child that must be reaped even if the stream exits immediately.
        """
        assert health.state == "catalogue_ready", (
            "Only committed readiness starts work."
        )
        lifecycle.ingest.assert_awaited_once()
        children.append(asyncio.create_task(asyncio.sleep(60)))
        return children

    with pytest.raises(ProtocolError, match="Observer exited"):
        await generation.follow(source.observe, start)
    assert lifecycle.ingest.await_count == 2, "Keep replay handling in the journal."
    assert len(children) == 1, "Start one set of tasks per generation."
    assert children[0].cancelled(), "Drain all children before reporting EOF."


@pytest.mark.asyncio
@pytest.mark.parametrize("limited", [False, True])
async def test_observer_pauses_before_recording(*, limited: bool) -> None:
    """Only typed refusals pause optional reads, before any health write."""
    source = _Source("w1")
    scope, _ = _finite_scope(
        source, SourceDiagnostic("diagnostic", is_rate_limited=limited)
    )
    order: list[str] = []
    generation = ObserverGeneration(
        scope, 7, ObserverKind.INJECTED, on_rate_limit=lambda: order.append("pause")
    )
    record = mock.AsyncMock(side_effect=lambda *_a, **_kw: order.append("record"))
    with (
        mock.patch.object(ObserverErrorRecorder, "record_summary", record),
        pytest.raises(ProtocolError, match="Observer exited"),
    ):
        await generation.follow(source.observe, lambda _: [])
    expected = ["pause", "record"] if limited else ["record"]
    assert order == expected, "A slow diagnostic must not postpone a pause."
