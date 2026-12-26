"""Check stale-active retry ownership, summaries and reader cleanup."""

import asyncio
import logging
import re
import typing as typ
from unittest import mock

import pytest
import storage_support
from quiet_poll_support import VirtualTime, reconcile_all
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

from ishiban import collector as observation
from ishiban import stale_active_reconciler
from ishiban.collector_polls import PollGeneration
from ishiban.collector_wiring import CollectorOptions
from ishiban.domain import ObservedSession
from ishiban.enrichment_readers import provider_only_readers
from ishiban.quiet_polls import PollPorts, QuietPoller, QuietScan
from ishiban.read_pacer import READ_INTERVAL_SECONDS
from ishiban.stale_active_read import UnavailableRead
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
        retried = asyncio.Event()

        async def hold_read(*_args: object, **_options: object) -> UnavailableRead:
            """Signal the retried poll and hold it until cancellation.

            Returns
            -------
            UnavailableRead
                Never in practice, because the test cancels the poll.
            """
            retried.set()
            await asyncio.Event().wait()
            return UnavailableRead()

        reader = mock.Mock(read_outcome=hold_read, close=mock.AsyncMock())
        collector = observation.Collector.primary(
            store,
            "leynos",
            options=CollectorOptions(
                github=False,
                stale_active_reader_factory=lambda: reader,
                poll_pacer=VirtualTime().pacer(),
            ),
        )
        collector.live_background.note_catalogue({})
        collector.stale_active.note_catalogue(frozenset({"s1"}))
        original = store.session_projection
        calls = 0

        async def projection_once_unavailable(
            session_id: str,
        ) -> dict[str, object] | None:
            """Fail one real store-boundary call before returning saved state.

            Returns
            -------
            dict[str, object] or None
                The current projection after the injected outage.

            Raises
            ------
            OperationalError
                On the first attempt, before the retry can read the store.
            """
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OperationalError("SELECT", {}, Exception("unavailable"))
            return await original(session_id)

        polls = PollGeneration(
            number=generation,
            persist_native=mock.AsyncMock(),
            readers=provider_only_readers(),
        )
        with mock.patch.object(
            store, "session_projection", side_effect=projection_once_unavailable
        ):
            task = asyncio.create_task(collector.polls.run(polls))
            try:
                await asyncio.wait_for(retried.wait(), 5)
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
        assert calls == 2, "The poller must retry after a neutral storage error."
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
            await reconcile_all(reconciler, generation)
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
            await reconcile_all(reconciler, generation)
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
            await reconcile_all(reconciler, generation)
    summaries = sweep_summaries(caplog)
    assert len(summaries) == 1, "One completed sweep produces one summary."
    assert re.search(r"not_synced=1\b", summaries[0]), (
        "A non-synced observation must count as exactly one not_synced read."
    )
    assert "unavailable=0" in summaries[0], (
        "A not-synced read must not be counted as unavailable."
    )


@pytest.mark.asyncio
async def test_poll_abort_propagates_without_logging(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The poller re-raises an unexpected defect without logging it itself."""
    time = VirtualTime()

    async def failing_scan() -> QuietScan:
        """Raise a non-storage defect to exercise the abort boundary.

        Raises
        ------
        ValueError
            The simulated poll defect.
        """
        await asyncio.sleep(0)
        message = "secret session detail"
        raise ValueError(message)

    with (
        caplog.at_level(logging.ERROR, logger="ishiban.quiet_polls"),
        pytest.raises(ValueError, match="secret session detail"),
    ):
        await QuietPoller(time.pacer()).run(
            PollPorts(failing_scan, *(mock.AsyncMock() for _ in range(3)))
        )
    assert time.sleeps == [READ_INTERVAL_SECONDS], (
        "The poller must not wait again after an abort."
    )
    assert error_records(caplog) == [], (
        "The owning task callback, not the poller, records the abort."
    )


@pytest.mark.asyncio
async def test_failed_read_surfaces_closes_and_logs_an_aborted_summary(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A broken store read surfaces, closes the reader and logs one summary."""
    store = mock.Mock(
        workspace_id="w1",
        session_projection=mock.AsyncMock(side_effect=TypeError("sessions")),
    )
    reader = mock.Mock(close=mock.AsyncMock())
    reconciler = stale_active_reconciler.StaleActiveReconciler(
        store,
        "leynos",
        stale_active_reconciler.StaleActiveOptions(reader_factory=lambda: reader),
    )
    reconciler.note_catalogue(frozenset({"s1"}))
    with (
        caplog.at_level(logging.INFO, logger="ishiban.stale_active_reconciler"),
        pytest.raises(TypeError, match="sessions"),
    ):
        await reconcile_all(reconciler, 2)
    reader.close.assert_awaited_once()
    summaries = sweep_summaries(caplog)
    assert len(summaries) == 1, "An aborted poll must still log one summary."
    assert "aborted=True" in summaries[0], (
        "The summary must mark an incomplete poll as aborted."
    )


@pytest.mark.asyncio
async def test_storage_outage_warns_once_and_waits_before_retrying(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A neutral storage outage logs one warning and waits for the next slot."""
    time = VirtualTime()
    attempts = 0

    async def scan() -> QuietScan:
        """Raise one outage, then stop the bounded poller test.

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

    with (
        caplog.at_level(logging.WARNING, logger="ishiban.quiet_polls"),
        pytest.raises(RuntimeError, match="stop after outage"),
    ):
        await QuietPoller(time.pacer()).run(
            PollPorts(scan, *(mock.AsyncMock() for _ in range(3)))
        )
    assert sweep_summaries(caplog) == [], (
        "No reconciliation summary is emitted when the scan itself raises."
    )
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == "ishiban.quiet_polls" and record.levelno == logging.WARNING
    ]
    assert time.sleeps == [READ_INTERVAL_SECONDS, READ_INTERVAL_SECONDS], (
        "The poller must wait one interval before retrying."
    )
    assert warnings == ["Quiet session poll storage unavailable; retrying."], (
        "A storage outage must log one fixed warning."
    )
    assert error_records(caplog) == [], (
        "A neutral storage outage must not log an error."
    )
