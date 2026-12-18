"""Check bounded confirmed-idle reads and their diagnostic contract."""

import asyncio
import json
import logging
import typing as typ
from unittest import mock

import pytest

from ishiban import diagnostics, native_status_reader, session_status

if typ.TYPE_CHECKING:
    from cmd_mox import CmdMox


@pytest.mark.asyncio
async def test_confirmed_idle_status_separates_leading_dash_session_id(
    cmd_mox: CmdMox,
) -> None:
    """An opaque session ID must not be parsed as a Lody option."""
    cmd_mox.mock("lody").with_args(
        "session", "status", "--workspace", "leynos", "--json", "--", "-s1"
    ).returns(
        stdout=json.dumps({
            "ok": True,
            "sessionId": "-s1",
            "status": {"type": "idle"},
            "activeTurn": None,
        })
    )
    result = await session_status.read_confirmed_idle_status("leynos", "-s1")
    assert result is True, "The full leading-dash ID must reach the status reader."


@pytest.mark.asyncio
async def test_confirmed_idle_status_honours_shared_semaphore(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent status probes cannot exceed the supplied Lody budget."""
    active = 0
    peak = 0

    async def read(_workspace: str, session_id: str, _executable: str) -> bytes:
        """Yield during each status read to expose overlapping invocations.

        Returns
        -------
        bytes
            A valid idle status for the requested identity.
        """
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0)
        active -= 1
        return json.dumps({
            "ok": True,
            "sessionId": session_id,
            "status": {"type": "idle"},
        }).encode()

    monkeypatch.setattr(session_status, "_read_status", read)
    semaphore = asyncio.Semaphore(1)
    results = await asyncio.gather(
        *(
            session_status.read_confirmed_idle_status(
                "leynos", session_id, semaphore=semaphore
            )
            for session_id in ("one", "two", "three")
        )
    )
    assert results == [True, True, True], "Every queued status read must complete."
    assert peak == 1, "The shared semaphore must cap concurrent children."


@pytest.mark.asyncio
async def test_confirmed_idle_status_reports_bounded_failure_category(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A failed probe remains unavailable and emits only a fixed category."""
    private_id = "DO_NOT_LOG_SESSION_ID"

    async def fail(_workspace: str, _session_id: str, _executable: str) -> bytes:
        """Simulate a bounded Lody deadline without leaking an identity.

        Raises
        ------
        TimeoutError
            The simulated status probe has exceeded its deadline.
        """
        await asyncio.sleep(0)
        raise TimeoutError(private_id)

    monkeypatch.setattr(session_status, "_read_status", fail)
    with caplog.at_level(logging.WARNING, logger=session_status.__name__):
        result = await session_status.read_confirmed_idle_status("leynos", private_id)
    assert result is None, "A failed probe cannot confirm an idle status."
    diagnostics.get_logger("root").flush_handlers()
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "Confirmed idle status unavailable category=deadline" in message
        for message in messages
    ), "The warning must name a bounded failure category."
    assert all(private_id not in message for message in messages), (
        "Diagnostics must not contain the session ID or exception text."
    )


@pytest.mark.asyncio
async def test_malformed_native_status_reports_protocol_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A malformed status payload must not be misclassified as unavailable."""
    monkeypatch.setattr(
        native_status_reader,
        "read_json_value",
        mock.AsyncMock(return_value=b"{"),
    )
    outcome = await native_status_reader.read_native_status_outcome("leynos", "s1")
    assert outcome.status is None, (
        "A malformed status payload must yield no verified membership."
    )
    assert outcome.failure_category == "protocol", (
        "Malformed status JSON is a protocol failure, not an unavailable read."
    )
