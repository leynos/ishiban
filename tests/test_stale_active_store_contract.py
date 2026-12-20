"""Validate the store's targeted stale-active write fence in isolation."""

import typing as typ

import msgspec as ms
import pytest
import storage_support
from stale_active_reader_support import targeted_envelope
from test_stale_active_reconciler import (
    _persist_newer_running_turn,
    _seed_stale_running_session,
)

from ishiban.domain import Envelope, ObservedSession, Turn
from ishiban.storage.enrichment_writer import WatermarkObservation
from ishiban.storage.stale_reconciliation import (
    Committed,
    ReconcileRejectionReason,
    Rejected,
)

if typ.TYPE_CHECKING:
    import pathlib

    from ishiban.storage import Store
    from tests.storage_contracts import Event, Snapshot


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
        generation, watermark = await _seed_stale_running_session(store)
        before, events_before = await _fenced_state(store)
        envelope = {
            "foreign-workspace": targeted_envelope(workspace_id="foreign"),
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
            "metadata-source": targeted_envelope(source="metadata"),
            "unavailable-freshness": targeted_envelope(freshness="unavailable"),
        }[case]
        with pytest.raises(ValueError, match="Invalid targeted stale-active envelope"):
            await store.reconcile_stale_observation(
                WatermarkObservation(envelope, generation, watermark)
            )
        assert storage_support.as_snapshot(await store.snapshot()) == before, (
            "A rejected envelope must leave the session projection unchanged."
        )
        assert (
            storage_support.as_events(await store.events(after=0)) == events_before
        ), "A rejected envelope must not append a journal event."


async def _fenced_state(
    store: Store,
) -> tuple[Snapshot, list[Event]]:
    """Capture the projection snapshot and journal events before a guarded write.

    Returns
    -------
    tuple[Snapshot, list[Event]]
        The narrowed public snapshot and the ordered committed events.
    """
    snapshot = storage_support.as_snapshot(await store.snapshot())
    events = storage_support.as_events(await store.events(after=0))
    return snapshot, events


def _rejected_reason(result: Committed | Rejected) -> ReconcileRejectionReason:
    """Narrow one guarded store result to its fixed rejection reason.

    Returns
    -------
    ReconcileRejectionReason
        The recorded reason a guarded write was declined.
    """
    assert isinstance(result, Rejected), "Expected a guarded write rejection."
    return result.reason


@pytest.mark.asyncio
async def test_missing_session_does_not_create_reconcile_event(
    tmp_path: pathlib.Path,
) -> None:
    """A valid targeted observation cannot invent a missing stored session."""
    async with storage_support.opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        before = storage_support.as_snapshot(await store.snapshot())
        result = await store.reconcile_stale_observation(
            WatermarkObservation(targeted_envelope(session_id="missing"), generation, 0)
        )
        assert _rejected_reason(result) == "missing", (
            "A projection removed during the read cannot be reconciled."
        )
        assert storage_support.as_snapshot(await store.snapshot()) == before, (
            "A missing session must leave stored projections unchanged."
        )


@pytest.mark.asyncio
async def test_moved_watermark_rejects_stale_targeted_commit(
    tmp_path: pathlib.Path,
) -> None:
    """A newer same-generation turn defeats an older targeted read's watermark."""
    async with storage_support.opened_store(tmp_path) as store:
        generation, current_watermark = await _seed_stale_running_session(store)
        # The targeted read began against an older execution watermark, while
        # the saved projection is still active from the earlier generation.
        old_watermark = current_watermark - 1
        before, events_before = await _fenced_state(store)
        result = await store.reconcile_stale_observation(
            WatermarkObservation(targeted_envelope(), generation, old_watermark)
        )
        assert _rejected_reason(result) == "not_stale", (
            "A moved execution watermark must reject the older read."
        )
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
            result = await store.reconcile_stale_observation(
                WatermarkObservation(
                    targeted_envelope(), generation, expected_watermark
                )
            )
            assert _rejected_reason(result) == "not_stale", (
                "An older watermark or current-generation live evidence must win."
            )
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
        result = await store.reconcile_stale_observation(
            WatermarkObservation(
                ms.structs.replace(targeted_envelope(), observed_at=1_796_840_001_000),
                generation,
                old_watermark,
            )
        )
        assert isinstance(result, Committed), (
            "A synced targeted read must commit while the projection is stale."
        )
        targeted_cursor = result.cursor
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


@pytest.mark.asyncio
async def test_preserved_evidence_rejection_names_its_reason(
    tmp_path: pathlib.Path,
) -> None:
    """A stored failed outcome blocks an incomplete read with a named reason."""
    failed_turn = Turn("t-old", "failed", error="Provider timed out")
    async with storage_support.opened_store(tmp_path) as store:
        generation, watermark = await _seed_stale_running_session(
            store, latest_turn=failed_turn
        )
        incomplete = ms.structs.replace(
            targeted_envelope(),
            session=ObservedSession(
                session_id="s1",
                machine_id="m1",
                title="final",
                state="idle",
                source="persisted",
                freshness="synced",
            ),
        )
        result = await store.reconcile_stale_observation(
            WatermarkObservation(incomplete, generation, watermark)
        )
        assert _rejected_reason(result) == "refused_preserved_evidence", (
            "The store must name the preserved-evidence guard as the reason."
        )


@pytest.mark.asyncio
async def test_same_turn_unknown_read_preserves_failed_outcome(
    tmp_path: pathlib.Path,
) -> None:
    """A same-turn unknown read cannot erase a stored failed outcome."""
    failed_turn = Turn("t-old", "failed", error="Provider timed out")
    async with storage_support.opened_store(tmp_path) as store:
        generation, watermark = await _seed_stale_running_session(
            store, latest_turn=failed_turn
        )
        before = storage_support.as_snapshot(await store.snapshot())["sessions"][0]
        same_turn_unknown = ms.structs.replace(
            targeted_envelope(),
            session=ObservedSession(
                session_id="s1",
                machine_id="m1",
                title="final",
                state="idle",
                source="persisted",
                freshness="synced",
                latest_turn=Turn("t-old", "unknown"),
            ),
        )
        result = await store.reconcile_stale_observation(
            WatermarkObservation(same_turn_unknown, generation, watermark)
        )
        assert _rejected_reason(result) == "refused_preserved_evidence", (
            "The same turn reported as unknown carries no new outcome."
        )
        after = storage_support.as_snapshot(await store.snapshot())["sessions"][0]
        latest = after["latestTurn"]
        assert latest is not None, "The stored failed turn must remain present."
        assert latest["state"] == "failed", (
            "The stored failed outcome must survive the unknown read."
        )
        assert after == before, "A rejected same-turn unknown write changes nothing."
