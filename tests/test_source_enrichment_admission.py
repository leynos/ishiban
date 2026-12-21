"""Prove worker selection and disabled-source fences with peer-owned rows."""

import dataclasses as dc
import typing as typ
from unittest import mock

import pytest
from storage_support import opened_store
from test_enrichment_selection import _store
from test_session_reads import _remote
from test_source_replay import _snapshot
from test_source_supervision import _Source

from ishiban.activity_enrichment import CollectorEnricher
from ishiban.collector import Collector
from ishiban.collector_wiring import CollectorOptions
from ishiban.enrichment_candidates import MAX_UNKNOWN_ACTIVITY_PROBES
from ishiban.enrichment_readers import InjectedReaderPorts
from ishiban.enrichment_selection import EnrichmentCandidatePager
from ishiban.session_reads import ReadCapabilities, SessionReads
from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.source_supervision import AdditionalSource, SourceSupervision
from ishiban.storage.enrichment_commit import EnrichmentDeclined, enrichment_refusal
from ishiban.storage.models import source_generations
from ishiban.storage.projection_evidence import ENRICHMENT_FENCE_KEY

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
async def test_peer_page_filters_before_priority_and_rotation() -> None:
    """A full page of earlier foreign IDs cannot starve eligible peer work."""
    size = MAX_UNKNOWN_ACTIVITY_PROBES
    rows: list[dict[str, object]] = [
        {"sessionId": f"a-{i}", "state": "unknown", "providerInstance": "foreign"}
        for i in range(size)
    ]
    rows.extend([
        {"sessionId": "a-legacy", "state": "unknown"},
        {"sessionId": "a-malformed", "state": "unknown", "providerInstance": 42},
    ])
    rows.extend(
        {
            "sessionId": f"peer-{i:03}",
            "state": "unknown",
            "providerInstance": "peer",
            "lastActivityEventId": i,
            ENRICHMENT_FENCE_KEY: size + i,
        }
        for i in range(size + 1)
    )
    store = _store(rows)
    priority = f"peer-{size:03}"

    def restore(eligible: list[dict[str, object]]) -> list[dict[str, object]]:
        """Make the final eligible row active to move it ahead of the first page.

        Returns
        -------
        list of dict
            The sidecar includes running evidence for the last peer only.
        """
        assert [row["sessionId"] for row in eligible] == [
            f"peer-{i:03}" for i in range(size + 1)
        ], "Only this worker's eligible rows may enter sidecar prioritization."
        return [
            {**row, "state": "running"} if row["sessionId"] == priority else row
            for row in eligible
        ]

    store.restore_activity = mock.AsyncMock(side_effect=restore)
    pager = EnrichmentCandidatePager(store, frozenset({"peer"}))
    page = await pager.page([])
    assert [
        (
            item.session_id,
            item.expected_activity_event_id,
            item.expected_enrichment_fence_id,
        )
        for item in page.activity_candidates
    ] == [(f"peer-{i:03}", i, size + i) for i in [size, *range(size - 1)]], (
        "Fill the page after owner filtering and keep each projection's own fences."
    )
    next_page = await pager.page([], activity_start=page.next_activity_offset)
    assert next_page.activity_candidates[0].session_id == f"peer-{size - 1:03}", (
        "The next page must begin with the displaced eligible row."
    )


@pytest.mark.asyncio
async def test_peer_only_enricher_skips_legacy_and_unsupported_activity() -> None:
    """Only a configured peer with an activity port can enter this worker's page."""
    store = _store([
        {"sessionId": "old", "state": "unknown"},
        {"sessionId": "remote", "state": "unknown", "providerInstance": "peer"},
        {"sessionId": "other", "state": "unknown", "providerInstance": "show-only"},
    ])
    activity = ReadCapabilities(activity=mock.AsyncMock())
    reads = SessionReads(
        mock.Mock(),
        {
            (LEGACY_PROVIDER, "local"): activity,
            ("peer", "remote"): activity,
            ("show-only", "remote"): ReadCapabilities(recency=mock.AsyncMock()),
        },
    )
    enricher = CollectorEnricher(
        store, "local", owner_reads=reads, has_legacy_activity=False
    )
    page = await enricher._selector.page([])
    assert [item.session_id for item in page.activity_candidates] == ["remote"], (
        "The legacy switch wins. Recency grants no activity."
    )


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
    legacy = mock.AsyncMock(return_value=None)
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await store.ingest(_snapshot(1), generation)
        worker = Collector.primary(store, "selector", options=options)
        probes = InjectedReaderPorts(legacy, mock.AsyncMock())
        await worker.activity_enrichment.enrich_once(generation, readers=probes)
        if injected:
            legacy.assert_not_awaited()
        else:
            legacy.assert_awaited_once_with("s1", mock.ANY, mock.ANY)
