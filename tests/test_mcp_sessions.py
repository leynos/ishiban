"""Verify the session MCP surface keeps the existing read fences."""

import asyncio
import typing as typ
from types import SimpleNamespace
from unittest import mock

import msgspec
import pytest

from ishiban.activity_resolution import ActivityBatch
from ishiban.batch_activity_api import MAX_ACTIVITY_FRAME_BYTES, _encode_frame
from ishiban.domain import AgentDetails, Turn
from ishiban.history_facts import HistoryMessage, SessionHistory, TurnEvidence
from ishiban.mcp_contract import Tool, ToolError
from ishiban.mcp_sessions import SessionBindings, session_tools
from ishiban.session_conversations import Conversation
from ishiban.session_read_results import ReadResult, ReadStatus
from ishiban.storage.session_queries import captured_projection

if typ.TYPE_CHECKING:
    from ishiban.activity_resolution import ActivityResolver
    from ishiban.mcp_contract import Frame
    from ishiban.pull_request_details import PullRequestTitles
    from ishiban.session_conversations import SessionConversations
    from ishiban.session_history import SessionHistoryReader
    from ishiban.session_reads import SessionReads
    from ishiban.storage import Store
    from ishiban.storage.session_queries import CapturedProjection


def _tools(
    **overrides: object,
) -> dict[str, Tool]:
    """Bind fake ports and index the published tools by name.

    Returns
    -------
    dict[str, Tool]
        Every MCP session tool keyed by its stable name.
    """
    values: dict[str, object] = {
        "reads": SimpleNamespace(),
        "store": SimpleNamespace(),
        "activity": SimpleNamespace(),
        "history": SimpleNamespace(),
        "conversations": SimpleNamespace(),
        "titles": SimpleNamespace(),
    }
    values.update(overrides)
    bindings = SessionBindings(
        reads=typ.cast("SessionReads", values["reads"]),
        store=typ.cast("Store", values["store"]),
        activity=typ.cast("ActivityResolver[CapturedProjection]", values["activity"]),
        history=typ.cast("SessionHistoryReader", values["history"]),
        conversations=typ.cast("SessionConversations", values["conversations"]),
        titles=typ.cast("PullRequestTitles", values["titles"]),
    )
    return {tool.name: tool for tool in session_tools(bindings)}


def _assert_closed(schema: Frame) -> None:
    """Assert this schema object rejects unknown properties recursively."""
    assert schema["additionalProperties"] is False, "Every object is closed."
    properties = schema.get("properties", {})
    if isinstance(properties, dict):
        for value in properties.values():
            _assert_schema_children(value)


def _assert_schema_children(value: object) -> None:
    """Visit nested object and array-item schemas for closed checks."""
    if not isinstance(value, dict):
        return
    if value.get("type") == "object":
        _assert_closed(typ.cast("Frame", value))
    _assert_schema_children(value.get("items"))


def test_tool_contracts_are_closed_and_refresh_commands_are_marked() -> None:
    """Verify closed schemas and explicit refresh write declarations."""
    tools = _tools()

    expected_tool_names = {
        "session_activity",
        "session_activity_batch",
        "session_recency_batch",
        "session_agent",
        "session_pull_requests",
        "session_pull_requests_batch",
        "refresh_session_pull_requests",
        "refresh_session_pull_requests_batch",
        "session_history",
        "refresh_session_history",
    }
    assert set(tools) == expected_tool_names, "Expose the session MCP surface."
    write_tool_names = {
        "refresh_session_pull_requests",
        "refresh_session_pull_requests_batch",
        "refresh_session_history",
    }
    assert {name for name, tool in tools.items() if tool.writes} == write_tool_names, (
        "Only explicit cache refresh commands are marked as writes."
    )
    for tool in tools.values():
        _assert_closed(tool.schema)


class _BatchActivity:
    """Record a bounded activity batch without starting provider work."""

    workspace_id = "workspace"

    def __init__(
        self, projections: dict[str, CapturedProjection] | None = None
    ) -> None:
        """Start with no recorded batch request and optional projections."""
        self.requested: list[str] = []
        self.projections = projections or {}

    async def prepare_batch(self, session_ids: list[str]) -> ActivityBatch[object]:
        """Mark all supplied IDs immediate to model missing sessions.

        Returns
        -------
        ActivityBatch[object]
            A batch with one null result per requested identity.
        """
        self.requested = session_ids
        if self.projections:
            return ActivityBatch(pending=session_ids)
        return ActivityBatch(immediate=session_ids)

    async def resolve_and_remember_activity(self, session_id: str) -> SimpleNamespace:
        """Return the projection registered for one pending test member.

        Returns
        -------
        SimpleNamespace
            The captured projection for the selected session.
        """
        return SimpleNamespace(projection=self.projections[session_id])


