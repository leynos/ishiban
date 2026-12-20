"""Exercise source admission before any provider can perform work."""

import asyncio
import typing as typ
from unittest import mock

import cyclopts
import pytest
from hypothesis import given
from hypothesis import strategies as st
from test_source_supervision import _Source

from ishiban import cli
from ishiban.collector_retry import SourceHealth
from ishiban.collector_wiring import CollectorOptions
from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.source_supervision import (
    MAX_REFRESHES,
    MAX_SOURCES,
    AdditionalSource,
    SourceScope,
)
from ishiban.source_workers import reconcile_catalogue

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
async def test_corrupt_marker_prevents_peer_startup(tmp_path: Path) -> None:
    """An invalid marker must retain the actionable single-source diagnostic."""
    marker = tmp_path / "workspace.json"
    marker.write_bytes(b"{")
    options = CollectorOptions(
        additional_sources=(AdditionalSource("local", "peer", _Source("peer").ports),)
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
    options = CollectorOptions(additional_sources=peers)
    if len(names) >= MAX_SOURCES or len({LEGACY_PROVIDER, *names}) != len(names) + 1:
        with pytest.raises(ValueError, match="distinct"):
            SourceScope(mock.Mock(), options, "w1")
    else:
        scope = SourceScope(mock.Mock(), options, "w1")
        assert scope.options.additional_sources == peers, "Keep every valid peer."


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
        scope = SourceScope(
            mock.Mock(),
            CollectorOptions(),
            workspace_id=str(index),
            refresh_slots=slots,
        )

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
            lambda: reconcile_catalogue(worker, None, health), blocked=False
        )

    async with asyncio.timeout(2), asyncio.TaskGroup() as group:
        for index, pauses in enumerate(stalls):
            group.create_task(run(index, pauses))
    assert peak == min(MAX_REFRESHES, len(stalls)), "Use only the available slots."
    assert completed == set(range(len(stalls))), "Every waiting source progresses."
