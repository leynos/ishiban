"""Verify collector-owned unknown-activity and family-recency enrichment."""

import asyncio
import json
import typing as typ
from unittest import mock

import pytest
from falcon import testing
from storage_support import as_snapshot, opened_store

from ishiban.activity_enrichment import CollectorEnricher, EnrichmentCounts
from ishiban.api import create_app
from ishiban.collector import Collector
from ishiban.collector_wiring import CollectorOptions
from ishiban.domain import CatalogueEntry, Envelope, ObservedSession, Turn
from ishiban.enrichment_readers import InjectedReaderPorts
from ishiban.observation import DiscoveredSession, SessionStatus
from ishiban.session_show import SessionShowMetadata
from ishiban.session_status import IdleStatusOutcome

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ishiban import enrichment_readers, session_show, storage


def _catalogue_entry(
    session_id: str, *, parent_session_id: str | None = None
) -> CatalogueEntry:
    """Build one minimal catalogue entry for collector enrichment tests.

    Returns
    -------
    CatalogueEntry
        Catalogue metadata for ``session_id``.
    """
    return CatalogueEntry(
        session_id=session_id,
        machine_id="m1",
        title=f"Session {session_id}",
        archived=False,
        repo_full_name="leynos/ishiban",
        branch_name="main",
        pull_requests=[],
        stage="planning",
        stage_reason="No PR.",
        parent_session_id=parent_session_id,
        created_at="2026-11-01T10:00:00Z",
    )


def _metadata_envelope(session_id: str, sequence: int) -> Envelope:
    """Build one metadata-only unknown observation envelope.

    Returns
    -------
    Envelope
        Version-1 metadata snapshot leaving runtime state ``unknown``.
    """
    return Envelope(
        version=1,
        stream_id="live-stream",
        sequence=sequence,
        observed_at=1_762_900_000_000 + sequence,
        workspace_id="w1",
        type="snapshot",
        session_id=session_id,
        session=ObservedSession(
            session_id=session_id,
            machine_id="m1",
            title=f"Session {session_id}",
            state="unknown",
            source="metadata",
            freshness="synced",
        ),
    )


def _child_turn_reader(turn_id: str) -> mock.AsyncMock:
    """Return an async reader resolving only the child with one supplied turn.

    Returns
    -------
    mock.AsyncMock
        Activity reader for a single child turn.
    """

    def read_child(
        session_id: str, _basis: int, _evidence: int | None
    ) -> ObservedSession | None:
        """Return the child's fresh turn, or none for other sessions.

        Returns
        -------
        ObservedSession or None
            Child execution evidence when the identity matches.
        """
        if session_id != "child":
            return None
        return ObservedSession(
            session_id="child",
            state="idle",
            source="persisted",
            freshness="synced",
            latest_turn=Turn(turn_id, "completed"),
        )

    return mock.AsyncMock(side_effect=read_child)


async def _seed_family_and_solo(store: storage.Store) -> tuple[int, int]:
    """Seed one two-tab family and one singleton session in metadata-unknown state.

    Returns
    -------
    tuple[int, int]
        Active collector generation and journal cursor prior to enrichment.
    """
    generation = await store.begin_generation()
    await store.ingest(_metadata_envelope("root", 1), generation)
    await store.ingest(_metadata_envelope("child", 2), generation)
    await store.ingest(_metadata_envelope("solo", 3), generation)
    await store.catalogue(_catalogue_entry("root"), generation)
    await store.catalogue(
        _catalogue_entry("child", parent_session_id="root"), generation
    )
    await store.catalogue(_catalogue_entry("solo"), generation)
    return generation, await store.current_cursor()


def _fake_readers(
    show_calls: list[str],
) -> tuple[enrichment_readers.ActivityReader, enrichment_readers.ShowReader]:
    """Construct stub activity and session-show readers for collector enrichment.

    Returns
    -------
    tuple
        Stub ``(read_activity, read_show)`` async callables.
    """

    async def read_activity(
        session_id: str, _rev: int, _evidence: int | None
    ) -> ObservedSession | None:
        """Return persisted idle activity for every requested unknown session.

        Returns
        -------
        ObservedSession or None
            Persisted idle observation with a completed latest turn.
        """
        await asyncio.sleep(0)
        return ObservedSession(
            session_id=session_id,
            machine_id="m1",
            title=f"Session {session_id}",
            state="idle",
            source="persisted",
            freshness="synced",
            latest_turn=Turn(user_turn_id=f"turn-{session_id}", state="completed"),
        )

    async def read_show(
        session_id: str, _rev: int, _evidence: session_show.ShowReadEvidence
    ) -> SessionShowMetadata | None:
        """Return explicit history for child and confirmed empty history for root.

        Returns
        -------
        SessionShowMetadata or None
            Verified session-show metadata with ``latest_history_at``.
        """
        await asyncio.sleep(0)
        show_calls.append(session_id)
        latest = "2026-11-08T16:26:01.199Z" if session_id == "child" else None
        return SessionShowMetadata(
            session_id=session_id,
            agent_type="codex",
            agent_config_id="cfg",
            latest_history_at=latest,
        )

    return read_activity, read_show