@pytest.mark.asyncio
async def test_activity_batch_deduplicates_and_keeps_missing_members() -> None:
    """Keep one result per unique raw identity in first-seen order."""
    activity = _BatchActivity()
    tool = _tools(activity=activity)["session_activity_batch"]

    result = await tool.invoke({"sessionIds": ["s1", "s1", "s2"]})

    assert activity.requested == ["s1", "s2"], "Keep first-seen identity order."
    frames = typ.cast("list[Frame]", result["results"])
    assert [frame["sessionId"] for frame in frames] == ["s1", "s2"], (
        "Return one frame for each unique requested identity."
    )
    assert all(frame["session"] is None for frame in frames), (
        "Retain unavailable members in the result batch."
    )


@pytest.mark.asyncio
async def test_activity_batch_rejects_unbounded_input_before_reading() -> None:
    """Reject a ninth member before the activity resolver sees the batch."""
    activity = _BatchActivity()
    tool = _tools(activity=activity)["session_activity_batch"]

    with pytest.raises(ToolError, match="at most eight") as error:
        await tool.invoke({"sessionIds": [f"s{i}" for i in range(9)]})

    assert error.value.status == 400, "Reject oversized batches as invalid input."
    assert activity.requested == [], "Reject the batch before touching a reader."


@pytest.mark.asyncio
async def test_activity_batch_oversize_marker_matches_http_per_member() -> None:
    """Contain a large member and preserve its normal sibling in both adapters."""
    large = captured_projection({
        "sessionId": "large",
        "title": "x" * MAX_ACTIVITY_FRAME_BYTES,
    })
    normal = captured_projection({"sessionId": "normal", "title": "ok"})
    activity = _BatchActivity({"large": large, "normal": normal})
    tool = _tools(activity=activity)["session_activity_batch"]

    result = await tool.invoke({"sessionIds": ["large", "normal"]})
    frames = typ.cast("list[Frame]", result["results"])
    by_id = {frame["sessionId"]: frame for frame in frames}
    http_by_id = {
        session_id: msgspec.json.decode(_encode_frame("workspace", session_id, item))
        for session_id, item in (("large", large), ("normal", normal))
    }

    assert by_id == http_by_id, "MCP and HTTP must share the per-member size bound."
    assert by_id["large"] == {
        "workspaceId": "workspace",
        "sessionId": "large",
        "outcome": "response_too_large",
    }, "Replace only the oversized member with a bounded error frame."
    assert typ.cast("Frame", by_id["normal"]["session"])["title"] == "ok", (
        "Preserve the normal sibling's session payload."
    )


def _agent_reads(*, revision: int = 7) -> SimpleNamespace:
    """Build a reader spy with one selected revision and agent response.

    Returns
    -------
    SimpleNamespace
        Query and lookup spies bound to the requested revision.
    """
    projection = SimpleNamespace(event_revision=revision)
    return SimpleNamespace(
        queries=SimpleNamespace(
            workspace_id="workspace",
            projection=mock.AsyncMock(return_value=projection),
        ),
        lookup=mock.AsyncMock(
            return_value=ReadResult(
                ReadStatus.PARTIAL,
                revision,
                AgentDetails("agent", "config"),
            )
        ),
    )


@pytest.mark.asyncio
async def test_agent_read_uses_owner_port_and_echoes_exact_revision() -> None:
    """Select the owner-bound agent capability for the selected revision."""
    reads = _agent_reads()
    tool = _tools(reads=reads)["session_agent"]

    result = await tool.invoke({
        "sessionId": "child",
        "workspaceId": "workspace",
        "lastEventId": 7,
    })

    assert result["agent"] == {
        "agentType": "agent",
        "configurationId": "config",
        "configurationName": None,
    }, "Expose the selected agent's public fields."
    assert result["lastEventId"] == 7, "Echo the exact selected revision."
    selector = reads.lookup.await_args.args[2]
    assert selector(SimpleNamespace(agent="owned", history="other")) == "owned", (
        "Select the requested owner capability from the projection."
    )
    assert reads.lookup.await_args.kwargs == {"show": True}, (
        "Read agent details with show output enabled."
    )


@pytest.mark.asyncio
async def test_agent_stale_selection_is_rejected_before_owner_lookup() -> None:
    """Reject a changed projection before invoking the owner reader."""
    reads = _agent_reads(revision=8)
    tool = _tools(reads=reads)["session_agent"]

    with pytest.raises(ToolError, match="session changed") as error:
        await tool.invoke({
            "sessionId": "child",
            "workspaceId": "workspace",
            "lastEventId": 7,
        })

    assert error.value.status == 409, "Report revision mismatch as a conflict."
    reads.lookup.assert_not_awaited()


