"""Lody diagnostic lines are reported, bounded and kept out of the journal."""

import json
import sqlite3
import typing as typ

import pytest
from hypothesis import given
from hypothesis import strategies as st
from sqlalchemy.exc import OperationalError

from ishiban.observer_diagnostics import (
    RECORD_INTERVAL_SECONDS,
    ObserverErrorRecorder,
    UpstreamObserverError,
    observer_error_summary,
)
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    from ishiban.storage import Store

RATE_LIMITED = json.dumps({
    "type": "error",
    "error": 'Streams sync failed: server_error ({"requestId":"r-1","status":429})',
}).encode()


class _HealthLog:
    """Record collector health writes, optionally failing them."""

    def __init__(self) -> None:
        """Start with no writes and storage available."""
        self.writes: list[tuple[str, int, str | None]] = []
        self.is_unavailable = False

    async def health(self, state: str, generation: int, error: str | None) -> int:
        """Record one write or fail it like an unavailable database.

        Returns
        -------
        int
            A cursor after the recorded writes.

        Raises
        ------
        OperationalError
            When storage is configured as unavailable.
        """
        if self.is_unavailable:
            raise OperationalError("health", {}, sqlite3.OperationalError())
        self.writes.append((state, generation, error))
        return len(self.writes)


def _recorder(log: _HealthLog, *readings: float) -> ObserverErrorRecorder:
    """Return a recorder for generation 7 whose clock yields ``readings``.

    Returns
    -------
    ObserverErrorRecorder
        A recorder reading one clock value per diagnostic.
    """
    return ObserverErrorRecorder(typ.cast("Store", log), 7, iter(readings).__next__)


def test_summary_keeps_only_the_headline() -> None:
    """Request identifiers in Lody's context never reach collector health."""
    summary = observer_error_summary(RATE_LIMITED)
    assert summary == "Lody observer error: Streams sync failed: server_error", (
        "Only the text before the parenthesized context is kept."
    )


@pytest.mark.parametrize(
    "line",
    [
        b'{"version":1,"type":"error","error":"versioned"}',
        b'{"type":"snapshot","error":"not a diagnostic"}',
        b'{"type":"error"}',
        b"not json",
    ],
)
def test_other_records_are_left_for_the_protocol_decoder(line: bytes) -> None:
    """Versioned, foreign or malformed records still face strict decoding."""
    assert observer_error_summary(line) is None, "Only Lody diagnostics qualify."


@given(message=st.text(max_size=2000))
def test_summary_is_bounded(message: str) -> None:
    """Any diagnostic text yields a short, single headline."""
    line = json.dumps({"type": "error", "error": message}).encode()
    summary = observer_error_summary(line)
    assert summary is not None, "Every unversioned error line is a diagnostic."
    assert len(summary) <= len("Lody observer error: ") + 200, "Summary is bounded."


@pytest.mark.asyncio
async def test_health_is_recorded_at_most_once_a_minute() -> None:
    """A burst of room failures writes one health event per interval."""
    log = _HealthLog()
    recorder = _recorder(log, 0.0, RECORD_INTERVAL_SECONDS - 1, RECORD_INTERVAL_SECONDS)
    absorbed = [
        await recorder.absorb(RATE_LIMITED, is_following=is_following)
        for is_following in (False, True, True)
    ]
    headline = "Lody observer error: Streams sync failed: server_error"
    assert absorbed == [True, True, True], "Every diagnostic line is consumed."
    assert log.writes == [
        ("connecting", 7, headline),
        ("following", 7, headline),
    ], "Health keeps the current state and is written once per interval."


@pytest.mark.asyncio
async def test_session_records_are_not_absorbed() -> None:
    """A v1 envelope passes through without a health write."""
    log = _HealthLog()
    line = b'{"version":1,"type":"ready","streamId":"s","sequence":1}'
    assert not await _recorder(log, 0.0).absorb(line, is_following=True), (
        "Envelopes must reach the protocol decoder."
    )
    assert not log.writes, "No health is written for ordinary records."


@pytest.mark.asyncio
async def test_unavailable_storage_does_not_end_the_stream() -> None:
    """A failed diagnostic health write is logged, not raised."""
    log = _HealthLog()
    log.is_unavailable = True
    assert await _recorder(log, 0.0).absorb(RATE_LIMITED, is_following=True), (
        "The diagnostic is still consumed when health cannot be written."
    )


@pytest.mark.asyncio
async def test_exit_after_a_lody_error_names_the_refusal() -> None:
    """An exit that follows an error record is an upstream refusal."""
    recorder = _recorder(_HealthLog(), 0.0)
    plain = recorder.exit_error("Observer exited.")
    assert type(plain) is ProtocolError, "A bare exit stays a plain protocol error."
    assert str(plain) == "Observer exited.", "A bare exit keeps its message."
    await recorder.absorb(RATE_LIMITED, is_following=True)
    refused = recorder.exit_error("Observer exited.")
    assert isinstance(refused, UpstreamObserverError), "Backoff must see the refusal."
    assert str(refused) == (
        "Lody observer error: Streams sync failed: server_error; observer exited."
    ), "Collector health names Lody's headline, not the request detail."
