"""Check sidecar initialization retries emit bounded redacted diagnostics."""

import asyncio
import dataclasses as dc
import logging
import sqlite3
import typing as typ

import pytest
from sqlalchemy.exc import OperationalError

from ishiban.storage import database

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from syrupy.assertion import SnapshotAssertion


def _busy_cause() -> sqlite3.OperationalError:
    """Build one SQLite busy cause with a real result code.

    Returns
    -------
    sqlite3.OperationalError
        Synthetic error carrying ``SQLITE_BUSY`` as its result code.
    """
    cause = sqlite3.OperationalError("database is locked")
    cause.sqlite_errorcode = sqlite3.SQLITE_BUSY
    return cause


async def _run_sidecar_retry(
    caplog: pytest.LogCaptureFixture,
    operation: cabc.Callable[[], cabc.Awaitable[None]],
    operation_name: database.SidecarInitializeOperation,
    diagnostics: database.SidecarRetryDiagnostics,
) -> tuple[dict[str, int], dict[str, int], OperationalError | None]:
    """Run bounded initialization and snapshot retry counters before and after.

    Returns
    -------
    tuple[dict[str, int], dict[str, int], OperationalError | None]
        Counters before and after the run plus the caught busy error, if any.
    """
    before = diagnostics.snapshot()
    error: OperationalError | None = None
    with caplog.at_level(logging.WARNING):
        try:
            await database.retry_sidecar_initialization(
                operation,
                operation_name=operation_name,
                sidecar_suffix=".annotations.sqlite3",
                diagnostics=diagnostics,
            )
        except OperationalError as caught:
            error = caught
    return before, diagnostics.snapshot(), error


def _sidecar_warning_records(
    caplog: pytest.LogCaptureFixture,
) -> tuple[
    list[logging.LogRecord],
    list[logging.LogRecord],
    list[tuple[str, str]],
]:
    """Separate retry, exhaustion and combined sidecar warning records.

    Returns
    -------
    tuple[list[logging.LogRecord], list[logging.LogRecord], list[tuple[str, str]]]
        Retry records, exhaustion records and ``(levelname, message)`` pairs.
    """
    retry: list[logging.LogRecord] = []
    exhausted: list[logging.LogRecord] = []
    captured: list[tuple[str, str]] = []
    for record in caplog.records:
        message = record.getMessage()
        if message.startswith("sidecar_initialize_retry"):
            retry.append(record)
        elif message.startswith("sidecar_initialize_exhausted"):
            exhausted.append(record)
        if message.startswith("sidecar_initialize"):
            captured.append((record.levelname, message))
    return retry, exhausted, captured


@dc.dataclass(frozen=True, slots=True)
class _RetryScenario:
    """Parameters for one retry or exhaustion warning scenario."""

    id: str
    operation_name: database.SidecarInitializeOperation
    exhausts: bool


@pytest.mark.parametrize(
    "scenario",
    [
        _RetryScenario(
            id="retry",
            operation_name="ensure_sidecar_table",
            exhausts=False,
        ),
        _RetryScenario(
            id="exhaustion",
            operation_name="upgrade_annotations",
            exhausts=True,
        ),
    ],
    ids=lambda scenario: scenario.id,
)
@pytest.mark.asyncio
async def test_sidecar_retry_warnings_and_counters(
    scenario: _RetryScenario,
    caplog: pytest.LogCaptureFixture,
    tmp_path: pathlib.Path,
    snapshot: SnapshotAssertion,
) -> None:
    """Retried and exhausted initialization emit bounded redacted warnings."""
    attempts = 0

    async def operation() -> None:
        """Fail as often as the scenario requires, simulating SQLite contention.

        Raises
        ------
        sqlalchemy.exc.OperationalError
            On the first attempt for retry, or on every attempt for exhaustion.
        """
        nonlocal attempts
        await asyncio.sleep(0)
        attempts += 1
        if scenario.exhausts or attempts == 1:
            raise OperationalError("BEGIN", {}, _busy_cause())

    diagnostics = database.SidecarRetryDiagnostics()
    before, after, error = await _run_sidecar_retry(
        caplog, operation, scenario.operation_name, diagnostics
    )
    retry_records, exhausted_records, captured = _sidecar_warning_records(caplog)
    expected_attempts = database.SIDECAR_INITIALIZE_ATTEMPTS if scenario.exhausts else 2
    assert attempts == expected_attempts, (
        "Initialization must run every attempt allowed by the scenario."
    )
    assert (error is not None) is scenario.exhausts, (
        "Only exhausted initialization may re-raise SQLite contention."
    )
    assert len(retry_records) == expected_attempts - 1, (
        "Each non-final retryable attempt must emit one retry warning."
    )
    assert len(exhausted_records) == int(scenario.exhausts), (
        "Only exhaustion may emit one final warning."
    )
    if scenario.exhausts:
        assert exhausted_records[0].levelno == logging.WARNING, (
            "The exhaustion record must log at warning level."
        )
    assert captured == snapshot, (
        "Warnings must expose bounded fixed fields for retries and exhaustion."
    )
    assert str(tmp_path) not in caplog.text, (
        "Retry logs must not include journal paths."
    )
    assert "Private note" not in caplog.text, "Retry logs must not disclose notes."
    assert "task-1" not in caplog.text, "Retry logs must not disclose task identifiers."
    assert (
        after[f"sidecar_retry.{scenario.operation_name}.retry"]
        == before[f"sidecar_retry.{scenario.operation_name}.retry"]
        + expected_attempts
        - 1
    ), "Retried attempts must increment the bounded retry counter."
    assert after[f"sidecar_retry.{scenario.operation_name}.exhausted"] == before[
        f"sidecar_retry.{scenario.operation_name}.exhausted"
    ] + int(scenario.exhausts), (
        "Only exhausted initialization may increment the exhausted counter."
    )


def test_sidecar_retry_diagnostics_recorders_are_isolated() -> None:
    """Each owned recorder keeps independent bounded retry counters."""
    first = database.SidecarRetryDiagnostics()
    second = database.SidecarRetryDiagnostics()
    first.record("upgrade_annotations", "retry")
    assert first.snapshot()["sidecar_retry.upgrade_annotations.retry"] == 1, (
        "Recording on one recorder must increment its own counter."
    )
    assert second.snapshot()["sidecar_retry.upgrade_annotations.retry"] == 0, (
        "Recording on one recorder must not affect an independent recorder."
    )
