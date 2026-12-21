"""Collector storage failures cross the adapter as neutral outcomes."""

import asyncio
import logging
import sqlite3
from unittest import mock

import pytest
from diagnostic_assertions import drain
from sqlalchemy.exc import OperationalError

from ishiban import collector_retry
from ishiban.storage.collector_boundary import StorageUnavailableError, storage_call


@pytest.mark.asyncio
async def test_storage_call_translates_only_operational_error() -> None:
    """Storage faults are neutral while cancellation and other faults survive."""
    private_error = OperationalError(
        "SELECT private", {}, sqlite3.OperationalError("locked")
    )
    with pytest.raises(StorageUnavailableError) as translated:
        await storage_call(mock.AsyncMock(side_effect=private_error)())
    assert str(translated.value) == "Storage operation unavailable.", (
        "The neutral exception must not reveal SQL or driver details."
    )
    assert translated.value.__cause__ is private_error, (
        "The original storage fault must remain available for debugging."
    )

    other_error = ValueError("invalid domain input")
    with pytest.raises(ValueError, match="invalid domain input") as unrelated:
        await storage_call(mock.AsyncMock(side_effect=other_error)())
    assert unrelated.value is other_error, (
        "Unrelated domain failures must retain their original identity."
    )

    with pytest.raises(asyncio.CancelledError):
        await storage_call(mock.AsyncMock(side_effect=asyncio.CancelledError())())


@pytest.mark.asyncio
async def test_lifecycle_retry_warning_names_each_attempt(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Each bounded retry warning identifies its own attempt number."""
    write = mock.AsyncMock(
        side_effect=[StorageUnavailableError(), StorageUnavailableError(), 42]
    )
    sleep = mock.AsyncMock()

    with caplog.at_level(logging.WARNING, logger="ishiban.collector"):
        cursor = await collector_retry.retry_lifecycle_write("generation", write, sleep)

    assert cursor == 42, "A recovered storage write must return its cursor."
    assert sleep.await_args_list == [mock.call(1.0), mock.call(2.0)], (
        "Each retry must follow the bounded doubling delay."
    )
    drain()
    assert [record.getMessage() for record in caplog.records] == [
        "Collector generation storage unavailable; retrying in 1.0 seconds attempt=1.",
        "Collector generation storage unavailable; retrying in 2.0 seconds attempt=2.",
    ], "Each storage warning must name its own retry attempt."


def test_retry_module_excludes_health_reporting_and_task_creation() -> None:
    """Pacing does not own warning text, writes, generation health or task startup."""
    moved = {
        "ENRICHMENT_WARNING",
        "SourceHealth",
        "catalogue_warning",
        "publish_health",
        "publish_refresh_failure",
        "record_source_loss",
        "stop_if_confirmed",
        "source_tasks",
    }
    exposed = moved.intersection(vars(collector_retry))
    assert not exposed, f"Move {exposed} out of retry policy."


@pytest.mark.asyncio
async def test_refresh_backoff_only_calls_the_supplied_reporter() -> None:
    """Retry the initial page until successful, then reset the outage backoff."""
    first = mock.Mock()
    refresh = mock.AsyncMock(
        side_effect=[
            StorageUnavailableError(),
            StorageUnavailableError(),
            None,
            StorageUnavailableError(),
        ]
    )
    report = mock.AsyncMock()
    sleep = mock.AsyncMock(side_effect=[None, None, None, asyncio.CancelledError()])
    loop = collector_retry.RefreshLoop(refresh, sleep, report)
    with pytest.raises(asyncio.CancelledError):
        await loop.run(first, start_immediately=True)
    assert refresh.await_args_list == [mock.call(first)] * 3 + [mock.call(None)], (
        "Release the initial page only after acknowledgement."
    )
    assert report.await_count == 3, "Report only failed attempts."
    delays = [call.args[0] for call in sleep.await_args_list]
    assert delays[:2] == [1.0, 2.0], "Back off on consecutive failures."
    assert delays[2] == collector_retry.CATALOGUE_INTERVAL_SECONDS, (
        "A successful pass restores the normal polling interval."
    )
    assert delays[3:] == [1.0], "The next failure starts a fresh backoff."