def _assert_enriched_projections(snapshot: dict[str, object]) -> None:
    """Assert expected quiet activity and family-recency fields on a snapshot."""
    sessions = as_snapshot(snapshot)["sessions"]
    by_id = {row["sessionId"]: row for row in sessions}
    assert by_id["child"]["state"] == "idle", "Enriched activity must persist."
    assert by_id["child"]["activitySource"] == "collector", (
        "Unknown-activity backfill must carry quiet activitySource provenance."
    )
    assert by_id["child"]["latestHistoryAt"] == "2026-11-08T16:26:01.199Z", (
        "Persisted latestHistoryAt must appear on the projection."
    )
    assert by_id["root"]["latestHistoryAt"] is None, (
        "Confirmed empty history must remain None."
    )
    assert by_id["root"]["recencyChecked"] is True, (
        "Confirmed empty history must mark recencyChecked=True."
    )
    assert by_id["solo"]["recencyChecked"] is False, (
        "Unprobed singletons retain recencyChecked=False."
    )


async def _run_enrichment_sweep(
    store: storage.Store, generation: int, show_calls: list[str]
) -> tuple[CollectorEnricher, EnrichmentCounts]:
    """Run one deterministic enrichment sweep across the seeded family and solo.

    Returns
    -------
    tuple[CollectorEnricher, EnrichmentCounts]
        The primed enricher and counts committed during the first sweep.
    """
    enricher = CollectorEnricher(store, "leynos", clock_ms=lambda: 1_762_900_999_000)
    enricher.replace_catalogue([
        DiscoveredSession(id="root", last_message_at=1_000),
        DiscoveredSession(id="child", parent_session_id="root", last_message_at=2_000),
        DiscoveredSession(id="solo", last_message_at=3_000),
    ])
    read_activity, read_show = _fake_readers(show_calls)
    counts = await enricher.enrich_once(
        generation, readers=InjectedReaderPorts(read_activity, read_show)
    )
    return enricher, counts


@pytest.mark.asyncio
async def test_collector_shares_single_lody_semaphore_across_sweepers(
    tmp_path: Path,
) -> None:
    """Collector wires one shared semaphore into every Lody enrichment sweeper."""
    async with opened_store(tmp_path) as store:
        collector = Collector.primary(store, "leynos", CollectorOptions(github=False))
        semaphore = collector.lody_semaphore
        assert isinstance(semaphore, asyncio.Semaphore), (
            "Collector must own a shared asyncio.Semaphore."
        )
        assert collector.live_background.semaphore is semaphore, (
            "LiveBackgroundSweeper must share the collector Lody semaphore."
        )
        assert collector.stale_active.semaphore is semaphore, (
            "StaleActiveReconciler must share the collector Lody semaphore."
        )
        assert collector.activity_enrichment.semaphore is semaphore, (
            "CollectorEnricher must share the collector Lody semaphore."
        )


@pytest.mark.asyncio
async def test_enricher_commits_quiet_activity_and_family_recency(
    tmp_path: Path,
) -> None:
    """Enricher backfills unknown activity quietly and probes multi-session recency."""
    async with opened_store(tmp_path) as store:
        generation, cursor_before = await _seed_family_and_solo(store)
        show_calls: list[str] = []
        enricher, first = await _run_enrichment_sweep(store, generation, show_calls)
        read_activity, read_show = _fake_readers(show_calls)
        second = await enricher.enrich_once(
            generation, readers=InjectedReaderPorts(read_activity, read_show)
        )
        assert (first.activity_enriched, first.recency_enriched) == (3, 2), (
            "All three unknown sessions and two family members must enrich once."
        )
        assert (second.activity_enriched, second.recency_enriched) == (0, 0), (
            "Resolved sessions and checked family members must not re-probe."
        )
        assert sorted(show_calls) == ["child", "root"], (
            "Single-session task 'solo' must never incur a session show call."
        )
        _assert_enriched_projections(await store.snapshot())
        enrich_events = [
            row
            for row in await store.events(after=cursor_before)
            if row["source"] == "lody.enrich"
        ]
        assert len(enrich_events) == 5, (
            "Three activity backfills and two recency updates must stream via events."
        )


