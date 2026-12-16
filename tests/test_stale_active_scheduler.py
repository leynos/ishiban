"""Check stale-active retry pacing and cancellation-owned reader cleanup."""

import asyncio
import logging
import re
import typing as typ
from unittest import mock

import pytest
import storage_support
from sqlalchemy.exc import OperationalError
from stale_active_reader_support import error_records, stub_reader_factory
from test_stale_active_reconciler import _seed_stale_running_session, _seeded_reconciler

from ishiban import diagnostics, protocol, stale_active_reconciler
from ishiban.domain import ObservedSession
from ishiban.stale_active_read import UnavailableRead
from ishiban.storage.stale_reconciliation import Rejected

if typ.TYPE_CHECKING:
    import pathlib


def _sweep_summaries(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Read only fixed aggregate reconciliation summaries from captured logs.

    Femtologging delivers records on its dispatch worker, so drain the root
    handler before reading ``caplog``.

    Returns
    -------
    list[str]
        Completed stale-active sweep summaries.
    """
    diagnostics.get_logger("root").flush_handlers()
    return [
        record.getMessage()
        for record in caplog.records
        if "operation=stale_active_reconcile" in record.getMessage()
    ]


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
                reader_factory=lambda: reader, sleep=sleep
            ),
        )
        reconciler.note_catalogue([
            protocol.RawSession(id="s1", status=protocol.RawSessionStatus(type="idle"))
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
    summaries = _sweep_summaries(caplog)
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
    summaries = _sweep_summaries(caplog)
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
    summaries = _sweep_summaries(caplog)
    assert len(summaries) == 1, "One completed sweep produces one summary."
    assert re.search(r"not_synced=1\b", summaries[0]), (
        "A non-synced observation must count as exactly one not_synced read."
    )
    assert "unavailable=0" in summaries[0], (
        "A not-synced read must not be counted as unavailable."
    )


@pytest.mark.asyncio
async def test_sweep_abort_logs_one_fixed_error_and_reraises(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unexpected sweep defect logs one identity-free error and stops."""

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

    scheduler = stale_active_reconciler.StaleActiveScheduler(failing_sweep, sleep)
    with (
        caplog.at_level(logging.ERROR, logger="ishiban.stale_active_scheduler"),
        pytest.raises(ValueError, match="secret session detail"),
    ):
        await scheduler.run()
    errors = error_records(caplog)
    assert len(errors) == 1, "An aborted sweep must log exactly one error record."
    assert "operation=stale_active_reconcile outcome=aborted" in errors[0], (
        "The fixed aborted operation marker is recorded."
    )
    assert "error_class=ValueError" in errors[0], "Only the class name is recorded."
    assert "secret" not in errors[0], "The exception message must not leak."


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
    summaries = _sweep_summaries(caplog)
    assert len(summaries) == 1, "An aborted sweep must still log one summary."
    assert "aborted=True" in summaries[0], (
        "The summary must mark an incomplete sweep as aborted."
    )
