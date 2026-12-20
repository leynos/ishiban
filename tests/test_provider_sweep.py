"""Exercise peer sweep admission and generation pinning through a real journal."""

import typing as typ
from unittest import mock

import msgspec
import pytest
from read_count_assertions import counted_reads
from storage_support import opened_store
from test_collector_enrichment import _catalogue_entry
from test_peer_native_status import _NATIVE, _publish
from test_source_replay import _snapshot

from ishiban.domain import NativeUpdate
from ishiban.provider_sweep import provider_sweep
from ishiban.session_read_diagnostics import READ_EVENTS
from ishiban.session_read_ports import SessionQueries
from ishiban.session_reads import ReadCapabilities, ReadStatus, SessionReads
from ishiban.session_registry import LEGACY_PROVIDER, ExternalSessionRef
from ishiban.storage.session_queries import (
    native_publisher,
    session_projection,
    session_queries,
)

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
async def test_sweep_requires_a_configured_live_peer(tmp_path: Path) -> None:
    """Neither an incomplete binding nor the primary source can supply a peer."""
    async with opened_store(tmp_path) as store:
        await store.ingest(_snapshot(1), await store.begin_generation())
        peer = ExternalSessionRef("peer", "remote", "s1")
        public = (await store.registry.bind(peer)).session_id
        reads = SessionReads(
            session_queries(store),
            {
                (LEGACY_PROVIDER, "w1"): ReadCapabilities(),
                ("peer", "remote"): ReadCapabilities(),
            },
            events=READ_EVENTS,
        )
        assert await provider_sweep(reads, "missing") is None, "Require a binding."
        assert await provider_sweep(reads, "s1") is None, "Exclude primary sessions."
        with counted_reads("provider_sweep.missing_generation"):
            assert await provider_sweep(reads, public) is None, "Require a generation."
        await store.journal("peer", upstream_workspace="remote").begin_generation()
        assert await provider_sweep(reads, public) is None, "Require a projection."
        await _publish(store, [])
        assert await provider_sweep(None, public) is None, "Respect disabled reads."
        wrong = SessionReads(
            session_queries(store),
            {("peer", "other"): ReadCapabilities()},
            events=READ_EVENTS,
        )
        with counted_reads("provider_sweep.provider_unavailable"):
            assert await provider_sweep(wrong, public) is None, "Match the workspace."


@pytest.mark.asyncio
async def test_sweep_pins_session_and_generation_at_admission(tmp_path: Path) -> None:
    """A reconnect invalidates a captured publication even with identical metadata."""
    async with opened_store(tmp_path) as store:
        public = await _publish(store, ["schedule"])
        reads = SessionReads(
            session_queries(store), {("peer", "remote"): ReadCapabilities()}
        )
        scope = await provider_sweep(reads, public)
        assert scope is not None, "Admit a configured live peer."
        assert scope.reads.generation == scope.generation, "Pin the source generation."
        assert reads.generation is None, "Leave the shared reader unpinned."
        publish = native_publisher(store)
        basis = scope.projection.basis
        assert (
            await scope.persist_background(
                NativeUpdate(_catalogue_entry("other"), basis), publish=publish
            )
            is False
        ), "Reject a foreign ID."
        entry = msgspec.structs.replace(
            _catalogue_entry(public),
            background_task_sources=[_NATIVE],
            has_background_task=True,
        )
        update = NativeUpdate(entry, basis)
        await store.journal("peer", upstream_workspace="remote").begin_generation()
        before = await store.snapshot()
        assert await scope.persist_background(update, publish=publish) is False, (
            "Reject late probes."
        )
        assert await store.snapshot() == before, "Do not journal rejected work."
        fresh = await provider_sweep(reads, public)
        assert fresh is not None, "Rebind after reconnection."
        assert fresh.generation > scope.generation, "Capture the newer generation."
        result = await fresh.persist_background(update, publish=publish)
        assert result, "A fresh generation can publish."
        assert result.changed, "The native badge changed."
        assert result.entry.background_task_sources == ["schedule", _NATIVE], (
            "Merge with the current catalogue."
        )


@pytest.mark.asyncio
async def test_query_only_sweep_pins_even_zero_generation() -> None:
    """An explicit zero generation stays pinned through a read without a store."""
    owner = ExternalSessionRef("peer", "remote", "external")
    row: dict[str, object] = {"sessionId": "public"}
    generation = mock.AsyncMock(side_effect=[0, 1, 1])
    queries = SessionQueries(
        workspace_id="local",
        owner=mock.AsyncMock(return_value=owner),
        generation=generation,
        projection=mock.AsyncMock(return_value=session_projection(row)),
        sweep_entries=mock.AsyncMock(),
    )
    reader = mock.AsyncMock(return_value=True)
    reads = SessionReads(
        queries, {("peer", "remote"): ReadCapabilities(background=reader)}
    )
    scope = await provider_sweep(reads, "public")
    assert scope is not None, "Admit an explicit zero generation."
    assert scope.owner == owner, "Capture the selected owner."
    result = await scope.reads.lookup(
        "public", scope.projection, lambda ports: ports.background, show=False
    )
    assert result.status == ReadStatus.STALE, "Reject the superseded generation."
    reader.assert_awaited_once_with("external", 0)
    assert generation.await_count == 2, (
        "Check once at admission and once after reading."
    )


@pytest.mark.asyncio
async def test_uninstrumented_owner_reads_are_quiet(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Typed reasons survive without configuring a logger or a reporter."""
    async with opened_store(tmp_path) as store:
        public = await _publish(store, [])
        caplog.clear()
        reader = mock.AsyncMock(side_effect=OSError("private data"))
        reads = SessionReads(
            session_queries(store),
            {("peer", "remote"): ReadCapabilities(background=reader)},
        )
        with caplog.at_level("DEBUG", logger="ishiban.session_reads"):
            scope = await provider_sweep(reads, public)
            assert scope is not None, "Admit the configured peer."
            unsupported = await reads.activity_result(public, scope.projection)
            failure = await reads.lookup(
                public, scope.projection, lambda ports: ports.background, show=False
            )
    assert not caplog.records, "Leave diagnostics to the composition boundary."
    assert unsupported.reason == "unsupported", "Preserve the skipped capability."
    assert failure.failure_category == "cli", "Preserve the failure for the caller."
