"""Exercise stale-active reconciliation through the observer-ready collector path."""

import asyncio
import functools
import json
import typing as typ
from unittest import mock

import pytest
import storage_support
from lody_process_support import controlled_observer_lines
from test_stale_active_reconciler import _seed_stale_running_session

from ishiban import collector as observation
from ishiban.collector_wiring import CollectorOptions
from ishiban.protocol import Catalogue, RawSession, RawSessionStatus
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from cmd_mox import CmdMox


def _ready_only_observer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Attach one ready frame without unrelated session metadata."""
    observer_stdout = asyncio.StreamReader()
    ready = {
        "version": 1,
        "streamId": "ready-only",
        "observedAt": 1,
        "workspaceId": "w1",
        "sequence": 1,
        "type": "ready",
    }
    observer_stdout.feed_data(json.dumps(ready).encode() + b"\n")
    monkeypatch.setattr(
        observation,
        "observer_lines",
        functools.partial(controlled_observer_lines, stdout=observer_stdout),
    )


def _expect_targeted_observation(cmd_mox: CmdMox) -> None:
    """Expect one real Lody read of the only stale session in this test."""
    cmd_mox.mock("lody").with_args(
        "session", "observe", "--workspace", "leynos", "--json", "--", "s1"
    ).returns(
        stdout=json.dumps({
            "ok": True,
            "version": 1,
            "workspaceId": "w1",
            "session": {
                "sessionId": "s1",
                "machineId": "m1",
                "title": "final",
                "state": "idle",
                "source": "persisted",
                "freshness": "synced",
                "latestTurn": {"userTurnId": "t-old", "state": "completed"},
                "activeTurns": [],
            },
        })
    )


@pytest.mark.asyncio
async def test_ready_collector_commits_targeted_outcome_and_stops_worker(
    tmp_path: pathlib.Path, cmd_mox: CmdMox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ready starts the real reconciler; collector shutdown cancels its worker."""
    _ready_only_observer(monkeypatch)
    monkeypatch.setattr(
        observation, "read_background_tasks", mock.AsyncMock(return_value=None)
    )
    _expect_targeted_observation(cmd_mox)
    async with storage_support.opened_store(tmp_path) as store:
        await _seed_stale_running_session(store)
        collector = observation.Collector(
            store, "leynos", options=CollectorOptions(github=False)
        )
        worker_stopped = asyncio.Event()
        original_run = collector.stale_active.run_forever

        async def tracked_worker(supplier: cabc.Callable[[], int]) -> None:
            """Expose worker cancellation after its real reconcile loop exits."""
            try:
                await original_run(supplier)
            finally:
                worker_stopped.set()

        monkeypatch.setattr(collector.stale_active, "run_forever", tracked_worker)
        catalogue = Catalogue(
            ok=True,
            workspace_id="w1",
            sessions=[RawSession(id="s1", status=RawSessionStatus(type="idle"))],
        )
        task = asyncio.create_task(collector.run(catalogue))
        try:
            async with asyncio.timeout(5):
                while True:
                    current = storage_support.as_snapshot(await store.snapshot())
                    s1 = next(
                        (
                            row
                            for row in current["sessions"]
                            if row["sessionId"] == "s1"
                        ),
                        None,
                    )
                    if s1 is not None and s1["state"] == "idle":
                        break
                    await asyncio.sleep(0.01)
            assert s1 is not None, "The targeted session must remain present."
            assert s1["latestTurn"] is not None, (
                "Ready-path reconciliation must commit the persisted final turn."
            )
        finally:
            await cancel_and_reap((task,))
        assert worker_stopped.is_set(), (
            "Collector shutdown must cancel and finish the stale-active worker."
        )