def _pr_store(revision: int = 7) -> SimpleNamespace:
    """Build a projection store spy with one session and no pull requests.

    Returns
    -------
    SimpleNamespace
        Projection and default readers for one workspace session.
    """
    return SimpleNamespace(
        workspace_id="workspace",
        session_projection=mock.AsyncMock(
            return_value={
                "lastEventId": revision,
                "pullRequests": [],
            }
        ),
        repository_defaults=mock.AsyncMock(return_value={}),
    )


@pytest.mark.asyncio
async def test_pull_request_batch_keeps_stale_and_current_members_independent() -> None:
    """Keep stale and successful pull-request detail members independent."""
    store = _pr_store()
    store.session_projection = mock.AsyncMock(
        side_effect=[
            {"lastEventId": 8, "pullRequests": []},
            {"lastEventId": 9, "pullRequests": []},
        ]
    )
    titles = SimpleNamespace(
        read=mock.AsyncMock(return_value={}),
        stack_for=mock.AsyncMock(return_value={}),
    )
    tool = _tools(store=store, titles=titles)["session_pull_requests_batch"]

    result = await tool.invoke({
        "workspaceId": "workspace",
        "sessions": [
            {"sessionId": "old", "lastEventId": 7},
            {"sessionId": "current", "lastEventId": 9},
        ],
    })

    frames = typ.cast("list[Frame]", result["results"])
    assert frames[0]["outcome"] == "stale", "Keep a stale member's outcome local."
    assert frames[1]["titles"] == {}, "Keep the current member's empty details."
    titles.read.assert_awaited_once_with([])
    titles.stack_for.assert_awaited_once_with([])


@pytest.mark.asyncio
async def test_history_search_is_literal_and_refresh_is_scoped() -> None:
    """Search with literal substring rules and refresh only the chosen cache key."""
    history = SimpleNamespace(workspace_id="workspace", forget=mock.Mock())
    facts = TurnEvidence({"turn": Turn("turn", "completed")}, [])
    conversation = Conversation(
        SessionHistory(
            "child",
            2,
            (
                HistoryMessage(0, "literal", "assistant", "find .* exactly"),
                HistoryMessage(1, "plain", "assistant", "find anything"),
            ),
        ),
        facts,
    )
    events: list[str] = []

    async def read(session_id: str, revision: int) -> ReadResult[Conversation]:
        """Record the exact history selection that the tool requested.

        Returns
        -------
        ReadResult[Conversation]
            The test conversation bound to the requested revision.
        """
        await asyncio.sleep(0)
        events.append(f"read:{session_id}:{revision}")
        return ReadResult(ReadStatus.AVAILABLE, revision, conversation)

    conversations = SimpleNamespace(read=read)
    tool = _tools(history=history, conversations=conversations)[
        "refresh_session_history"
    ]

    result = await tool.invoke({
        "sessionId": "child",
        "workspaceId": "workspace",
        "revision": 42,
        "search": ".*",
    })

    history.forget.assert_called_once_with("child", 42)
    assert events == ["read:child:42"], "Refresh the same selected revision."
    entries = typ.cast("list[Frame]", result["entries"])
    assert [entry["id"] for entry in entries] == ["literal"], (
        "Interpret search text literally instead of as a regular expression."
    )
    assert result["matches"] == 1, "Count only the literal substring match."
    assert result["loaded"] == 2, "Report both loaded messages before filtering."
    turn_evidence = typ.cast("Frame", result["turnEvidence"])
    assert typ.cast("Frame", turn_evidence["turn"])["state"] == "completed", (
        "Return turn evidence alongside filtered history."
    )


@pytest.mark.asyncio
async def test_history_rejects_foreign_scope_before_cache_invalidation() -> None:
    """Reject a foreign workspace before forgetting or reading history."""
    history = SimpleNamespace(workspace_id="workspace", forget=mock.Mock())
    conversations = SimpleNamespace(read=mock.AsyncMock())
    tool = _tools(history=history, conversations=conversations)[
        "refresh_session_history"
    ]

    with pytest.raises(ToolError) as error:
        await tool.invoke({
            "sessionId": "child",
            "workspaceId": "other",
            "revision": 42,
        })

    assert error.value.status == 409, "Reject foreign workspace scope as a conflict."
    history.forget.assert_not_called()
    conversations.read.assert_not_awaited()
