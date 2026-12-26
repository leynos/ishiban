"""Prove worker selection and disabled-source fences with peer-owned rows."""

import dataclasses as dc
import typing as typ
from unittest import mock

import pytest
from storage_support import opened_store
from test_session_reads import _remote
from test_source_replay import _snapshot
from test_source_supervision import _Source

from ishiban.collector import Collector
from ishiban.collector_wiring import CollectorOptions
from ishiban.quiet_queue import PollKind
from ishiban.session_reads import ReadCapabilities
from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.source_supervision import AdditionalSource, SourceSupervision
from ishiban.storage.enrichment_commit import EnrichmentDeclined, enrichment_refusal
from ishiban.storage.models import source_generations

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
async def test_disabling_peer_blocks_same_generation_commit_and_overlay(
    tmp_path: Path,
) -> None:
    """Hold the generation constant to distinguish disablement from supersession."""
    async with opened_store(tmp_path) as store:
        session_id = await _remote(store, "peer")
        journal = store.journal("peer", upstream_workspace="remote")
        generation = await journal.begin_generation()
        scope = dc.replace(store.enrichment, provider_instance="peer")
        row = await store.session_projection(session_id)
        assert row is not None, "Seed a peer session."
        assert row["state"] == "unknown", "Start with unresolved activity."
        await store.remember_activity({
            **row,
            "state": "running",
            "_sourceGeneration": generation,
        })
        active = await store.restore_activity([row])
        assert active[0]["state"] == "running", "An enabled owner admits its overlay."
        async with scope.transaction() as connection:
            assert (
                await enrichment_refusal(connection, scope, generation, session_id)
                is None
            ), "Begin with a writable peer generation."
            await connection.execute(
                source_generations
                .update()
                .where(source_generations.c.provider_instance == "peer")
                .values(state="disabled")
            )
            refusal = await enrichment_refusal(
                connection, scope, generation, session_id
            )
        assert refusal == EnrichmentDeclined("superseded_generation"), (
            "A disabled source cannot write even with a matching generation."
        )
        assert await store.restore_activity([row]) == [row], (
            "Disablement must also suppress the previously valid sidecar evidence."
        )


def test_sweep_readers_leave_independent_observers_their_own_work() -> None:
    """The primary retains its readers while a supervised peer owns its probes."""
    primary = ReadCapabilities(activity=mock.AsyncMock())
    peer = ReadCapabilities(background=mock.AsyncMock())
    options = CollectorOptions(
        supervision=SourceSupervision(
            additional_sources=(AdditionalSource("peer", "remote", mock.Mock()),)
        ),
        provider_readers={
            (LEGACY_PROVIDER, "local"): primary,
            ("peer", "remote"): peer,
        },
    )
    assert options.sweep_readers == {(LEGACY_PROVIDER, "local"): primary}, (
        "The primary sweep must not run independently supervised probes."
    )
    assert options.provider_readers["peer", "remote"] is peer, (
        "Filtering must leave the peer reader available to its own worker."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("injected", [True, False])
async def test_injected_collector_excludes_legacy_activity(
    tmp_path: Path, *, injected: bool
) -> None:
    """Only the default source may probe retained unknown legacy activity."""
    options = CollectorOptions(
        github=False, source_ports=_Source("w1").ports() if injected else None
    )
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await store.ingest(_snapshot(1), generation)
        worker = Collector.primary(store, "selector", options=options)
        scan = await worker.polls.scan(generation)
    assert [session.kind for session in scan.sessions] == [
        None if injected else PollKind.ACTIVITY
    ], "Only the default source may schedule a legacy activity read."
