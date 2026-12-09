"""Prove failure and malformed CLI output cannot leak private sentinels."""

import dataclasses as dc
import json
import logging
import typing as typ

import pytest
from cmd_mox import Response
from diagnostic_assertions import assert_warning_contract

from ishiban.lazy_activity import LazyActivity
from ishiban.session_show import SessionShowReader

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from cmd_mox import CmdMox

AUTH_SENTINEL = "auth-like-DO_NOT_LOG_abcdefghijklmnop"
TRANSCRIPT = "assistant-DO_NOT_LOG_TRANSCRIPT"
SESSION_ID = "sess-DO-NOT-LOG-IDENTITY"
SENTINELS = (AUTH_SENTINEL, TRANSCRIPT, SESSION_ID)
SENTINEL_TEXT = "\n".join(SENTINELS)
PROTOCOL_MESSAGE = "Lody metadata unavailable category=protocol"
NEGATIVE_MESSAGE = "Lody metadata unavailable category=negative"


@dc.dataclass(frozen=True, slots=True)
class _Reader:
    """Expose one bounded reader through an awaitable read and close pair."""

    read: cabc.Callable[[str, int], cabc.Awaitable[object | None]]
    close: cabc.Callable[[], cabc.Awaitable[None]]


def _session_show_reader() -> _Reader:
    """Build the shared session-show reader and its owned close method.

    Returns
    -------
    _Reader
        A reader bound to workspace ``w1``.
    """
    reader = SessionShowReader("w1", "w1")
    return _Reader(read=reader.read, close=reader.close)


def _lazy_activity_reader() -> _Reader:
    """Build the lazy observation service and its owned close method.

    Returns
    -------
    _Reader
        A service bound to workspace ``w1``.
    """
    service = LazyActivity("w1", "w1")
    return _Reader(read=service.read, close=service.close)


def _failed_child() -> Response:
    """Return a failed child whose channels contain every sentinel.

    Returns
    -------
    Response
        Nonzero exit with sentinel text on both stdout and stderr.
    """
    return Response(stdout=SENTINEL_TEXT, stderr=SENTINEL_TEXT, exit_code=1)


def _malformed_child() -> Response:
    """Return malformed JSON whose channels contain every sentinel.

    Returns
    -------
    Response
        A truncated JSON object polluted with sentinel text.
    """
    return Response(stdout='{"broken":' + SENTINEL_TEXT, stderr=SENTINEL_TEXT)


def _negative_show() -> Response:
    """Return a well-formed show rejection that embeds every sentinel.

    Returns
    -------
    Response
        A decodable envelope whose fields and stderr carry sentinel text.
    """
    payload = {
        "ok": False,
        "workspace": {"id": AUTH_SENTINEL},
        "session": {"id": SESSION_ID, "agentType": TRANSCRIPT},
        "latestHistoryAt": None,
        "error": SENTINEL_TEXT,
    }
    return Response(stdout=json.dumps(payload), stderr=SENTINEL_TEXT)


@dc.dataclass(frozen=True, slots=True)
class _Case:
    """Describe one sentinel-bearing response and its allowed diagnostic."""

    label: str
    reader: cabc.Callable[[], _Reader]
    response: cabc.Callable[[], Response]
    owner: str
    message: str


CASES = (
    _Case(
        "show-failed",
        _session_show_reader,
        _failed_child,
        "ishiban.cached_lody_reads",
        PROTOCOL_MESSAGE,
    ),
    _Case(
        "show-malformed",
        _session_show_reader,
        _malformed_child,
        "ishiban.cached_lody_reads",
        PROTOCOL_MESSAGE,
    ),
    _Case(
        "show-negative",
        _session_show_reader,
        _negative_show,
        "ishiban.session_show",
        NEGATIVE_MESSAGE,
    ),
    _Case(
        "activity-failed",
        _lazy_activity_reader,
        _failed_child,
        "ishiban.cached_lody_reads",
        PROTOCOL_MESSAGE,
    ),
    _Case(
        "activity-malformed",
        _lazy_activity_reader,
        _malformed_child,
        "ishiban.cached_lody_reads",
        PROTOCOL_MESSAGE,
    ),
)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.label)
@pytest.mark.asyncio
async def test_rejection_redacts_every_sentinel(
    cmd_mox: CmdMox, caplog: pytest.LogCaptureFixture, case: _Case
) -> None:
    """Each rejection path logs its one allowed category and no sentinel."""
    cmd_mox.spy("lody").runs(lambda _invocation: case.response())
    reader = case.reader()
    try:
        with caplog.at_level(logging.WARNING, logger="ishiban"):
            assert await reader.read(SESSION_ID, 1) is None, (
                "A rejected response must remain unavailable."
            )
    finally:
        await reader.close()

    assert_warning_contract(caplog, [(case.owner, case.message)], secrets=SENTINELS)


@pytest.mark.asyncio
async def test_lazy_activity_bounded_rejection_is_silent(
    cmd_mox: CmdMox, caplog: pytest.LogCaptureFixture
) -> None:
    """A wrong protocol version returns no result and emits no diagnostic."""
    payload = {
        "ok": True,
        "version": 2,
        "workspaceId": "w1",
        "session": {
            "sessionId": SESSION_ID,
            "title": TRANSCRIPT,
            "state": "running",
            "source": "persisted",
            "freshness": "synced",
        },
    }
    cmd_mox.spy("lody").runs(lambda _invocation: Response(stdout=json.dumps(payload)))
    service = LazyActivity("w1", "w1")
    try:
        with caplog.at_level(logging.WARNING, logger="ishiban"):
            assert await service.read(SESSION_ID, 1) is None, (
                "An unsupported protocol version must be rejected."
            )
    finally:
        await service.close()

    assert_warning_contract(caplog, [], secrets=SENTINELS)
