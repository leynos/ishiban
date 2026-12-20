"""Regressions for quiet reads racing unknown execution and lost message time."""

import typing as typ
from unittest import mock

import msgspec
import pytest
import test_collector_enrichment as support
from storage_support import opened_store

from ishiban.activity_enrichment import CollectorEnricher
from ishiban.domain import Envelope, ObservedSession, Turn
from ishiban.enrichment_candidates import UnknownActivityCandidate
from ishiban.enrichment_commits import EnrichmentCommitDispatcher
from ishiban.enrichment_envelopes import ReconcileStamp, build_targeted_envelope
from ishiban.enrichment_readers import InjectedReaderPorts
from ishiban.observation import DiscoveredSession as RawSession
from ishiban.public_projection import public_session
from ishiban.runtime_evidence import RecencyUpdate
from ishiban.storage.enrichment_writer import (
    EnrichmentCommitted,
    EnrichmentDeclined,
    EnrichmentDuplicate,
    WatermarkObservation,
    enrich_unknown_activity,
    record_session_recency,
)
from ishiban.storage.projection_evidence import projection_enrichment_fence

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ishiban.storage import Store


async def _seed_child(store: Store) -> tuple[int, int]:
    """Seed a family and return its child generation and activity basis.

    Returns
    -------
    tuple[int, int]
        Generation and activity event ID for the child session.
    """
    generation, _ = await support._seed_family_and_solo(store)
    child = await store.session_projection("child")
    assert child is not None, "The family seed must include its child."
    basis = child.get("lastActivityEventId", 0)
    assert isinstance(basis, int), "The child must have an integer activity basis."
    assert not isinstance(basis, bool), "The activity basis cannot be boolean."
    return generation, basis


async def _set_child_message_at(
    store: Store, generation: int, message_at: float | None
) -> None:
    """Publish one catalogue timestamp for the seeded family child."""
    child_entry = support._catalogue_entry("child", parent_session_id="root")
    await store.catalogue(
        msgspec.structs.replace(child_entry, last_message_at=message_at),
        generation,
    )


def _unknown_turn(user_turn_id: str) -> Envelope:
    """Build a persisted unknown snapshot that changes retained turn evidence.

    Returns
    -------
    Envelope
        Unknown observation carrying the supplied turn identity.
    """
    return Envelope(
        version=1,
        stream_id="live-stream",
        sequence=4,
        observed_at=1_762_900_000_004,
        workspace_id="w1",
        type="snapshot",
        session_id="child",
        session=ObservedSession(
            session_id="child",
            state="unknown",
            source="persisted",
            freshness="synced",
            latest_turn=Turn(user_turn_id, "completed"),
        ),
    )


def _older_activity(generation: int, basis: int) -> WatermarkObservation:
    """Represent a targeted result started before the unknown snapshot.

    Returns
    -------
    WatermarkObservation
        An older targeted stream bound to the previous activity basis.
    """
    envelope = Envelope(
        version=1,
        stream_id="targeted-unknown",
        sequence=1,
        observed_at=1_762_900_000_003,
        workspace_id="w1",
        type="snapshot",
        session_id="child",
        session=ObservedSession(
            session_id="child",
            state="idle",
            source="persisted",
            freshness="synced",
            latest_turn=Turn("older-turn", "completed"),
        ),
    )
    return WatermarkObservation(envelope, generation, basis)


async def _check_recency(
    store: Store, generation: int, basis: int, message_at: float | None
) -> None:
    """Establish a confirmed history result before a later race."""
    result = await record_session_recency(
        store.enrichment,
        RecencyUpdate(
            session_id="child",
            latest_history_at="2026-11-08T00:00:00Z",
            expected_activity_event_id=basis,
            generation=generation,
            message_at=message_at,
        ),
    )
    assert isinstance(result, EnrichmentCommitted), (
        "The initial recency check must commit."
    )


def _stale_recency_update(
    generation: int, basis: int, message_at: float | None
) -> RecencyUpdate:
    """Represent an earlier show result against its captured message time.

    Returns
    -------
    RecencyUpdate
        A recency candidate that should fail after its basis changes.
    """
    return RecencyUpdate(
        session_id="child",
        latest_history_at="2026-11-07T00:00:00Z",
        expected_activity_event_id=basis,
        generation=generation,
        message_at=message_at,
    )


async def _assert_stale_recency_rejected(store: Store, update: RecencyUpdate) -> None:
    """Require a stale show result to leave the append-only cursor unchanged."""
    cursor = await store.current_cursor()
    result = await record_session_recency(store.enrichment, update)
    assert isinstance(result, EnrichmentDeclined), "A stale show read must be rejected."
    assert await store.current_cursor() == cursor, "Stale recency must not append."


