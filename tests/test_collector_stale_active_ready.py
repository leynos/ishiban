"""Exercise stale-active reconciliation through the observer-ready collector path."""

import asyncio
import json
import logging
import typing as typ
from unittest import mock

import pytest
import storage_support
from stale_active_reader_support import error_records
from test_collector_startup import _ready_observer_stream
from test_stale_active_reconciler import _seed_stale_running_session

from ishiban import collector as observation
from ishiban.collector_wiring import CollectorOptions
from ishiban.protocol import Catalogue, RawSession, RawSessionStatus
from ishiban.task_ownership import cancel_and_reap, observed_task

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from cmd_mox import CmdMox


@pytest.mark.asyncio
async def test_ready_collector_commits_targeted_outcome_and_stops_worker(
    tmp_path: pathlib.Path, cmd_mox: CmdMox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ready starts the real reconciler; collector shutdown cancels its worker."""
    _ready_observer_stream(monkeypatch)
    monkeypatch.setattr(
        observation, "read_background_tasks", mock.AsyncMock(return_value=None)
    )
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
                    if (
                        current["sessions"]
                        and current["sessions"][0]["state"] == "idle"
                    ):
                        break
                    await asyncio.sleep(0.01)
            assert current["sessions"][0]["latestTurn"] is not None, (
                "Ready-path reconciliation must commit the persisted final turn."
            )
        finally:
            await cancel_and_reap((task,))
        assert worker_stopped.is_set(), (
            "Collector shutdown must cancel and finish the stale-active worker."
        )


@pytest.mark.asyncio
async def test_auxiliary_task_logs_its_unexpected_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A crashed auxiliary worker records one fixed reason before reaping."""

    async def crash() -> None:
        """Raise a non-cancellation defect like a broken sweep.

        Raises
        ------
        RuntimeError
            The simulated worker defect, raised after one suspension point.
        """
        await asyncio.sleep(0)
        message = "session detail must not leak"
        raise RuntimeError(message)

    task = observed_task(crash(), "stale_active")
    with caplog.at_level(logging.ERROR, logger="ishiban.collector"):
        await asyncio.gather(task, return_exceptions=True)
    errors = error_records(caplog)
    assert len(errors) == 1, "One crashed auxiliary task logs exactly one error."
    assert "operation=collector_aux_task outcome=aborted" in errors[0], (
        "The fixed aborted operation marker is recorded."
    )
    assert "task=stale_active" in errors[0], "The fixed task label is recorded."
    assert "error_class=RuntimeError" in errors[0], "Only the class name is recorded."
    assert "session detail" not in errors[0], "The exception message must not leak."


@pytest.mark.asyncio
async def test_collector_shares_the_sweeper_publication_scope(
    tmp_path: pathlib.Path,
) -> None:
    """The reconciler serializes targeted commits on the sweeper's own lock."""
    async with storage_support.opened_store(tmp_path) as store:
        collector = observation.Collector(
            store, "leynos", options=CollectorOptions(github=False)
        )
        assert (
            collector.stale_active.publication_scope
            == collector.live_background.publication_scope
        ), "Targeted commits and native writes must share one publication scope."
