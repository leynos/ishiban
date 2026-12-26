"""Regressions for unavailable idle confirmation during stale reconciliation."""

import asyncio
import typing as typ
from unittest import mock

import pytest
import storage_support
from quiet_poll_support import reconcile_all
from stale_active_reader_support import stub_reader_factory
from test_stale_active_reconciler import _seed_stale_running_session

from ishiban.domain import IdleStatusOutcome, ObservedSession, Turn
from ishiban.stale_active_reconciler import StaleActiveOptions, StaleActiveReconciler

if typ.TYPE_CHECKING:
    import pathlib


async def _persisted_running(_session_id: str, _revision: int) -> ObservedSession:
    """Return one persisted running observation for idle-confirmation checks.

    Returns
    -------
    ObservedSession
        Synced persisted evidence that still reports an active turn.
    """
    await asyncio.sleep(0)
    turn = Turn("t-old", "running", assistant_turn_id="assistant:t-old")
    return ObservedSession(
        session_id="s1",
        machine_id="m1",
        title="Parallelize core distance",
        state="running",
        source="persisted",
        freshness="synced",
        latest_turn=turn,
        active_turns=[turn],
    )


@pytest.mark.asyncio
async def test_unavailable_idle_confirmation_skips_write_for_later_sweep(
    tmp_path: pathlib.Path,
) -> None:
    """An unavailable idle probe leaves the candidate eligible for retry."""
    async with storage_support.opened_store(tmp_path) as store:
        generation, _watermark = await _seed_stale_running_session(store)
        idle_status = mock.AsyncMock(
            side_effect=[
                IdleStatusOutcome(failure_category="unavailable"),
                IdleStatusOutcome(is_idle=True),
            ]
        )
        reconciler = StaleActiveReconciler(
            store,
            "leynos",
            StaleActiveOptions(
                clock_ms=lambda: 1_796_840_000_000,
                reader_factory=stub_reader_factory(_persisted_running),
                read_idle_status=idle_status,
            ),
        )
        reconciler.note_catalogue(frozenset({"s1"}))
        before = await store.snapshot()
        events_before = await store.events(after=0)

        assert await reconcile_all(reconciler, generation) == 0, (
            "An unavailable idle confirmation must not commit active evidence."
        )
        assert await store.snapshot() == before, (
            "The stale projection must stay unchanged after an unavailable probe."
        )
        assert await store.events(after=0) == events_before, (
            "No journal event may be appended while idle status is unavailable."
        )

        assert await reconcile_all(reconciler, generation) == 1, (
            "A later sweep in the same generation must confirm the idle session."
        )
        session = storage_support.as_snapshot(await store.snapshot())["sessions"][0]
        assert session["state"] == "idle", (
            "Confirmed idle status must clear the stale running projection."
        )
        assert session["lastEvidenceGeneration"] == generation, (
            "The confirming sweep must record the current generation."
        )
        assert idle_status.await_count == 2, (
            "The skipped sweep and confirming sweep each probed idle status once."
        )
