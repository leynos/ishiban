"""Check bounded confirmed-idle reads and their diagnostic contract."""

import asyncio
import json
import logging
import typing as typ
from unittest import mock

import pytest

from ishiban import diagnostics, native_status_reader, session_status
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    from cmd_mox import CmdMox

    from ishiban.read_failure import ProbeFailureCategory


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            {
                "ok": True,
                "sessionId": "s1",
                "status": {"type": "idle"},
                "activeTurn": None,
            },
            True,
        ),
        (
            {
                "ok": True,
                "sessionId": "s1",
                "status": {"type": "idle"},
                "activeTurn": {"id": "t1"},
            },
            False,
        ),
        (
            {
                "ok": True,
                "sessionId": "s1",
                "status": {"type": "running"},
                "activeTurn": None,
            },
            False,
        ),
        (
            {"ok": True, "sessionId": "other", "status": {"type": "idle"}},
            None,
        ),
    ],
)
def test_decode_confirmed_idle_status(
    payload: dict[str, object], *, expected: bool | None
) -> None:
    """Decode confirmed idle status strictly by matching session ID."""
    raw = json.dumps(payload).encode()
    outcome = session_status.decode_confirmed_idle_status(raw, expected_session_id="s1")
    assert outcome.is_idle is expected, (
        "Idle confirmation requires matching sessionId, idle status, and no activeTurn."
    )
    if expected is None:
        assert outcome.failure_category == "unavailable", (
            "A valid response for another session must report unavailable."
        )
    else:
        assert outcome.failure_category is None, (
            "A decoded matching status must report no failure category."
        )


def test_decode_confirmed_idle_status_reports_protocol_for_malformed_json() -> None:
    """Malformed status output reports a protocol failure through the outcome."""
    outcome = session_status.decode_confirmed_idle_status(
        b'{"ok": true, "sessionId":', expected_session_id="s1"
    )
    assert outcome.is_idle is None, "A broken frame cannot confirm idle status."
    assert outcome.failure_category == "protocol", (
        "Malformed JSON must map to the protocol failure category."
    )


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
    assert result.is_idle is True, "The full leading-dash ID must reach the reader."
    assert result.failure_category is None, "A confirmed idle read reports no failure."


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
    assert [outcome.is_idle for outcome in results] == [True, True, True], (
        "Every queued status read must complete as confirmed idle."
    )
    assert all(outcome.failure_category is None for outcome in results), (
        "Successful status reads must not report failure categories."
    )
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
    assert result.is_idle is None, "A failed probe cannot confirm an idle status."
    assert result.failure_category == "deadline", (
        "The typed outcome must expose the fixed failure category."
    )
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
@pytest.mark.parametrize(
    ("failure", "expected_category"),
    [
        (OSError("unavailable"), "cli"),
        (TimeoutError("deadline"), "deadline"),
        (ProtocolError("bad frame"), "protocol"),
    ],
)
async def test_confirmed_idle_status_exposes_transport_failure_categories(
    monkeypatch: pytest.MonkeyPatch,
    failure: BaseException,
    expected_category: ProbeFailureCategory,
) -> None:
    """Transport failures must surface their fixed category through the outcome."""

    async def fail(_workspace: str, _session_id: str, _executable: str) -> bytes:
        """Raise the supplied transport failure for one bounded status read."""
        await asyncio.sleep(0)
        raise failure

    monkeypatch.setattr(session_status, "_read_status", fail)
    result = await session_status.read_confirmed_idle_status("leynos", "s1")
    assert result.is_idle is None, "A transport failure cannot confirm idle status."
    assert result.failure_category == expected_category, (
        "The typed outcome must distinguish each transport failure category."
    )


@pytest.mark.asyncio
async def test_confirmed_idle_status_malformed_payload_reports_protocol_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Malformed status JSON must be a protocol failure, not unavailable."""
    monkeypatch.setattr(
        session_status,
        "_read_status",
        mock.AsyncMock(return_value=b"{"),
    )
    result = await session_status.read_confirmed_idle_status("leynos", "s1")
    assert result.is_idle is None, "A malformed payload cannot confirm idle status."
    assert result.failure_category == "protocol", (
        "Malformed JSON must map to the protocol failure category."
    )


@pytest.mark.asyncio
async def test_confirmed_idle_status_foreign_payload_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A valid status for another session cannot answer this identity."""
    monkeypatch.setattr(
        session_status,
        "_read_status",
        mock.AsyncMock(
            return_value=json.dumps({
                "ok": True,
                "sessionId": "other",
                "status": {"type": "idle"},
            }).encode()
        ),
    )
    result = await session_status.read_confirmed_idle_status("leynos", "s1")
    assert result.is_idle is None, "A foreign status cannot confirm idle status."
    assert result.failure_category == "unavailable", (
        "A mismatched session response must be classified as unavailable."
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
