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
from ishiban.domain import Envelope, ObservedSession, Turn
from ishiban.enrichment_candidates import recency_matches_activity_watermark
from ishiban.protocol import Catalogue, RawSession
from ishiban.runtime_evidence import RecencyUpdate
from ishiban.storage.enrichment_writer import record_session_recency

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
    collector = Collector(store, "leynos", options=CollectorOptions(github=False))
    collector.generation = generation
    await collector.reconcile(
        Catalogue(ok=True, workspace_id="w1", sessions=review._family_catalogue())
    )
    return collector


@pytest.mark.asyncio
async def test_unavailable_persisted_activity_does_not_stop_recency_sweep(
    tmp_path: pathlib.Path,
) -> None:
    """A known state without synced evidence cannot terminate the worker cycle."""
    async with opened_store(tmp_path) as store:
        generation, cursor_before = await support._seed_family_and_solo(store)
        enricher = CollectorEnricher(store, "leynos")
        enricher.note_catalogue(review._family_catalogue())
        show_calls: list[str] = []

        def unavailable(session_id: str, _basis: int) -> ObservedSession:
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
            read_activity=mock.AsyncMock(side_effect=unavailable),
            read_show=support._fake_readers(show_calls)[1],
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
        enricher.note_catalogue([RawSession(id="solo")])

        counts = await enricher.enrich_once(
            generation,
            read_activity=mock.AsyncMock(
                return_value=ObservedSession(
                    session_id="solo",
                    state="idle",
                    source="persisted",
                    freshness="synced",
                )
            ),
            read_show=mock.AsyncMock(return_value=None),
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
        enricher.note_catalogue(review._family_catalogue())

        def new_turn(session_id: str, _basis: int) -> ObservedSession | None:
            """Return new execution for the checked child only.

            Returns
            -------
            ObservedSession or None
                A new child turn, or no fresh evidence for other members.
            """
            if session_id != "child":
                return None
            return ObservedSession(
                session_id="child",
                state="idle",
                source="persisted",
                freshness="synced",
                latest_turn=Turn("new-turn", "completed"),
            )

        counts = await enricher.enrich_once(
            generation,
            read_activity=mock.AsyncMock(side_effect=new_turn),
            read_show=mock.AsyncMock(return_value=None),
        )
        child = await store.session_projection("child")
        assert child is not None, "Quiet enrichment must retain the child."
        assert counts.activity_enriched == 1, (
            "The new turn should be committed quietly."
        )
        assert child["latestHistoryAt"] == "2026-11-08T00:00:00Z", (
            "Last-known history remains available as fallback evidence."
        )
        assert not recency_matches_activity_watermark(child), (
            "New execution must invalidate the earlier confirmed recency basis."
        )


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
        assert result is None, "An old show result must not be confirmed."
        assert await store.current_cursor() == before, (
            "Rejected recency must not append."
        )
        assert child is not None, "The child must survive the rejected write."
        assert child["recencyChecked"] is False, (
            "The browser must see provisional recency."
        )