@pytest.mark.asyncio
async def test_older_activity_with_turn_cannot_replace_new_unknown_turn(
    tmp_path: Path,
) -> None:
    """A supplied old turn cannot defeat an unknown snapshot's new turn."""
    async with opened_store(tmp_path) as store:
        generation, basis = await _seed_child(store)
        await store.ingest(_unknown_turn("newer-turn"), generation)
        before = await store.session_projection("child")
        assert before is not None, "The new persisted turn must be retained."
        assert before.get("lastActivityEventId", 0) == basis, (
            "ADR 004 keeps unknown activity outside the execution watermark."
        )
        cursor = await store.current_cursor()

        result = await enrich_unknown_activity(
            store.enrichment, _older_activity(generation, basis)
        )

        after = await store.session_projection("child")
        assert isinstance(result, EnrichmentDeclined), (
            "The older targeted result must be rejected."
        )
        assert await store.current_cursor() == cursor, "Rejection must not append."
        assert after is not None, "The child must remain present."
        assert after["latestTurn"] == before["latestTurn"], (
            "The newer supplied turn must survive the stale read."
        )


@pytest.mark.asyncio
async def test_unknown_turn_invalidates_checked_and_inflight_recency(
    tmp_path: Path,
) -> None:
    """An old show result cannot be confirmed after unknown execution changes."""
    async with opened_store(tmp_path) as store:
        generation, basis = await _seed_child(store)
        await _check_recency(store, generation, basis, None)
        await store.ingest(_unknown_turn("newer-turn"), generation)
        changed = await store.session_projection("child")
        assert changed is not None, "The child must retain the new turn."
        was_invalidated = changed.get("recencyChecked") is False
        assert changed.get("lastActivityEventId", 0) == basis, (
            "The ADR 004 activity watermark must remain stable."
        )
        await _assert_stale_recency_rejected(
            store, _stale_recency_update(generation, basis, None)
        )
        assert was_invalidated, "The browser must see the old check as provisional."

        fence = changed.get("_enrichmentEvidenceEventId")
        assert isinstance(fence, int), "The new turn must establish a private fence."
        assert "_enrichmentEvidenceEventId" not in public_session(changed), (
            "The optimistic fence must not enter the public session contract."
        )
        fresh = await record_session_recency(
            store.enrichment,
            RecencyUpdate(
                session_id="child",
                latest_history_at="2026-11-09T00:00:00Z",
                expected_activity_event_id=basis,
                generation=generation,
                message_at=None,
                expected_enrichment_fence_id=fence,
            ),
        )
        assert isinstance(fresh, EnrichmentCommitted), (
            "A new show read may confirm the changed turn."
        )


@pytest.mark.asyncio
async def test_fresh_activity_read_after_unknown_turn_change_can_commit(
    tmp_path: Path,
) -> None:
    """A new targeted stream can resolve the session after the private fence moves."""
    async with opened_store(tmp_path) as store:
        generation, _ = await _seed_child(store)
        await store.ingest(_unknown_turn("newer-turn"), generation)
        enricher = CollectorEnricher(store, "leynos")
        enricher.replace_catalogue([RawSession(id="child")])

        counts = await enricher.enrich_once(
            generation,
            readers=InjectedReaderPorts(
                support._child_turn_reader("fresh-turn"),
                mock.AsyncMock(return_value=None),
            ),
        )

        child = await store.session_projection("child")
        assert counts.activity_enriched == 1, "The post-change read must commit."
        assert child is not None, "The child must remain present."
        assert child["state"] == "idle", "Fresh activity must resolve unknown."
        assert child["latestTurn"] == {
            "userTurnId": "fresh-turn",
            "state": "completed",
        }, "The fresh turn must replace the unknown snapshot's turn."


@pytest.mark.asyncio
async def test_lost_message_time_invalidates_and_rejects_old_show(
    tmp_path: Path,
) -> None:
    """A null catalogue time cannot confirm a show read based on an old time."""
    async with opened_store(tmp_path) as store:
        generation, basis = await _seed_child(store)
        await _set_child_message_at(store, generation, 2_000)
        await _check_recency(store, generation, basis, 2_000)
        await _set_child_message_at(store, generation, None)
        changed = await store.session_projection("child")
        assert changed is not None, "The child must survive the catalogue update."
        assert changed["lastMessageAt"] is None, "The timestamp must be unavailable."
        was_invalidated = changed.get("recencyChecked") is False
        await _assert_stale_recency_rejected(
            store, _stale_recency_update(generation, basis, 2_000)
        )
        assert was_invalidated, "The missing time must make recency provisional."


