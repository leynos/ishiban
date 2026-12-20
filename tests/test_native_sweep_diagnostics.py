"""Check fixed aggregate diagnostics on the scheduled native sweep path."""

import asyncio
import logging
from unittest import mock

import pytest
from diagnostic_assertions import drain
from test_live_background_regressions import _recent_session

from ishiban import native_status_reader
from ishiban.background_tasks import BackgroundTaskTracker
from ishiban.domain import CatalogueEntry, NativeUpdate
from ishiban.live_background_probe import LiveBackgroundSweeper
from ishiban.protocol import ProtocolError
from ishiban.storage.collector_boundary import StorageUnavailableError

FAILURE_CATEGORIES = ("deadline", "protocol", "cli", "unavailable")


async def _read_failure(command: tuple[str, ...], _options: object) -> bytes:
    """Return unusable status or raise one bounded read failure.

    Returns
    -------
    bytes
        Unusable status JSON when the command itself succeeds.

    Raises
    ------
    TimeoutError
        The synthetic deadline case.
    ProtocolError
        The synthetic protocol case.
    OSError
        The synthetic command case.
    """
    await asyncio.sleep(0)
    category = command[-1].removeprefix("private-")
    match category:
        case "deadline":
            message = "private deadline"
            raise TimeoutError(message)
        case "protocol":
            message = "private protocol"
            raise ProtocolError(message)
        case "cli":
            message = "private command"
            raise OSError(message)
        case _:
            return b'{"ok":false,"sessionId":"private-unavailable"}'


@pytest.mark.asyncio
async def test_scheduled_native_sweep_reports_each_fixed_failure_category_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One bounded sweep distinguishes failures without warning per session."""
    now_ms = 2_000_000_000_000
    sweeper = LiveBackgroundSweeper(
        "workspace", "lody", BackgroundTaskTracker(), clock_ms=lambda: now_ms
    )
    sweeper.note_catalogue(
        [_recent_session(f"private-{kind}", now_ms) for kind in FAILURE_CATEGORIES],
        {},
    )
    with (
        mock.patch.object(
            native_status_reader, "read_json_value", side_effect=_read_failure
        ),
        caplog.at_level(logging.WARNING, logger="ishiban.live_background_probe"),
    ):
        changed = await sweeper.sweep_once(mock.AsyncMock())
    assert changed == 0, "Failed reads cannot alter background membership."
    drain()
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == "ishiban.live_background_probe"
    ]
    assert sorted(warnings) == sorted(
        f"Native background sweep probes unavailable category={kind} count=1"
        for kind in FAILURE_CATEGORIES
    ), "Each category needs one bounded aggregate warning."
    assert all("private-" not in message for message in warnings), (
        "Sweep diagnostics cannot include session identifiers."
    )


@pytest.mark.asyncio
async def test_native_failure_categories_survive_later_persistence_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Report failed probes before a sibling's storage fault escapes the sweep."""
    now_ms = 2_000_000_000_000
    failed_probe = asyncio.Event()
    sweeper = LiveBackgroundSweeper(
        "workspace", "lody", BackgroundTaskTracker(), clock_ms=lambda: now_ms
    )
    entry = CatalogueEntry(
        session_id="private-persist",
        machine_id="m1",
        title="Private task",
        archived=False,
        repo_full_name=None,
        branch_name=None,
        pull_requests=[],
        stage="planning",
        stage_reason="No PR.",
    )
    sweeper.note_catalogue(
        [
            _recent_session("private-deadline", now_ms),
            _recent_session("private-persist", now_ms),
        ],
        {entry.session_id: entry},
    )

    async def read(command: tuple[str, ...], options: object) -> bytes:
        """Finish the failed probe before permitting the persistence fault.

        Returns
        -------
        bytes
            A valid active status for the member that reaches persistence.
        """
        if command[-1] == "private-deadline":
            try:
                return await _read_failure(command, options)
            finally:
                failed_probe.set()
        await failed_probe.wait()
        return (
            b'{"ok":true,"sessionId":"private-persist","status":{"type":"idle"},'
            b'"liveStatus":{"state":"running","source":"machine"}}'
        )

    async def fail_persist(_entry: NativeUpdate) -> None:
        """Raise a retryable storage fault after a status probe succeeds.

        Raises
        ------
        StorageUnavailableError
            The simulated journal write is unavailable.
        """
        await asyncio.sleep(0)
        raise StorageUnavailableError

    with (
        mock.patch.object(native_status_reader, "read_json_value", side_effect=read),
        caplog.at_level(logging.WARNING, logger="ishiban.live_background_probe"),
        pytest.raises(StorageUnavailableError),
    ):
        await sweeper.sweep_once(fail_persist)
    drain()
    warnings = [record.getMessage() for record in caplog.records]
    assert (
        "Native background sweep probes unavailable category=deadline count=1"
        in warnings
    ), "The aggregate warning must count deadline failures without IDs."
    assert all("private-" not in message for message in warnings), (
        "A probe warning cannot expose session IDs or exception text."
    )
