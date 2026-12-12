"""Validate the store's targeted stale-active write fence in isolation."""

import typing as typ

import msgspec as ms
import pytest
import storage_support
from test_stale_active_reconciler import (
    _persist_newer_running_turn,
    _seed_stale_running_session,
)

from ishiban.domain import Envelope, ObservedSession
from ishiban.storage.enrichment_writer import reconcile_stale_observation

if typ.TYPE_CHECKING:
    import pathlib

    from ishiban.storage import Store


async def _seeded_reconcile_state(store: Store) -> tuple[int, int, object, object]:
    """Capture one stale session and its unchanged projection and journal.

    Returns
    -------
    tuple[int, int, object, object]
        Generation, execution watermark, snapshot, and source events.
    """
    generation, watermark = await _seed_stale_running_session(store)
    snapshot = storage_support.as_snapshot(await store.snapshot())
    events = storage_support.as_events(await store.events(after=0))
    return generation, watermark, snapshot, events


def _envelope(
    workspace_id: str = "w1",
    session_id: str = "s1",
    *,
    source: str = "persisted",
    freshness: str = "synced",
) -> Envelope:
    """Build a targeted persisted observation for storage contract checks.

    Returns
    -------
    Envelope
        A single-session snapshot eligible for guarded reconciliation.
    """
    return Envelope(
        1,
        "reconcile-test",
        1,
        1_796_840_010_000,
        workspace_id,
        "snapshot",
        session_id,
        ObservedSession(
            session_id=session_id,
            machine_id="m1",
            title="final",
            state="idle",
            source=source,
            freshness=freshness,
        ),
    )


async def _persist_live_evidence(store: Store, generation: int, kind: str) -> int:
    """Commit one later live observation or named turn and return its cursor.

    Returns
    -------
    int
        Durable journal cursor of the committed live event.
    """
    if kind == "current-generation-observation":
        await _persist_newer_running_turn(store, generation)
        return await store.current_cursor()
    return await store.ingest(
        Envelope(
            1,
            "live-turn",
            1,
            1_796_840_005_000,
            store.workspace_id,
            "turn.started",
            "s1",
            user_turn_id="t-fresh",
        ),
        generation,
    )


@pytest.mark.parametrize(
    "case",
    [
        "foreign-workspace",
        "missing-observation",
        "metadata-source",
        "unavailable-freshness",
    ],
)
@pytest.mark.asyncio
async def test_invalid_targeted_envelope_preserves_projection(
    tmp_path: pathlib.Path, case: str
) -> None:
    """A foreign or unverified observation is rejected before journal mutation."""
    async with storage_support.opened_store(tmp_path) as store:
        generation, watermark, before, events_before = await _seeded_reconcile_state(
            store
        )
        envelope = {
            "foreign-workspace": _envelope(workspace_id="foreign"),
            "missing-observation": Envelope(
                1,
                "reconcile-test",
                1,
                1_796_840_010_000,
                "w1",
                "snapshot",
                "s1",
                None,
            ),
            "metadata-source": _envelope(source="metadata"),
            "unavailable-freshness": _envelope(freshness="unavailable"),
        }[case]
        with pytest.raises(ValueError, match="Invalid targeted stale-active envelope"):
            await reconcile_stale_observation(
                store.enrichment,
                envelope,
                generation,
                expected_activity_event_id=watermark,
            )
        assert storage_support.as_snapshot(await store.snapshot()) == before, (
            "A rejected envelope must leave the session projection unchanged."
        )
        assert (
            storage_support.as_events(await store.events(after=0)) == events_before
        ), "A rejected envelope must not append a journal event."


@pytest.mark.asyncio
async def test_missing_session_does_not_create_reconcile_event(
    tmp_path: pathlib.Path,
) -> None:
    """A valid targeted observation cannot invent a missing stored session."""
    async with storage_support.opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        before = storage_support.as_snapshot(await store.snapshot())
        assert (
            await reconcile_stale_observation(
                store.enrichment,
                _envelope(session_id="missing"),
                generation,
                expected_activity_event_id=0,
            )
            is None
        ), "A projection removed during the read cannot be reconciled."
        assert storage_support.as_snapshot(await store.snapshot()) == before, (
            "A missing session must leave stored projections unchanged."
        )