@pytest.mark.asyncio
async def test_metadata_only_unknown_keeps_valid_recency_and_targeted_read(
    tmp_path: Path,
) -> None:
    """A metadata refresh alone cannot fence otherwise valid in-flight work."""
    async with opened_store(tmp_path) as store:
        generation, basis = await _seed_child(store)
        await _check_recency(store, generation, basis, None)
        await store.ingest(support._metadata_envelope("child", 4), generation)
        child = await store.session_projection("child")
        assert child is not None, "The child must survive metadata refresh."
        assert child["recencyChecked"] is True, (
            "Unchanged execution and message time keep a checked result valid."
        )
        assert child.get("lastActivityEventId", 0) == basis, (
            "Metadata cannot advance the ADR 004 activity watermark."
        )

        result = await enrich_unknown_activity(
            store.enrichment, _older_activity(generation, basis)
        )

        assert isinstance(result, EnrichmentCommitted), (
            "Unchanged execution must admit the targeted read."
        )


@pytest.mark.asyncio
async def test_duplicate_activity_write_is_not_counted_as_a_new_commit(
    tmp_path: Path,
) -> None:
    """Replaying the same targeted activity stream returns a duplicate outcome."""
    async with opened_store(tmp_path) as store:
        generation, basis = await _seed_child(store)
        before = await store.session_projection("child")
        assert before is not None, "The child must exist before enrichment."
        observed = _older_activity(generation, basis).envelope.session
        assert observed is not None, "The older activity fixture must carry a session."
        dispatcher = EnrichmentCommitDispatcher(
            store, clock_ms=lambda: 1_762_900_000_000
        )
        candidate = UnknownActivityCandidate(
            session_id="child",
            expected_activity_event_id=basis,
            is_archived=False,
            last_message_at=0.0,
            catalogue_idle=False,
            expected_enrichment_fence_id=projection_enrichment_fence(before),
        )

        first = await dispatcher.commit_activity(candidate, observed, generation)
        cursor_after_first = await store.current_cursor()
        duplicate = await enrich_unknown_activity(
            store.enrichment,
            WatermarkObservation(
                envelope=build_targeted_envelope(
                    store.workspace_id,
                    observed,
                    ReconcileStamp(
                        generation=generation,
                        expected_activity_event_id=basis,
                        observed_at=1_762_900_000_000,
                    ),
                    prefix=f"enrich:{candidate.expected_enrichment_fence_id}",
                ),
                generation=generation,
                expected_activity_event_id=basis,
                expected_enrichment_fence_id=candidate.expected_enrichment_fence_id,
            ),
        )
        second = await dispatcher.commit_activity(candidate, observed, generation)

        assert first == 1, "The first quiet activity write must count once."
        assert isinstance(duplicate, EnrichmentDuplicate), (
            "An identical enrichment stream must report its prior cursor."
        )
        assert second == 0, "A duplicate activity write cannot count as new."
        assert await store.current_cursor() == cursor_after_first, (
            "Duplicate replay must not append a second journal event."
        )


@pytest.mark.asyncio
async def test_peer_position_cannot_suppress_enrichment(
    tmp_path: Path,
) -> None:
    """Identical stream positions must resolve to each provider's own cursor."""
    async with opened_store(tmp_path) as store:
        generation, basis = await _seed_child(store)
        row = await store.session_projection("child")
        assert row is not None, "Capture the collector's current execution fence."
        fence = projection_enrichment_fence(row)
        observed = _older_activity(generation, basis).envelope.session
        assert observed is not None, "The targeted read must supply a session."
        update = WatermarkObservation(
            envelope=build_targeted_envelope(
                store.workspace_id,
                observed,
                ReconcileStamp(generation, basis, 1_762_900_000_000),
                prefix=f"enrich:{fence}",
            ),
            generation=generation,
            expected_activity_event_id=basis,
            expected_enrichment_fence_id=fence,
        )
        peer = store.journal("local")
        token = await peer.begin_generation()
        prior = await peer.ingest(update.envelope, token)
        result = await enrich_unknown_activity(store.enrichment, update)
        assert isinstance(result, EnrichmentCommitted), "Only the peer has seen it."
        assert await store.current_cursor() == result.cursor > prior, (
            "The collector must append a distinct event."
        )
        assert await enrich_unknown_activity(
            store.enrichment, update
        ) == EnrichmentDuplicate(result.cursor), "Replay the collector row."
        assert await peer.ingest(update.envelope, token) == prior, "Replay peer."
        assert await store.current_cursor() == result.cursor, "Neither replay appends."
