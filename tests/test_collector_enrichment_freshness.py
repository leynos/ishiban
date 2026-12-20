"""Regressions for quiet enrichment's evidence and recency freshness fences."""

import typing as typ
from unittest import mock

import pytest
import test_collector_enrichment as support
import test_collector_enrichment_review as review
from storage_support import as_snapshot, opened_store

from ishiban.activity_enrichment import CollectorEnricher
from ishiban.collector import Collector
from ishiban.collector_wiring import CollectorOptions
from ishiban.domain import Envelope, IdleStatusOutcome, ObservedSession, Turn
from ishiban.enrichment_candidates import recency_matches_activity_watermark
from ishiban.enrichment_readers import InjectedReaderPorts
from ishiban.observation import CataloguePage as Catalogue
from ishiban.observation import DiscoveredSession as RawSession
from ishiban.observation import SessionStatus as RawSessionStatus
from ishiban.runtime_evidence import RecencyUpdate
from ishiban.storage.enrichment_projections import typed_enrichment_projections
from ishiban.storage.enrichment_writer import EnrichmentDeclined, record_session_recency

if typ.TYPE_CHECKING:
    import pathlib

    from ishiban.storage import Store


async def _prepared_collector(store: Store, generation: int) -> Collector:
    """Return a collector with the baseline family catalogue projected.

    Returns
    -------
    Collector
        Collector ready for a later message-time update.
    """
    collector = Collector.primary(
        store, "leynos", options=CollectorOptions(github=False)
    )
    collector.generation = generation
    await collector.reconcile(
        Catalogue(ok=True, workspace_id="w1", sessions=review._family_catalogue())
    )
    return collector


async def _idle_orphan_enricher(store: Store) -> tuple[int, CollectorEnricher]:
    """Seed one unknown session whose catalogue says idle.

    Returns
    -------
    tuple[int, CollectorEnricher]
        Generation and enricher ready to verify an orphaned active read.
    """
    generation = await store.begin_generation()
    await store.ingest(support._metadata_envelope("orphaned", 1), generation)
    await store.catalogue(support._catalogue_entry("orphaned"), generation)
    enricher = CollectorEnricher(store, "leynos")
    enricher.replace_catalogue([
        RawSession(id="orphaned", status=RawSessionStatus(type="idle"))
    ])
    return generation, enricher


def _orphaned_active_read(
    session_id: str, _basis: int, _evidence: int | None
) -> ObservedSession:
    """Supply the active persisted turn left open in a historical observe.

    Returns
    -------
    ObservedSession
        Synced running evidence that requires an idle-status decision.
    """
    return ObservedSession(
        session_id=session_id,
        state="running",
        source="persisted",
        freshness="synced",
        latest_turn=Turn("orphan-turn", "running"),
        active_turns=[Turn("orphan-turn", "running")],
    )


@pytest.mark.asyncio
async def test_transient_idle_status_keeps_orphan_unknown_and_retryable(
    tmp_path: pathlib.Path,
) -> None:
    """A missing status answer must not journal an unverified running turn."""
    async with opened_store(tmp_path) as store:
        generation, enricher = await _idle_orphan_enricher(store)
        cursor = await store.current_cursor()
        status = mock.AsyncMock(
            side_effect=[
                IdleStatusOutcome(failure_category="unavailable"),
                IdleStatusOutcome(is_idle=True),
            ]
        )
        readers = InjectedReaderPorts(
            mock.AsyncMock(side_effect=_orphaned_active_read),
            mock.AsyncMock(return_value=None),
            idle_status=status,
        )

        first = await enricher.enrich_once(generation, readers=readers)
        pending = await store.session_projection("orphaned")
        assert first.activity_enriched == 0, (
            "A transient status cannot commit activity."
        )
        assert pending is not None, "The unknown projection must remain present."
        assert pending["state"] == "unknown", (
            "Unknown activity must remain eligible for another sweep."
        )
        assert await store.current_cursor() == cursor, (
            "An unverified orphan observation must not append a journal event."
        )

        second = await enricher.enrich_once(generation, readers=readers)
        resolved = await store.session_projection("orphaned")
        assert second.activity_enriched == 1, "A later verified status must resolve it."
        assert status.await_count == 2, "The idle check must retry on the next sweep."
        assert resolved is not None, "The verified projection must remain present."
        assert resolved["state"] == "idle", (
            "A confirmed idle status must normalize the orphaned turn."
        )
        assert resolved["activeTurns"] == [], "The orphaned active turn must clear."


