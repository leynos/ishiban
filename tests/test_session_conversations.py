"""Prove the publication fence around the history and turn-evidence join."""

import asyncio
import typing as typ
from unittest import mock

import pytest
import storage_support
from falcon import asgi, testing
from session_history_support import child_reader, observe_newer, visible_history

from ishiban.domain import StorageUnavailableError, Turn
from ishiban.history_facts import (
    HistoryAuthor,
    HistoryMessage,
    SessionHistory,
    TurnEvidence,
)
from ishiban.session_conversations import Conversation, SessionConversations
from ishiban.session_history_api import SessionHistoryResource
from ishiban.session_read_results import ReadEvents, ReadResult, ReadStatus

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from ishiban.session_history import SessionHistoryReader
    from ishiban.storage import Store

HISTORY = SessionHistory(
    "child",
    1,
    (
        HistoryMessage(
            0, "m", "assistant", "Private prose", author=HistoryAuthor(turn_id="t1")
        ),
    ),
)
EVIDENCE = TurnEvidence({"t1": Turn("t1", "completed")}, [])


async def _replace_connection(store: Store, _session_id: str) -> None:
    """Open a new connection, which retires replies read over the old one."""
    await store.begin_generation()


async def _read_child(
    path: Path, turns: mock.Mock, events: ReadEvents
) -> tuple[ReadResult[Conversation], int]:
    """Read the seeded child through the service alone.

    Returns
    -------
    tuple[ReadResult[Conversation], int]
        The outcome and the revision that was asked for.
    """
    load = mock.AsyncMock(return_value=HISTORY)
    async with storage_support.opened_store(path) as store:
        reader, revision = await child_reader(store, load)
        service = SessionConversations(reader, turns, events=events)
        return await service.read("child", revision), revision


@pytest.mark.asyncio
async def test_conversation_needs_no_http_adapter(tmp_path: Path) -> None:
    """The service joins the visible turn IDs to their retained facts."""
    turns = mock.Mock(read=mock.AsyncMock(return_value=EVIDENCE))
    result, revision = await _read_child(tmp_path, turns, ReadEvents())
    assert result.value == Conversation(HISTORY, EVIDENCE), "Join both reads."
    turns.read.assert_awaited_once_with("child", revision, frozenset({"t1"}))


@pytest.mark.asyncio
async def test_unreadable_turns_withhold_the_conversation(tmp_path: Path) -> None:
    """A storage fault is reported once and publishes no partial value."""
    fault = StorageUnavailableError()
    turns = mock.Mock(read=mock.AsyncMock(side_effect=fault))
    report = mock.Mock()
    result, _ = await _read_child(tmp_path, turns, ReadEvents(evidence_failure=report))
    assert (result.status, result.value) == (ReadStatus.UNAVAILABLE, None), (
        "Publish nothing without the turn facts."
    )
    report.assert_called_once_with("w1", "child", fault)


DISTURBANCES = pytest.mark.parametrize(
    ("disturb", "reason"),
    [
        pytest.param(observe_newer, "evidence", id="selection-changed"),
        pytest.param(_replace_connection, "generation", id="connection-replaced"),
    ],
)


async def _disturbed_service(
    store: Store, disturb: cabc.Callable[[Store, str], cabc.Awaitable[None]]
) -> tuple[SessionHistoryReader, SessionConversations, int]:
    """Build a service whose selection is disturbed while turns are read.

    Returns
    -------
    tuple[SessionHistoryReader, SessionConversations, int]
        The reader, the service and the revision to select.
    """
    reader, revision = await child_reader(
        store, mock.AsyncMock(return_value=visible_history("child", "Old prose"))
    )

    async def join(session_id: str, *_scope: object) -> TurnEvidence:
        """Change the selection before the retained turns arrive.

        Returns
        -------
        TurnEvidence
            Facts that must not be published.
        """
        await disturb(store, session_id)
        return EVIDENCE

    service = SessionConversations(reader, mock.Mock(read=join), events=ReadEvents())
    return reader, service, revision


@DISTURBANCES
@pytest.mark.asyncio
async def test_change_during_the_join_reaches_no_caller(
    tmp_path: Path,
    disturb: cabc.Callable[[Store, str], cabc.Awaitable[None]],
    reason: str,
) -> None:
    """The service returns no value for a superseded selection."""
    async with storage_support.opened_store(tmp_path) as store:
        _, service, revision = await _disturbed_service(store, disturb)
        result = await service.read("child", revision)
    assert (result.status, result.value, result.reason) == (
        ReadStatus.STALE,
        None,
        reason,
    ), "Fence the joined result."


@DISTURBANCES
@pytest.mark.asyncio
async def test_change_during_the_join_reaches_no_response(
    tmp_path: Path,
    disturb: cabc.Callable[[Store, str], cabc.Awaitable[None]],
    reason: str,
) -> None:
    """The route answers 409 without the superseded prose."""
    async with storage_support.opened_store(tmp_path) as store:
        reader, service, revision = await _disturbed_service(store, disturb)
        app = asgi.App()
        app.add_route("/history", SessionHistoryResource(reader, service))
        async with testing.ASGIConductor(app) as client:
            response = await client.get(
                "/history",
                params={
                    "workspaceId": "w1",
                    "sessionId": "child",
                    "revision": str(revision),
                },
            )
    assert response.status_code == 409, f"Report the changed {reason}."
    assert "Old prose" not in response.text, "Publish no superseded prose."


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["evidence", "confirmation"])
async def test_deadline_covers_the_publication_fence(stage: str) -> None:
    """Never publish the loaded history if either remaining operation stalls."""
    history = ReadResult(ReadStatus.AVAILABLE, 7, HISTORY)
    reader = mock.Mock(
        workspace_id="w1",
        deadline_seconds=0,
        read=mock.AsyncMock(return_value=history),
        confirm=mock.AsyncMock(return_value=history),
    )
    turns = mock.Mock(read=mock.AsyncMock(return_value=EVIDENCE))

    async def stall(*_args: object) -> None:
        """Yield to the zero deadline at exactly the selected operation."""
        await asyncio.Event().wait()

    blocked = mock.AsyncMock(side_effect=stall)
    if stage == "evidence":
        turns.read = blocked
    else:
        reader.confirm = blocked
    report = mock.Mock()
    service = SessionConversations(
        reader, turns, events=ReadEvents(history_failure=report)
    )
    async with asyncio.timeout(1):
        result = await service.read("child", 7)
    blocked.assert_awaited_once()
    assert result == ReadResult(ReadStatus.UNAVAILABLE, 7, reason="deadline"), (
        "Discard the conversation and retain the requested revision."
    )
    report.assert_called_once_with("w1", "child", mock.ANY)
