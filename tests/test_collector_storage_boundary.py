"""Collector storage failures cross the adapter as neutral outcomes."""

import asyncio
import logging
import sqlite3
from unittest import mock

import pytest
from diagnostic_assertions import drain
from sqlalchemy.exc import OperationalError

from ishiban.collector_retry import retry_lifecycle_write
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
        cursor = await retry_lifecycle_write("generation", write, sleep)

    assert cursor == 42, "A recovered storage write must return its cursor."
    assert sleep.await_args_list == [mock.call(1.0), mock.call(2.0)], (
        "Each retry must follow the bounded doubling delay."
    )
    drain()
    assert [record.getMessage() for record in caplog.records] == [
        "Collector generation storage unavailable; retrying in 1.0 seconds attempt=1.",
        "Collector generation storage unavailable; retrying in 2.0 seconds attempt=2.",
    ], "Each storage warning must name its own retry attempt."
