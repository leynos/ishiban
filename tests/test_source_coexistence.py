"""Exercise asymmetric source lifetimes through the real collector and journal.

The polling scenario drives the catalogue half of draft #130 without importing
its CLI. The native sweep scenario deliberately diverges the two generations.
"""

import asyncio
import dataclasses as dc
import functools
import typing as typ
from unittest import mock

import pytest
from storage_support import opened_store
from test_peer_native_status import _assert_sources, _sweep
from test_source_read_lifecycle import _refuse
from test_source_supervision import (
    _assert_distinct_families,
    _event,
    _Pacing,
    _Source,
    _wait,
)

from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_health import ReconciliationOutcome, SourceHealth
from ishiban.session_reads import ReadCapabilities
from ishiban.session_registry import ExternalSessionRef
from ishiban.source_supervision import AdditionalSource, SourceSupervision
from ishiban.source_workers import build_worker, refresh_catalogue
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ishiban.observation import CataloguePage


class _PollingSource(_Source):
    """Expose a visible metadata change on the next controlled poll."""

    title = "First poll"

    async def discover(self) -> CataloguePage:
        """Return one hosted child under the same raw ID as the peer.

        Returns
        -------
        CataloguePage
            For example, a new title can arrive while the peer is offline.
        """
        page = await super().discover()
        child = dc.replace(page.sessions[0], title=self.title)
        return dc.replace(page, sessions=[child])


async def _poll(primary: Collector) -> None:
    """Run one explicit catalogue tick without promoting a stream to following."""
    operation = functools.partial(refresh_catalogue, primary, None, SourceHealth())
    outcome = await primary.scope.refresh.run(operation, blocked=False)
    assert outcome is ReconciliationOutcome.COMPLETE, (
        "A healthy poll must reconcile its complete page."
    )


async def _exercise_peer_outage(
    primary: Collector,
    hosted: _PollingSource,
    local: _Source,
    pacing: _Pacing,
) -> None:
    """Commit a hosted update between the peer refusal and checkpoint resume."""
    store = primary.store
    await _poll(primary)
    await _wait(store, "disconnected", "following")
    await _assert_distinct_families(store)
    local.queue.put_nowait(_event("remote", 2))
    await local.accepted.wait()
    _refuse(local)
    health = await _wait(store, "disconnected", "disconnected")
    assert "refused" in str(health["lastError"]), "Retain the peer refusal."
    hosted.title = "During refusal"
    await _poll(primary)
    row = await store.session_projection("child")
    assert row, "Retain the hosted child."
    assert row["title"] == hosted.title, "Commit the next hosted poll."
    await _assert_distinct_families(store)
    assert local.attempts == 1, "Polling must not reattach the refused stream."
    refused_generation = health["generation"]
    pacing.reconnect.set()
    health = await _wait(store, "disconnected", "following")
    assert health["generation"] != refused_generation, "Fence the refused generation."
    assert local.positions == [None, 2], "Resume the committed peer cursor."
    assert hosted.attempts == 0, "An explicit poll must never open a stream."
    health = typ.cast("dict[str, object]", (await store.snapshot())["collector"])
    assert health["lastError"] == "Polling", "Keep polling distinct from refusal."
    assert health["generation"] == primary.generation, (
        "Keep the primary generation across peer recovery."
    )


@pytest.mark.asyncio
async def test_polling_primary_progresses_while_peer_backs_off(tmp_path: Path) -> None:
    """Explicit polling continues while only the refused peer waits for recovery."""
    before = asyncio.all_tasks()
    hosted, local, pacing = _PollingSource("w1"), _Source("remote"), _Pacing()
    source = AdditionalSource("local", local.workspace, local.ports)
    options = CollectorOptions(
        github=False,
        source_ports=hosted.ports(),
        sleep=pacing.sleep,
        supervision=SourceSupervision(additional_sources=(source,)),
    )
    async with opened_store(tmp_path) as store, asyncio.timeout(10):
        primary = Collector.primary(store, "selector", options)
        primary.generation = await store.begin_generation()
        await store.health("disconnected", primary.generation, "Polling")
        task = asyncio.create_task(build_worker(primary, source).run_source(None))
        try:
            await _exercise_peer_outage(primary, hosted, local, pacing)
        finally:
            await cancel_and_reap([task])
    assert local.closed == 2, "Reap both peer attachments."
    assert not asyncio.all_tasks() - before, "Drain all worker tasks."


@pytest.mark.asyncio
async def test_independent_peer_sweep_uses_peer_generation(tmp_path: Path) -> None:
    """A peer at generation two must not publish through the primary at one."""
    local = _Source("remote")
    source = AdditionalSource("local", local.workspace, local.ports)
    probe = mock.AsyncMock(return_value=True)
    options = CollectorOptions(
        github=False,
        supervision=SourceSupervision(additional_sources=(source,)),
        provider_readers={
            ("local", local.workspace): ReadCapabilities(background=probe)
        },
    )
    async with opened_store(tmp_path) as store:
        primary = Collector.primary(store, "selector", options)
        primary.generation = await store.begin_generation()
        worker = build_worker(primary, source)
        await worker.scope.lifecycle.begin_generation()
        worker.generation = await worker.scope.lifecycle.begin_generation()
        assert worker.generation != primary.generation, "Exercise different fences."
        page = await local.discover()
        child = dc.replace(page.sessions[0], last_message_at=2_000_000_000_000)
        await worker.reconcile(dc.replace(page, sessions=[child]))
        owner = ExternalSessionRef("local", local.workspace, child.id)
        public = await store.registry.bind(owner)
        assert await _sweep(worker) == 1, "Publish exactly one peer-native change."
        probe.assert_awaited_once_with(child.id, mock.ANY)
        await _assert_sources(store, public.session_id, ["native_background"])