@pytest.mark.parametrize(
    ("is_idle", "expected_state"), [(False, "running"), (True, "idle")]
)
@pytest.mark.asyncio
async def test_verified_idle_status_distinguishes_contrary_and_confirmed(
    tmp_path: pathlib.Path, *, is_idle: bool, expected_state: str
) -> None:
    """A verified contrary answer may retain active evidence; true clears it."""
    async with opened_store(tmp_path) as store:
        generation, enricher = await _idle_orphan_enricher(store)
        counts = await enricher.enrich_once(
            generation,
            readers=InjectedReaderPorts(
                mock.AsyncMock(side_effect=_orphaned_active_read),
                mock.AsyncMock(return_value=None),
                idle_status=mock.AsyncMock(
                    return_value=IdleStatusOutcome(is_idle=is_idle)
                ),
            ),
        )
        projection = await store.session_projection("orphaned")
        assert counts.activity_enriched == 1, "A verified answer may commit activity."
        assert projection is not None, "The verified projection must remain present."
        assert projection["state"] == expected_state, (
            "False preserves running evidence and true normalizes it to idle."
        )
        active_turns = projection["activeTurns"]
        assert isinstance(active_turns, list), (
            "The projection exposes active turns as a list."
        )
        assert len(active_turns) == (0 if is_idle else 1), (
            "Only a confirmed idle check may clear the active orphan turn."
        )


@pytest.mark.asyncio
async def test_unavailable_persisted_activity_does_not_stop_recency_sweep(
    tmp_path: pathlib.Path,
) -> None:
    """A known state without synced evidence cannot terminate the worker cycle."""
    async with opened_store(tmp_path) as store:
        generation, cursor_before = await support._seed_family_and_solo(store)
        enricher = CollectorEnricher(store, "leynos")
        enricher.replace_catalogue(review._family_catalogue())
        show_calls: list[str] = []

        def unavailable(
            session_id: str, _basis: int, _evidence: int | None
        ) -> ObservedSession:
            """Return known activity that has no synced persistence evidence.

            Returns
            -------
            ObservedSession
                A rejected, unavailable persisted observation.
            """
            return ObservedSession(
                session_id=session_id,
                state="idle",
                source="persisted",
                freshness="unavailable",
            )

        counts = await enricher.enrich_once(
            generation,
            readers=InjectedReaderPorts(
                mock.AsyncMock(side_effect=unavailable),
                support._fake_readers(show_calls)[1],
            ),
        )

        assert counts.activity_enriched == 0, (
            "Unavailable activity cannot be committed."
        )
        assert counts.recency_enriched == 2, (
            "Recency work must continue after rejected activity."
        )
        assert sorted(show_calls) == ["child", "root"], (
            "Both family members stay eligible."
        )
        assert await store.current_cursor() == cursor_before + 2, (
            "Only two quiet recency records may advance the cursor."
        )


