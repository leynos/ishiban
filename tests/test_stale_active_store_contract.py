"""Validate the store's targeted stale-active write fence in isolation."""

import typing as typ

import pytest
import storage_support
from test_stale_active_reconciler import _seed_stale_running_session

from ishiban.domain import Envelope, ObservedSession

if typ.TYPE_CHECKING:
    import pathlib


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
        before = storage_support.as_snapshot(await store.snapshot())
        events_before = storage_support.as_events(await store.events(after=0))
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
            await store.reconcile_stale_observation(
                envelope, generation, expected_activity_event_id=watermark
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
            await store.reconcile_stale_observation(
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
        generation, current_watermark = await _seed_stale_running_session(store)
        # The targeted read began against an older execution watermark, while
        # the saved projection is still active from the earlier generation.
        old_watermark = current_watermark - 1
        before = storage_support.as_snapshot(await store.snapshot())
        events_before = storage_support.as_events(await store.events(after=0))
        assert (
            await store.reconcile_stale_observation(
                _envelope(), generation, expected_activity_event_id=old_watermark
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
