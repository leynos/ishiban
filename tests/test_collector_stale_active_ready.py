"""Exercise stale-active reconciliation through the observer-ready collector path."""

import asyncio
import logging
import typing as typ
from unittest import mock

import pytest
import storage_support
from quiet_poll_support import VirtualTime
from stale_active_reader_support import error_records
from test_collector_startup import _ready_observer_stream
from test_stale_active_reconciler import _seed_stale_running_session

from ishiban import collector as observation
from ishiban.collector_wiring import CollectorOptions
from ishiban.domain import ObservedSession, Turn
from ishiban.observation import CataloguePage as Catalogue
from ishiban.observation import DiscoveredSession as RawSession
from ishiban.observation import SessionStatus as RawSessionStatus
from ishiban.stale_active_read import ObservedRead
from ishiban.storage.collector_boundary import StorageUnavailableError
from ishiban.task_ownership import cancel_and_reap, observed_task

if typ.TYPE_CHECKING:
    import pathlib


class _ClosingReader:
    """Stub reader that records when the worker closes it on shutdown."""

    def __init__(self, observed: ObservedSession, closes: list[str]) -> None:
        """Bind the one observation to return and a log of close calls."""
        self._observed = observed
        self._closes = closes

    async def read_outcome(
        self, session_id: str, revision: int, *, catalogue_revision: int | None = None
    ) -> ObservedRead:
        """Return the prepared synced observation for the targeted read.

        Returns
        -------
        ObservedRead
            The persisted idle observation to commit.
        """
        del session_id, revision, catalogue_revision
        return ObservedRead(self._observed)

    async def close(self) -> None:
        """Record that the worker released its generation reader."""
        self._closes.append("closed")


@pytest.mark.asyncio
async def test_ready_collector_commits_targeted_outcome_and_stops_worker(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ready starts the real reconciler; collector shutdown closes its reader."""
    _ready_observer_stream(monkeypatch)
    monkeypatch.setattr(
        observation, "read_background_tasks", mock.AsyncMock(return_value=None)
    )
    observed = ObservedSession(
        session_id="s1",
        machine_id="m1",
        title="final",
        state="idle",
        source="persisted",
        freshness="synced",
        latest_turn=Turn("t-old", "completed"),
        active_turns=[],
    )
    closes: list[str] = []
    factory_calls = 0

    def reader_factory() -> _ClosingReader:
        """Create one reader per generation lifetime and count its creation.

        Returns
        -------
        _ClosingReader
            The stub reader that reports when the worker closes it.
        """
        nonlocal factory_calls
        factory_calls += 1
        return _ClosingReader(observed, closes)

    async with storage_support.opened_store(tmp_path) as store:
        await _seed_stale_running_session(store)
        collector = observation.Collector.primary(
            store,
            "leynos",
            options=CollectorOptions(
                github=False,
                stale_active_reader_factory=reader_factory,
                poll_pacer=VirtualTime().pacer(),
            ),
        )
        assert factory_calls == 0, "The collector must not create a reader eagerly."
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
        assert closes == ["closed"], (
            "Collector shutdown must cancel and close the stale-active worker."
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
        collector = observation.Collector.primary(
            store, "leynos", options=CollectorOptions(github=False)
        )
        assert (
            collector.stale_active.publication_scope
            == collector.live_background.publication_scope
        ), "Targeted commits and native writes must share one publication scope."


@pytest.mark.asyncio
async def test_collector_advances_the_reconciler_revision_on_publish(
    tmp_path: pathlib.Path,
) -> None:
    """A successful collector publication advances the reconciler's revision.

    Removing ``after_publish`` from the collector wiring makes this fail.
    """
    async with storage_support.opened_store(tmp_path) as store:
        collector = observation.Collector.primary(
            store, "leynos", options=CollectorOptions(github=False)
        )
        collector.generation = await store.begin_generation()
        before = collector.stale_active.catalogue_revision
        catalogue = Catalogue(
            ok=True,
            workspace_id="w1",
            sessions=[RawSession(id="s1", status=RawSessionStatus(type="idle"))],
        )
        await collector.reconcile(catalogue)
        assert collector.stale_active.catalogue_revision > before, (
            "A successful publication must record the new catalogue rows."
        )


@pytest.mark.asyncio
async def test_collector_invalidates_the_reconciler_revision_on_failure(
    tmp_path: pathlib.Path,
) -> None:
    """A partial collector publication advances the revision without rows.

    Removing ``after_failure`` from the collector wiring makes this fail.
    """
    async with storage_support.opened_store(tmp_path) as store:
        collector = observation.Collector.primary(
            store, "leynos", options=CollectorOptions(github=False)
        )
        collector.generation = await store.begin_generation()
        before = collector.stale_active.catalogue_revision
        catalogue = Catalogue(
            ok=True,
            workspace_id="w1",
            sessions=[RawSession(id="s1", status=RawSessionStatus(type="idle"))],
        )
        # Deny the row write so the publication fails partway.
        with (
            mock.patch.object(
                store,
                "catalogue",
                new=mock.AsyncMock(side_effect=StorageUnavailableError),
            ),
            pytest.raises(StorageUnavailableError),
        ):
            await collector.reconcile(catalogue)
        assert collector.stale_active.catalogue_revision > before, (
            "A failed publication must invalidate the captured revision."
        )
        assert collector.stale_active.catalogue_revision == before + 1, (
            "Invalidation advances the revision exactly once, recording no rows."
        )
