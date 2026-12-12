"""Check fixed aggregate diagnostics on the scheduled native sweep path."""

import asyncio
import logging
from unittest import mock

import pytest
from test_live_background_regressions import _recent_session

from ishiban import live_background_probe
from ishiban.background_tasks import BackgroundTaskTracker
from ishiban.live_background_probe import LiveBackgroundSweeper
from ishiban.protocol import ProtocolError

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
    category = command[3].removeprefix("private-")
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
            live_background_probe, "read_json_value", side_effect=_read_failure
        ),
        caplog.at_level(logging.WARNING, logger="ishiban.live_background_probe"),
    ):
        changed = await sweeper.sweep_once(mock.AsyncMock())
    assert changed == 0, "Failed reads cannot alter background membership."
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
