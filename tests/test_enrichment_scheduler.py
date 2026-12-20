"""Exercise collector enrichment scheduling, cancellation and retry boundaries."""

import asyncio
import logging
import typing as typ
from unittest import mock

import pytest

from ishiban import activity_enrichment, diagnostics, enrichment_readers
from ishiban.activity_enrichment import CollectorEnricher, EnrichmentScheduler
from ishiban.enrichment_candidates import RecencyCandidate
from ishiban.enrichment_readers import ExecutorOwnedReaderPorts, OwnedReaderPorts
from ishiban.enrichment_selection import EnrichmentPage
from ishiban.enrichment_sweep import EnrichmentCounts
from ishiban.observation import DiscoveredSession as RawSession
from ishiban.storage.collector_boundary import StorageUnavailableError

if typ.TYPE_CHECKING:
    from ishiban import storage


def _fake_store() -> storage.Store:
    """Return the minimal store surface required by run_forever tests.

    Returns
    -------
    storage.Store
        Store double exposing only the workspace identity.
    """
    return typ.cast("storage.Store", mock.Mock(workspace_id="w1"))


@pytest.mark.asyncio
async def test_scheduler_retries_transient_storage_fault_at_fixed_interval(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A transient StorageUnavailableError logs once, sleeps, then retries."""
    calls: list[int] = []
    sleeps: list[float] = []

    async def sweep() -> EnrichmentCounts:
        """Fail once as an unavailable store would, then stop the loop.

        Raises
        ------
        StorageUnavailableError
            On the first call to simulate a locked database.
        asyncio.CancelledError
            On the second call to end the scheduler loop.
        """
        await asyncio.sleep(0)
        calls.append(1)
        if len(calls) == 1:
            raise StorageUnavailableError
        raise asyncio.CancelledError

    async def sleep(interval: float) -> None:
        """Record the interval requested after the transient failure."""
        await asyncio.sleep(0)
        sleeps.append(interval)

    scheduler = EnrichmentScheduler(sweep, sleep, interval_seconds=12.5)
    with (
        caplog.at_level(logging.WARNING, logger="ishiban.activity_enrichment"),
        pytest.raises(asyncio.CancelledError),
    ):
        await scheduler.run()

    assert len(calls) == 2, "The scheduler must retry the same page after a fault."
    assert sleeps == [12.5], "The retry must use the configured sweep interval."
    diagnostics.get_logger("root").flush_handlers()
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING
    ]
    assert warnings == ["Collector enrichment storage unavailable; retrying later."], (
        "The transient fault must produce one fixed identity-free warning."
    )


@pytest.mark.asyncio
async def test_run_forever_waits_for_catalogue_and_closes_owned_readers() -> None:
    """Executor-owned readers open only after catalogue arrival and close on cancel."""
    first = mock.Mock(close=mock.AsyncMock())
    second = mock.Mock(close=mock.AsyncMock())
    readers = typ.cast("enrichment_readers.OwnedReaders", (first, second))
    factory_calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def create_readers(
        *args: object, **kwargs: object
    ) -> enrichment_readers.OwnedReaders:
        """Record reader materialization and return the fake reader pair.

        Returns
        -------
        enrichment_readers.OwnedReaders
            The fake owned reader pair.
        """
        factory_calls.append((args, kwargs))
        return readers

    sweep_started = asyncio.Event()
    release_sweep = asyncio.Event()
    enrich_calls: list[tuple[int, object]] = []

    async def fake_enrich(generation: int, *, readers: object) -> EnrichmentCounts:
        """Block inside the first sweep so cancellation exercises cleanup.

        Returns
        -------
        EnrichmentCounts
            Zero counts once the test releases the blocked sweep.
        """
        enrich_calls.append((generation, readers))
        sweep_started.set()
        await release_sweep.wait()
        return EnrichmentCounts(0, 0)

    enricher = CollectorEnricher(_fake_store(), "leynos")
    with (
        mock.patch.object(activity_enrichment, "create_owned_readers", create_readers),
        mock.patch.object(enricher, "enrich_once", fake_enrich),
    ):
        task = asyncio.create_task(
            enricher.run_forever(
                lambda: 7,
                readers=ExecutorOwnedReaderPorts(),
            )
        )
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not factory_calls, (
            "Executor-owned readers must not open before the catalogue is available."
        )
        assert not enrich_calls, "No sweep may start before the catalogue arrives."

        enricher.replace_catalogue([RawSession(id="solo")])
        await asyncio.wait_for(sweep_started.wait(), timeout=1)
        assert len(factory_calls) == 1, (
            "The loop must open executor-owned readers exactly once after "
            "catalogue wait."
        )
        assert len(enrich_calls) == 1, "One sweep must start after the catalogue."
        assert enrich_calls[0][0] == 7, (
            "The loop must supply the current collector generation to the sweep."
        )
        supplied = enrich_calls[0][1]
        assert isinstance(supplied, OwnedReaderPorts), (
            "Executor-owned readers must be passed to sweeps as owned ports."
        )
        assert supplied.readers == readers, (
            "The sweep must receive the reader pair created for the loop lifetime."
        )

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        first.close.assert_awaited_once()
        second.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_failed_sweep_keeps_rotation_offsets_for_the_retry() -> None:
    """Offsets advance only after the selected sweep completes successfully."""
    page = EnrichmentPage(
        activity_candidates=(),
        recency_candidates=(
            RecencyCandidate(
                session_id="child",
                expected_activity_event_id=1,
                root_archived=False,
                last_message_at=2_000.0,
            ),
        ),
        next_activity_offset=64,
        next_recency_offset=64,
    )
    selector = mock.Mock(page=mock.AsyncMock(return_value=page))
    executor = mock.Mock(
        run_sweep=mock.AsyncMock(
            side_effect=[
                StorageUnavailableError(),
                EnrichmentCounts(0, 1),
                EnrichmentCounts(0, 0),
            ]
        )
    )
    enricher = CollectorEnricher(_fake_store(), "leynos")
    enricher.replace_catalogue([RawSession(id="child")])
    readers = OwnedReaderPorts(
        typ.cast("enrichment_readers.OwnedReaders", (mock.Mock(), mock.Mock()))
    )
    with (
        mock.patch.object(enricher, "_selector", selector),
        mock.patch.object(enricher, "_executor", return_value=executor),
    ):
        with pytest.raises(StorageUnavailableError):
            await enricher.enrich_once(3, readers=readers)
        retried = await enricher.enrich_once(3, readers=readers)
        await enricher.enrich_once(3, readers=readers)

    assert retried == EnrichmentCounts(0, 1), "The retry must report its commit."
    starts = [
        (call.kwargs["activity_start"], call.kwargs["recency_start"])
        for call in selector.page.await_args_list
    ]
    assert starts == [(0, 0), (0, 0), (64, 64)], (
        "A failed sweep must retry the same page, then advance after success."
    )
