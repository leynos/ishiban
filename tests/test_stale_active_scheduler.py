"""Check stale-active retry pacing and cancellation-owned reader cleanup."""

import asyncio
import logging
import math
import re
import typing as typ
from unittest import mock

import pytest
import storage_support
from sqlalchemy.exc import OperationalError
from stale_active_reader_support import (
    error_records,
    stub_reader_factory,
    sweep_summaries,
)
from test_stale_active_reconciler import (
    _seed_stale_running_session,
    _seeded_reconciler,
)

from ishiban import stale_active_reconciler
from ishiban.domain import ObservedSession
from ishiban.stale_active_candidates import IdleCatalogueRow
from ishiban.stale_active_read import UnavailableRead
from ishiban.stale_active_scheduler import (
    STALE_ACTIVE_SWEEP_INTERVAL_SECONDS,
    StaleActiveScheduler,
)
from ishiban.storage.collector_boundary import StorageUnavailableError
from ishiban.storage.stale_reconciliation import Rejected

if typ.TYPE_CHECKING:
    import pathlib


@pytest.mark.asyncio
async def test_storage_outage_retries_and_closes_generation_reader(
    tmp_path: pathlib.Path,
) -> None:
    """One transient store failure is retried and cancellation closes the reader."""
    async with storage_support.opened_store(tmp_path) as store:
        generation, _watermark = await _seed_stale_running_session(store)
        reader = mock.Mock(
            read_outcome=mock.AsyncMock(return_value=UnavailableRead()),
            close=mock.AsyncMock(),
        )
        second_sweep = asyncio.Event()
        sleeps = 0

        async def sleep(_seconds: float) -> None:
            """Release the first retry and hold the worker after its next sweep."""
            nonlocal sleeps
            sleeps += 1
            if sleeps == 2:
                second_sweep.set()
                await asyncio.Event().wait()

        reconciler = stale_active_reconciler.StaleActiveReconciler(
            store,
            "leynos",
            stale_active_reconciler.StaleActiveOptions(
                reader_factory=lambda: reader,
                scheduler=StaleActiveScheduler(sleep),
            ),
        )
        reconciler.note_catalogue([
            IdleCatalogueRow("s1", is_archived=False, last_message_at=0.0)
        ])
        original_snapshot = store.snapshot
        calls = 0

        async def snapshot_once_unavailable() -> dict[str, object]:
            """Fail one real store-boundary call before returning saved state.

            Returns
            -------
            dict[str, object]
                The current public snapshot after the injected outage.

            Raises
            ------
            OperationalError
                On the first attempt, before the retry can read the store.
            """
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OperationalError("SELECT", {}, Exception("unavailable"))
            return await original_snapshot()

        with mock.patch.object(
            store, "snapshot", side_effect=snapshot_once_unavailable
        ):
            task = asyncio.create_task(reconciler.run_forever(lambda: generation))
            try:
                await asyncio.wait_for(second_sweep.wait(), 2)
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
        assert calls == 2, "The scheduler must retry after a neutral storage error."
        reader.close.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_sweep_diagnostic_has_only_bounded_aggregate_outcomes(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The summary explains skipped reads without exposing session identity."""
    unavailable = mock.AsyncMock(return_value=None)
    async with (
        storage_support.opened_store(tmp_path) as store,
        _seeded_reconciler(store, reader_factory=stub_reader_factory(unavailable)) as (
            reconciler,
            generation,
            _watermark,
        ),
    ):
        with caplog.at_level(logging.INFO, logger="ishiban.stale_active_reconciler"):
            await reconciler.reconcile_once(generation)
    summaries = sweep_summaries(caplog)
    assert len(summaries) == 1, "Each completed sweep needs one summary."
    assert "unavailable=1" in summaries[0], (
        "An unavailable targeted read must appear as a bounded aggregate count."
    )
    assert "s1" not in summaries[0], "The summary must not reveal session identity."
    assert "w1" not in summaries[0], "The summary must not reveal workspace identity."


@pytest.mark.asyncio
async def test_store_rejection_has_generic_redacted_sweep_outcome(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A store no-op need not mean that the execution watermark moved."""
    observed = mock.AsyncMock(
        return_value=ObservedSession(
            session_id="s1",
            machine_id="m1",
            title="current",
            state="idle",
            source="persisted",
            freshness="synced",
        )
    )
    async with (
        storage_support.opened_store(tmp_path) as store,
        _seeded_reconciler(store, reader_factory=stub_reader_factory(observed)) as (
            reconciler,
            generation,
            _watermark,
        ),
    ):
        with (
            mock.patch.object(
                store,
                "reconcile_stale_observation",
                new=mock.AsyncMock(return_value=Rejected("not_stale")),
            ),
            caplog.at_level(logging.INFO, logger="ishiban.stale_active_reconciler"),
        ):
            await reconciler.reconcile_once(generation)
    summaries = sweep_summaries(caplog)
    assert len(summaries) == 1, "One completed sweep produces one summary."
    assert re.fullmatch(
        r"operation=stale_active_reconcile candidates=1 committed=0 "
        r"unavailable=0 ineligible=0 not_synced=0 catalogue_changed=0 "
        r"rejected=1 missing=0 not_stale=1 refused_preserved_evidence=0 "
        r"aborted=False elapsed_ms=\d+",
        summaries[0],
    ), "The summary must use the generic rejection label and fixed safe fields."


@pytest.mark.asyncio
async def test_sweep_summary_counts_one_not_synced_read(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A not-synced read is counted under its own exact summary field."""
    latest = mock.AsyncMock(
        return_value=ObservedSession(
            session_id="s1",
            state="idle",
            source="persisted",
            freshness="stale",
        )
    )
    async with (
        storage_support.opened_store(tmp_path) as store,
        _seeded_reconciler(store, reader_factory=stub_reader_factory(latest)) as (
            reconciler,
            generation,
            _watermark,
        ),
    ):
        with caplog.at_level(logging.INFO, logger="ishiban.stale_active_reconciler"):
            await reconciler.reconcile_once(generation)
    summaries = sweep_summaries(caplog)
    assert len(summaries) == 1, "One completed sweep produces one summary."
    assert re.search(r"not_synced=1\b", summaries[0]), (
        "A non-synced observation must count as exactly one not_synced read."
    )
    assert "unavailable=0" in summaries[0], (
        "A not-synced read must not be counted as unavailable."
    )


@pytest.mark.asyncio
async def test_sweep_abort_propagates_without_logging(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The scheduler re-raises an unexpected defect without logging it itself."""

    async def failing_sweep() -> int:
        """Raise a non-storage defect to exercise the abort boundary.

        Raises
        ------
        ValueError
            The simulated sweep defect.
        """
        await asyncio.sleep(0)
        message = "secret session detail"
        raise ValueError(message)

    async def sleep(_seconds: float) -> None:
        """Fail the test if the scheduler naps after an abort.

        Raises
        ------
        AssertionError
            Whenever the scheduler sleeps after an aborted sweep.
        """
        await asyncio.sleep(0)
        message = "the scheduler must not sleep after an abort"
        raise AssertionError(message)

    scheduler = StaleActiveScheduler(sleep)
    scheduler.published.set()
    with (
        caplog.at_level(logging.ERROR, logger="ishiban.stale_active_scheduler"),
        pytest.raises(ValueError, match="secret session detail"),
    ):
        await scheduler.run(failing_sweep)
    assert error_records(caplog) == [], (
        "The owning task callback, not the scheduler, records the abort."
    )


@pytest.mark.asyncio
async def test_malformed_snapshot_still_logs_an_aborted_summary(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A sweep that raises before finishing still emits one aborted summary."""
    store = mock.Mock(
        workspace_id="w1", snapshot=mock.AsyncMock(return_value={"sessions": None})
    )
    reader = mock.Mock(close=mock.AsyncMock())
    reconciler = stale_active_reconciler.StaleActiveReconciler(
        store,
        "leynos",
        stale_active_reconciler.StaleActiveOptions(reader_factory=lambda: reader),
    )
    with (
        caplog.at_level(logging.INFO, logger="ishiban.stale_active_reconciler"),
        pytest.raises(TypeError, match="sessions"),
    ):
        await reconciler.reconcile_once(2)
    summaries = sweep_summaries(caplog)
    assert len(summaries) == 1, "An aborted sweep must still log one summary."
    assert "aborted=True" in summaries[0], (
        "The summary must mark an incomplete sweep as aborted."
    )


@pytest.mark.asyncio
async def test_storage_outage_warns_once_and_sleeps_the_fixed_interval(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A neutral storage outage logs one warning and waits exactly 60 seconds."""
    delays: list[float] = []
    attempts = 0

    async def sweep() -> int:
        """Raise one outage, then stop the bounded scheduler test.

        Raises
        ------
        StorageUnavailableError
            On the first attempt, to exercise the neutral retry path.
        RuntimeError
            On the second attempt, to end the test loop.
        """
        nonlocal attempts
        await asyncio.sleep(0)
        attempts += 1
        if attempts == 1:
            raise StorageUnavailableError
        message = "stop after outage"
        raise RuntimeError(message)

    async def sleep(seconds: float) -> None:
        """Record one requested scheduler delay."""
        await asyncio.sleep(0)
        delays.append(seconds)

    scheduler = StaleActiveScheduler(sleep)
    scheduler.published.set()
    with (
        caplog.at_level(logging.WARNING, logger="ishiban.stale_active_scheduler"),
        pytest.raises(RuntimeError, match="stop after outage"),
    ):
        await scheduler.run(sweep)
    assert sweep_summaries(caplog) == [], (
        "No sweep summary is emitted when the sweep itself raises."
    )
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == "ishiban.stale_active_scheduler"
        and record.levelno == logging.WARNING
    ]
    assert delays == [60.0], "The scheduler must sleep exactly sixty seconds."
    assert math.isclose(STALE_ACTIVE_SWEEP_INTERVAL_SECONDS, 60.0), (
        "The stale-active cadence constant must remain sixty seconds."
    )
    assert warnings == ["Stale-active reconciliation storage unavailable; retrying."], (
        "A storage outage must log one fixed warning."
    )
    assert error_records(caplog) == [], (
        "A neutral storage outage must not log an error."
    )