@pytest.mark.asyncio
async def test_unknown_activity_cannot_erase_a_failed_latest_turn(
    tmp_path: pathlib.Path,
) -> None:
    """An incomplete idle observe preserves a proven failure and journal cursor."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await store.ingest(
            Envelope(
                version=1,
                stream_id="failed-seed",
                sequence=1,
                observed_at=1_762_900_000_001,
                workspace_id="w1",
                type="snapshot",
                session_id="solo",
                session=ObservedSession(
                    session_id="solo",
                    state="unknown",
                    source="persisted",
                    freshness="synced",
                    latest_turn=Turn("failed-turn", "failed", error="safe failure"),
                ),
            ),
            generation,
        )
        await store.catalogue(support._catalogue_entry("solo"), generation)
        before = as_snapshot(await store.snapshot())["sessions"][0]
        cursor_before = await store.current_cursor()
        failed_turn = before["latestTurn"]
        assert failed_turn is not None, "The seed must include a latest turn."
        assert failed_turn["state"] == "failed", "The seed must prove failure."
        enricher = CollectorEnricher(store, "leynos")
        enricher.replace_catalogue([RawSession(id="solo")])

        counts = await enricher.enrich_once(
            generation,
            readers=InjectedReaderPorts(
                mock.AsyncMock(
                    return_value=ObservedSession(
                        session_id="solo",
                        state="idle",
                        source="persisted",
                        freshness="synced",
                    )
                ),
                mock.AsyncMock(return_value=None),
            ),
        )

        after = as_snapshot(await store.snapshot())["sessions"][0]
        assert counts.activity_enriched == 0, (
            "Missing turn evidence must reject the write."
        )
        assert await store.current_cursor() == cursor_before, (
            "Rejected evidence cannot append a journal row."
        )
        assert after["latestTurn"] == before["latestTurn"], (
            "The failed outcome must survive."
        )


@pytest.mark.asyncio
async def test_new_quiet_turn_invalidates_checked_recency(
    tmp_path: pathlib.Path,
) -> None:
    """New execution evidence makes an earlier show result provisional again."""
    async with opened_store(tmp_path) as store:
        generation, _ = await support._seed_family_and_solo(store)
        child_before = await store.session_projection("child")
        assert child_before is not None, "The seeded family must have a child."
        basis = int(str(child_before.get("lastActivityEventId", 0)))
        await record_session_recency(
            store.enrichment,
            RecencyUpdate(
                session_id="child",
                latest_history_at="2026-11-08T00:00:00Z",
                expected_activity_event_id=basis,
                generation=generation,
                message_at=2_000,
            ),
        )
        enricher = CollectorEnricher(store, "leynos")
        enricher.replace_catalogue(review._family_catalogue())

        counts = await enricher.enrich_once(
            generation,
            readers=InjectedReaderPorts(
                support._child_turn_reader("new-turn"),
                mock.AsyncMock(return_value=None),
            ),
        )
        child = await store.session_projection("child")
        assert child is not None, "Quiet enrichment must retain the child."
        assert counts.activity_enriched == 1, (
            "The new turn should be committed quietly."
        )
        assert child["latestHistoryAt"] == "2026-11-08T00:00:00Z", (
            "Last-known history remains available as fallback evidence."
        )
        assert not recency_matches_activity_watermark(
            typed_enrichment_projections([child])[0]
        ), "New execution must invalidate the earlier confirmed recency basis."


@pytest.mark.asyncio
async def test_catalogue_message_advance_invalidates_public_recency(
    tmp_path: pathlib.Path,
) -> None:
    """Browser-facing recency becomes provisional when only message time moves."""
    async with opened_store(tmp_path) as store:
        generation, _ = await support._seed_family_and_solo(store)
        collector = await _prepared_collector(store, generation)
        await support._run_enrichment_sweep(store, generation, [])
        before = await store.session_projection("child")
        assert before is not None, "The child must exist before message advancement."
        assert before["recencyChecked"] is True, (
            "The first show result must be confirmed before message advancement."
        )

        await collector.reconcile(
            Catalogue(
                ok=True,
                workspace_id="w1",
                sessions=review._family_catalogue(child_message_at=3_000),
            )
        )

        child = next(
            row
            for row in as_snapshot(await store.snapshot())["sessions"]
            if row["sessionId"] == "child"
        )
        assert child["recencyChecked"] is False, (
            "A newer catalogue message must publish provisional recency to the browser."
        )


@pytest.mark.asyncio
async def test_inflight_show_cannot_restore_recency_after_message_advance(
    tmp_path: pathlib.Path,
) -> None:
    """A completed old show result is rejected after a newer catalogue write."""
    async with opened_store(tmp_path) as store:
        generation, _ = await support._seed_family_and_solo(store)
        collector = await _prepared_collector(store, generation)
        child_before = await store.session_projection("child")
        assert child_before is not None, "The child must exist before the read."
        old_basis = int(str(child_before.get("lastActivityEventId", 0)))
        await collector.reconcile(
            Catalogue(
                ok=True,
                workspace_id="w1",
                sessions=review._family_catalogue(child_message_at=3_000),
            )
        )
        before = await store.current_cursor()

        result = await record_session_recency(
            store.enrichment,
            RecencyUpdate(
                session_id="child",
                latest_history_at="2026-11-08T00:00:00Z",
                expected_activity_event_id=old_basis,
                generation=generation,
                message_at=2_000,
            ),
        )

        child = await store.session_projection("child")
        assert isinstance(result, EnrichmentDeclined), (
            "An old show result must not be confirmed."
        )
        assert await store.current_cursor() == before, (
            "Rejected recency must not append."
        )
        assert child is not None, "The child must survive the rejected write."
        assert child["recencyChecked"] is False, (
            "The browser must see provisional recency."
        )
