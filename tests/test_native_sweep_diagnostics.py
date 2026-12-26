"""Check fixed, identity-free diagnostics on the native probe path."""

import asyncio
import logging
from unittest import mock

import pytest
from quiet_poll_support import probe_all
from test_collector_enrichment import _catalogue_entry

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
async def test_native_probes_report_each_fixed_failure_category_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Each failed probe warns once with its category and no identity."""
    sweeper = LiveBackgroundSweeper("workspace", "lody", BackgroundTaskTracker())
    sweeper.note_catalogue({
        f"private-{kind}": _catalogue_entry(f"private-{kind}")
        for kind in FAILURE_CATEGORIES
    })
    with (
        mock.patch.object(
            native_status_reader, "read_json_value", side_effect=_read_failure
        ),
        caplog.at_level(logging.WARNING, logger="ishiban.live_background_probe"),
    ):
        changed = await probe_all(sweeper, mock.AsyncMock())
    assert changed == 0, "Failed reads cannot alter background membership."
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == "ishiban.live_background_probe"
    ]
    assert sorted(warnings) == sorted(
        f"Native background probe unavailable category={kind}"
        for kind in FAILURE_CATEGORIES
    ), "Each category needs one bounded warning."
    assert all("private-" not in message for message in warnings), (
        "Sweep diagnostics cannot include session identifiers."
    )


@pytest.mark.asyncio
async def test_native_failure_categories_survive_later_persistence_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Report a failed probe before a later probe's storage fault escapes."""
    failed_probe = asyncio.Event()
    sweeper = LiveBackgroundSweeper("workspace", "lody", BackgroundTaskTracker())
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
    sweeper.note_catalogue({
        "private-deadline": _catalogue_entry("private-deadline"),
        entry.session_id: entry,
    })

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
        await probe_all(sweeper, fail_persist)
    warnings = [record.getMessage() for record in caplog.records]
    assert "Native background probe unavailable category=deadline" in warnings, (
        "The warning must report the deadline failure without IDs."
    )
    assert all("private-" not in message for message in warnings), (
        "A probe warning cannot expose session IDs or exception text."
    )
