"""Reconnect lifecycle tests for stale-active reconciliation across generations."""

import asyncio
import contextlib
import dataclasses as dc
import json
import typing as typ

import pytest
from storage_support import as_snapshot, opened_store

from ishiban import domain, stale_active_reconciler
from ishiban.stale_active_candidates import IdleCatalogueRow
from ishiban.stale_active_scheduler import StaleActiveScheduler

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from cmd_mox import CmdMox

    from ishiban.stale_active_read import TargetedReader
    from ishiban.storage import Store
    from tests.storage_contracts import Projection

SESSION_ID = "session-stale-1"
TURN_ID = "turn-running-1"


@dc.dataclass(frozen=True, slots=True)
class _ObservationSpec:
    """Parameters describing one synthetic session observation."""

    stream_id: str
    state: str
    source: str
    sequence: int = 1
    event_type: str = "snapshot"
    turn_id: str | None = None


async def _ingest_state(
    store: Store,
    generation: int,
    spec: _ObservationSpec,
) -> None:
    """Ingest one compact session observation for ``SESSION_ID``."""
    turns = (
        [
            domain.Turn(
                spec.turn_id, "running", assistant_turn_id=f"assistant:{spec.turn_id}"
            )
        ]
        if spec.turn_id is not None
        else []
    )
    observed = domain.ObservedSession(
        session_id=SESSION_ID,
        machine_id="m1",
        title="Decide extension boundaries (#236)",
        state=spec.state,
        source=spec.source,
        freshness="synced",
        latest_turn=turns[0] if turns else None,
        active_turns=turns,
    )
    await store.ingest(
        domain.Envelope(
            1,
            spec.stream_id,
            spec.sequence,
            1_796_949_977_430 + spec.sequence,
            "w1",
            spec.event_type,
            SESSION_ID,
            observed,
        ),
        generation,
    )


async def _run_one_sweep_then_cancel(
    reconciler: stale_active_reconciler.StaleActiveReconciler,
    generation: int,
    pause: _SweepPause,
) -> None:
    """Run ``run_forever`` for one sweep, then cancel like a reconnect."""
    pause.swept.clear()
    task = asyncio.create_task(reconciler.run_forever(lambda: generation))
    try:
        await asyncio.wait_for(pause.swept.wait(), timeout=5.0)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        pause.swept.clear()


class _SweepPause:
    """Hold a worker after a sweep through its public sleep option."""

    def __init__(self) -> None:
        """Create a reusable sweep-completion signal."""
        self.swept = asyncio.Event()

    async def __call__(self, _seconds: float) -> None:
        """Signal a completed sweep and wait for worker cancellation."""
        self.swept.set()
        await asyncio.Event().wait()


def _note_idle_catalogue(
    reconciler: stale_active_reconciler.StaleActiveReconciler,
) -> None:
    """Publish a current idle catalogue row in domain-shaped form."""
    reconciler.note_catalogue([
        IdleCatalogueRow(
            session_id=SESSION_ID,
            is_archived=False,
            last_message_at=1_796_956_724_806.0,
        )
    ])


async def _sweep_fresh_idle_catalogue(
    store: Store,
    reconciler: stale_active_reconciler.StaleActiveReconciler,
    generation: int,
    pause: _SweepPause,
) -> Projection:
    """Run one sweep with a fresh idle catalogue and return the projection.

    Returns
    -------
    Projection
        Session state after the bounded worker sweep.
    """
    _note_idle_catalogue(reconciler)
    await _run_one_sweep_then_cancel(reconciler, generation, pause)
    return as_snapshot(await store.snapshot())["sessions"][0]


@contextlib.asynccontextmanager
async def _reconnected_reconciler(
    tmp_path: pathlib.Path,
    *,
    reader_factory: cabc.Callable[[], TargetedReader] | None = None,
) -> cabc.AsyncIterator[
    tuple[Store, stale_active_reconciler.StaleActiveReconciler, _SweepPause, int, int]
]:
    """Seed gen-1 running -> gen-2 metadata and cancel a gen-1 ``run_forever`` task.

    Yields
    ------
    tuple[Store, stale_active_reconciler.StaleActiveReconciler, _SweepPause, int, int]
        Open store, reconciler, sweep pause, generation 1, and generation 2.
    """
    async with opened_store(tmp_path) as store:
        gen1 = await store.begin_generation()
        await _ingest_state(
            store,
            gen1,
            _ObservationSpec(
                stream_id="stream-gen1",
                state="running",
                source="persisted",
                turn_id=TURN_ID,
            ),
        )
        gen2 = await store.begin_generation()
        await _ingest_state(
            store,
            gen2,
            _ObservationSpec(
                stream_id="stream-gen2",
                state="unknown",
                source="metadata",
            ),
        )
        pause = _SweepPause()
        reconciler = stale_active_reconciler.StaleActiveReconciler(
            store,
            "leynos",
            stale_active_reconciler.StaleActiveOptions(
                clock_ms=lambda: 1_796_997_900_000,
                reader_factory=reader_factory,
                scheduler=StaleActiveScheduler(pause),
            ),
        )
        _note_idle_catalogue(reconciler)
        await _run_one_sweep_then_cancel(reconciler, gen1, pause)
        yield store, reconciler, pause, gen1, gen2