@pytest.mark.asyncio
async def test_moved_watermark_rejects_stale_targeted_commit(
    tmp_path: pathlib.Path,
) -> None:
    """A newer same-generation turn defeats an older targeted read's watermark."""
    async with storage_support.opened_store(tmp_path) as store:
        (
            generation,
            current_watermark,
            before,
            events_before,
        ) = await _seeded_reconcile_state(store)
        # The targeted read began against an older execution watermark, while
        # the saved projection is still active from the earlier generation.
        old_watermark = current_watermark - 1
        assert (
            await reconcile_stale_observation(
                store.enrichment,
                _envelope(),
                generation,
                expected_activity_event_id=old_watermark,
            )
            is None
        ), "A moved execution watermark must reject the older read."
        after = storage_support.as_snapshot(await store.snapshot())
        assert after == before, "The newer turn and watermark must survive."
        assert after["sessions"][0]["lastActivityEventId"] == current_watermark, (
            "The stored execution watermark must remain the newer value."
        )
        assert (
            storage_support.as_events(await store.events(after=0)) == events_before
        ), "A rejected stale read must not append a reconcile event."


@pytest.mark.parametrize(
    "intervening", ["current-generation-observation", "named-turn"]
)
@pytest.mark.asyncio
async def test_live_evidence_interleavings_fence_targeted_commit(
    tmp_path: pathlib.Path, intervening: str
) -> None:
    """Either live observation order keeps the newer cursor and watermark."""
    async with storage_support.opened_store(tmp_path) as store:
        generation, old_watermark = await _seed_stale_running_session(store)
        live_cursor = await _persist_live_evidence(store, generation, intervening)
        before = storage_support.as_snapshot(await store.snapshot())["sessions"][0]
        events_before = storage_support.as_events(await store.events(after=0))
        assert before["lastActivityEventId"] == live_cursor > old_watermark, (
            "The interleaved live event must advance the execution watermark."
        )
        assert before["state"] == "running", (
            "Live evidence committed first must keep the active projection."
        )
        latest_turn = before["latestTurn"]
        assert latest_turn is not None, "Live evidence must include a latest turn."
        assert latest_turn["userTurnId"] == "t-fresh", (
            "The live turn must win before the targeted read tries to commit."
        )
        for expected_watermark in (old_watermark, live_cursor):
            assert (
                await store.reconcile_stale_observation(
                    _envelope(),
                    generation,
                    expected_activity_event_id=expected_watermark,
                )
                is None
            ), "An older watermark or current-generation live evidence must win."
            after = storage_support.as_snapshot(await store.snapshot())["sessions"][0]
            assert after == before, (
                "Each rejected write must preserve the winning projection."
            )
            assert after["lastActivityEventId"] == live_cursor, (
                "Each rejected write must preserve the live watermark."
            )
            assert (
                storage_support.as_events(await store.events(after=0)) == events_before
            ), "Each rejected write must leave the journal unchanged."
            assert await store.current_cursor() == live_cursor, (
                "Each rejected write must keep the winning live cursor."
            )


@pytest.mark.parametrize("following", ["current-generation-observation", "named-turn"])
@pytest.mark.asyncio
async def test_successful_targeted_commit_yields_to_later_live_evidence(
    tmp_path: pathlib.Path, following: str
) -> None:
    """A subsequent live event wins after a valid targeted idle commit."""
    async with storage_support.opened_store(tmp_path) as store:
        generation, old_watermark = await _seed_stale_running_session(store)
        targeted_cursor = await store.reconcile_stale_observation(
            ms.structs.replace(_envelope(), observed_at=1_796_840_001_000),
            generation,
            expected_activity_event_id=old_watermark,
        )
        assert targeted_cursor is not None, (
            "A synced targeted read must commit while the projection is stale."
        )
        assert targeted_cursor > old_watermark, (
            "The targeted commit must advance beyond the previous watermark."
        )
        targeted = storage_support.as_snapshot(await store.snapshot())["sessions"][0]
        assert targeted["state"] == "idle", (
            "The successful targeted commit must first clear stale running state."
        )
        assert targeted["lastActivityEventId"] == targeted_cursor, (
            "The targeted commit must advance the execution watermark."
        )

        live_cursor = await _persist_live_evidence(store, generation, following)
        after = storage_support.as_snapshot(await store.snapshot())["sessions"][0]
        assert live_cursor > targeted_cursor, (
            "The later live event must advance durable journal order."
        )
        assert await store.current_cursor() == live_cursor, (
            "The durable cursor must follow the latest committed live event."
        )
        assert after["lastActivityEventId"] == live_cursor, (
            "Later live evidence must advance the execution watermark."
        )
        assert after["state"] == (
            "running" if following == "current-generation-observation" else "idle"
        ), "A turn changes turn evidence; a live observation also changes state."
        latest_turn = after["latestTurn"]
        assert latest_turn is not None, "Later live evidence must retain the turn."
        assert latest_turn["userTurnId"] == "t-fresh", (
            "The live turn must be latest after the targeted commit."
        )