@pytest.mark.asyncio
async def test_live_observer_clears_lazy_provenance_and_snapshot_exposes_recency(
    tmp_path: Path,
) -> None:
    """Real live updates clear quiet provenance and snapshots expose recency."""
    async with opened_store(tmp_path) as store:
        generation, _ = await _seed_family_and_solo(store)
        await _run_enrichment_sweep(store, generation, [])

        live_envelope = Envelope(
            version=1,
            stream_id="live-stream",
            sequence=99,
            observed_at=1_762_901_500_000,
            workspace_id="w1",
            type="session.changed",
            session_id="child",
            session=ObservedSession(
                session_id="child",
                machine_id="m1",
                title="Session child",
                state="running",
                source="persisted",
                freshness="synced",
            ),
        )
        await store.ingest(live_envelope, generation)

        async with testing.ASGIConductor(create_app(store)) as conductor:
            snap_resp = await conductor.simulate_get("/api/v1/snapshot")
            assert snap_resp.status_code == 200, "Snapshot route must succeed."
            snap_body = json.loads(snap_resp.content)
            snap_by_id = {row["sessionId"]: row for row in snap_body["sessions"]}
            assert snap_by_id["child"].get("activitySource") is None, (
                "A real live observer update must clear activitySource so tiles pulse."
            )
            assert snap_by_id["root"]["recencyChecked"] is True, (
                "Public snapshot must expose recencyChecked."
            )
            assert snap_by_id["child"]["latestHistoryAt"] == (
                "2026-11-08T16:26:01.199Z"
            ), "Public snapshot must expose persisted latestHistoryAt."


@pytest.mark.asyncio
async def test_enricher_clears_sidecar_running_orphaned_turn_when_status_is_idle(
    tmp_path: Path,
) -> None:
    """Orphaned running turns contradicted by idle status resolve to idle quietly."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await store.ingest(_metadata_envelope("orphaned", 1), generation)
        await store.catalogue(_catalogue_entry("orphaned"), generation)
        base = await store.session_projection("orphaned")
        assert base is not None, "Seeded session projection must exist."
        await store.remember_activity({
            **base,
            "state": "running",
            "source": "persisted",
            "freshness": "synced",
            "latestTurn": {"userTurnId": "t1", "state": "running"},
            "activeTurns": [{"userTurnId": "t1", "state": "running"}],
        })

        enricher = CollectorEnricher(store, "leynos", clock_ms=lambda: 1_000)
        enricher.replace_catalogue([
            DiscoveredSession(
                id="orphaned",
                last_message_at=1_000,
                status=SessionStatus(type="idle"),
            )
        ])

        async def read_orphaned(
            session_id: str, _rev: int, _evidence: int | None
        ) -> ObservedSession | None:
            """Return an orphaned running observation contradicted by session status.

            Returns
            -------
            ObservedSession or None
                Persisted observation carrying an unclosed running turn.
            """
            await asyncio.sleep(0)
            return ObservedSession(
                session_id=session_id,
                machine_id="m1",
                title="Orphaned",
                state="running",
                source="persisted",
                freshness="synced",
                latest_turn=Turn(user_turn_id="t1", state="running"),
                active_turns=[Turn(user_turn_id="t1", state="running")],
            )

        idle_status = mock.AsyncMock(return_value=IdleStatusOutcome(is_idle=True))
        counts = await enricher.enrich_once(
            generation,
            readers=InjectedReaderPorts(
                read_orphaned, _fake_readers([])[1], idle_status=idle_status
            ),
        )
        assert counts.activity_enriched == 1, (
            "Orphaned running session confirmed idle must be enriched quietly."
        )
        snapshot = as_snapshot(await store.activity_snapshot())
        session = snapshot["sessions"][0]
        assert session["state"] == "idle", (
            "Journal idle enrichment must supersede the stale running sidecar."
        )
        assert session["activeTurns"] == [], "Orphaned active turns must be cleared."
        assert session["activitySource"] == "collector", (
            "Quiet enrichment provenance must be preserved."
        )