@pytest.mark.asyncio
async def test_run_forever_reconciles_stale_running_session_after_reconnect(
    tmp_path: pathlib.Path,
    cmd_mox: CmdMox,
) -> None:
    """A generation reconnect must not permanently close the reconciler's reader."""
    observe_json = json.dumps({
        "ok": True,
        "version": 1,
        "workspaceId": "w1",
        "session": {
            "sessionId": SESSION_ID,
            "machineId": "m1",
            "title": "Decide extension boundaries (#236)",
            "archived": False,
            "state": "idle",
            "source": "persisted",
            "freshness": "synced",
            "latestTurn": {
                "userTurnId": TURN_ID,
                "assistantTurnId": f"assistant:{TURN_ID}",
                "state": "completed",
                "durationMs": 6_747_376,
            },
            "activeTurns": [],
        },
    })
    cmd_mox.mock("lody").with_args(
        "session", "observe", "--workspace", "leynos", "--json", "--", SESSION_ID
    ).returns(stdout=observe_json)

    async with _reconnected_reconciler(tmp_path) as (
        store,
        reconciler,
        pause,
        _gen1,
        gen2,
    ):
        current = await _sweep_fresh_idle_catalogue(store, reconciler, gen2, pause)

    assert current["state"] == "idle", (
        "Reconciler must clear stale running state after a prior generation exited."
    )
    assert current["source"] == "persisted", (
        "Reconciled state must record persisted evidence."
    )
    assert current["lastEvidenceGeneration"] == gen2, (
        "Reconciled state must advance lastEvidenceGeneration to gen2."
    )
    assert current["activeTurns"] == [], (
        "Persisted idle reconciliation must clear stale active turns."
    )
    latest = current["latestTurn"]
    assert isinstance(latest, dict), (
        "Persisted completed turn details must replace the stale running turn."
    )
    assert latest["state"] == "completed", (
        "Persisted completed turn details must record the completed outcome."
    )


@pytest.mark.asyncio
async def test_run_forever_preserves_stale_state_when_observe_fails_after_reconnect(
    tmp_path: pathlib.Path,
    cmd_mox: CmdMox,
) -> None:
    """Failed observe after reconnect keeps stale state visible rather than idle."""
    observe_spy = (
        cmd_mox
        .mock("lody")
        .with_args(
            "session", "observe", "--workspace", "leynos", "--json", "--", SESSION_ID
        )
        .returns(exit_code=1, stderr="transport unavailable")
    )

    async with _reconnected_reconciler(tmp_path) as (
        store,
        reconciler,
        pause,
        gen1,
        gen2,
    ):
        current = await _sweep_fresh_idle_catalogue(store, reconciler, gen2, pause)

    assert observe_spy.call_count == 1, (
        "Generation 2 must attempt the observe instead of failing silently."
    )
    assert current["state"] == "running", (
        "Failed observation must not fabricate an idle state."
    )
    assert current["source"] == "metadata", (
        "Failed observation must leave metadata provenance visible."
    )
    assert current["lastEvidenceGeneration"] == gen1, (
        "Failed observation must preserve the older carried-forward generation."
    )


@pytest.mark.asyncio
async def test_run_forever_after_reconnect_preserves_newer_live_activity(
    tmp_path: pathlib.Path,
    cmd_mox: CmdMox,
) -> None:
    """Reconciliation after reconnect preserves newer live generation evidence."""
    observe_spy = (
        cmd_mox
        .mock("lody")
        .with_args(
            "session", "observe", "--workspace", "leynos", "--json", "--", SESSION_ID
        )
        .returns(stdout="{}")
        .times(0)
    )

    async with _reconnected_reconciler(tmp_path) as (
        store,
        reconciler,
        pause,
        _gen1,
        gen2,
    ):
        await _ingest_state(
            store,
            gen2,
            _ObservationSpec(
                stream_id="stream-gen2",
                sequence=2,
                event_type="session.changed",
                state="running",
                source="persisted",
                turn_id="fresh-gen2-turn",
            ),
        )
        current = await _sweep_fresh_idle_catalogue(store, reconciler, gen2, pause)

    assert observe_spy.call_count == 0, (
        "Fresh current-generation evidence must not trigger stale reconciliation."
    )
    assert current["state"] == "running", (
        "Current-generation live running state must be preserved."
    )
    assert current["lastEvidenceGeneration"] == gen2, (
        "Current-generation evidence watermark must remain intact."
    )
    latest = current["latestTurn"]
    assert isinstance(latest, dict), (
        "Newer live turn must remain present after reconnect."
    )
    assert latest["userTurnId"] == "fresh-gen2-turn", (
        "Newer live turn must never be overwritten."
    )
