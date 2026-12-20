"""Exercise peer sweep admission and generation pinning through a real journal."""

import typing as typ

import msgspec
import pytest
from storage_support import opened_store
from test_collector_enrichment import _catalogue_entry
from test_peer_native_status import _NATIVE, _publish
from test_source_replay import _snapshot

from ishiban.domain import NativeUpdate
from ishiban.provider_sweep import provider_sweep
from ishiban.session_reads import ReadCapabilities, SessionReads
from ishiban.session_registry import LEGACY_PROVIDER, ExternalSessionRef
from ishiban.storage.projection_evidence import execution_basis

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
            store,
            {
                (LEGACY_PROVIDER, "w1"): ReadCapabilities(),
                ("peer", "remote"): ReadCapabilities(),
            },
        )
        assert await provider_sweep(reads, "missing") is None, "Require a binding."
        assert await provider_sweep(reads, "s1") is None, "Exclude primary sessions."
        assert await provider_sweep(reads, public) is None, "Require a generation."
        await store.journal("peer", upstream_workspace="remote").begin_generation()
        assert await provider_sweep(reads, public) is None, "Require a projection."
        await _publish(store, [])
        assert await provider_sweep(None, public) is None, "Respect disabled reads."
        wrong = SessionReads(store, {("peer", "other"): ReadCapabilities()})
        assert await provider_sweep(wrong, public) is None, "Match the workspace."


@pytest.mark.asyncio
async def test_sweep_pins_session_and_generation_at_admission(tmp_path: Path) -> None:
    """A reconnect invalidates a captured publication even with identical metadata."""
    async with opened_store(tmp_path) as store:
        public = await _publish(store, ["schedule"])
        reads = SessionReads(store, {("peer", "remote"): ReadCapabilities()})
        scope = await provider_sweep(reads, public)
        assert scope is not None, "Admit a configured live peer."
        assert scope.reads.generation == scope.generation > reads.generation, (
            "Pin the source generation without changing the shared readers."
        )
        basis = execution_basis(scope.projection)
        foreign = NativeUpdate(_catalogue_entry("other"), basis)
        assert await scope.persist_background(foreign) is False, "Reject a foreign ID."
        entry = msgspec.structs.replace(
            _catalogue_entry(public),
            background_task_sources=[_NATIVE],
            has_background_task=True,
        )
        update = NativeUpdate(entry, basis)
        await scope.journal.begin_generation()
        before = await store.snapshot()
        assert await scope.persist_background(update) is False, "Reject late probes."
        assert await store.snapshot() == before, "Do not journal rejected work."
        fresh = await provider_sweep(reads, public)
        assert fresh is not None, "Rebind after reconnection."
        assert fresh.generation > scope.generation, "Capture the newer generation."
        result = await fresh.persist_background(update)
        assert result, "A fresh generation can publish."
        assert result.changed, "The native badge changed."
        assert result.entry.background_task_sources == ["schedule", _NATIVE], (
            "Merge with the current catalogue."
        )
