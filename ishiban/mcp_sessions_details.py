"""Selected history and pull-request MCP use cases."""

import typing as typ

from ishiban.domain import StorageUnavailableError
from ishiban.mcp_contract import Frame, ToolError
from ishiban.mcp_sessions_ops import (
    outcome_for_status,
    require_revision,
    require_scoped_session,
    require_scoped_sessions,
    require_session_id,
    require_workspace_id,
)
from ishiban.session_inspection import history_frame, pull_request_urls, refresh_titles
from ishiban.session_read_results import ReadResult, ReadStatus
from ishiban.storage.collector_boundary import storage_call

if typ.TYPE_CHECKING:
    from ishiban.pull_request_details import PullRequestTitles
    from ishiban.session_conversations import Conversation, SessionConversations
    from ishiban.session_history import SessionHistoryReader
    from ishiban.storage import Store


async def pull_request_details(
    store: Store, titles: PullRequestTitles, arguments: Frame
) -> Frame:
    """Return cached title and stack facts for one selected session.

    Returns
    -------
    Frame
        The selected session, cached titles, stack and event revision.
    """
    workspace_id, session_id, projection, urls = await _selected_prs(store, arguments)
    return {
        "workspaceId": workspace_id,
        "sessionId": session_id,
        "titles": await titles.read(urls),
        "stack": await titles.stack_for(urls),
        "lastEventId": projection["lastEventId"],
    }


async def refresh_pull_request_details(
    store: Store, titles: PullRequestTitles, arguments: Frame
) -> Frame:
    """Refresh title memos after checking the exact current session revision.

    Returns
    -------
    Frame
        The refresh outcome and selected session event revision.
    """
    workspace_id, session_id, projection, urls = await _selected_prs(store, arguments)
    return {
        "workspaceId": workspace_id,
        "sessionId": session_id,
        "refresh": await refresh_titles(store, titles, urls),
        "lastEventId": projection["lastEventId"],
    }


async def batch_pull_request_details(
    store: Store,
    titles: PullRequestTitles,
    arguments: Frame,
    *,
    refresh: bool = False,
) -> Frame:
    """Process at most eight selected sessions, retaining per-item outcomes.

    Returns
    -------
    Frame
        One detail or fixed failure result for every unique session.
    """
    workspace_id = require_workspace_id(arguments)
    sessions = require_scoped_sessions(arguments)
    read_one = refresh_pull_request_details if refresh else pull_request_details
    results: list[Frame] = []
    limited = False
    for session_id, revision in sessions:
        if limited:
            results.append({
                "workspaceId": workspace_id,
                "sessionId": session_id,
                "outcome": "rate_limited",
                "status": 429,
            })
            continue
        try:
            details = await read_one(
                store,
                titles,
                {
                    "sessionId": session_id,
                    "workspaceId": workspace_id,
                    "lastEventId": revision,
                },
            )
        except ToolError as error:
            details: Frame = {
                "workspaceId": workspace_id,
                "sessionId": session_id,
                "outcome": outcome_for_status(error.status),
                "status": error.status,
            }
        report = details.get("refresh")
        limited = isinstance(report, dict) and report.get("failure") == "rate_limited"
        results.append(details)
    return {"results": results}


async def history_read(
    reader: SessionHistoryReader,
    conversations: SessionConversations,
    arguments: Frame,
    *,
    refresh: bool = False,
) -> Frame:
    """Read or refresh one selected revision and filter loaded text literally.

    Returns
    -------
    Frame
        The selected history, matching entries and retained turn evidence.

    Raises
    ------
    ToolError
        For a foreign workspace or invalid search value.
    """
    session_id = require_session_id(arguments, "sessionId")
    workspace_id = require_workspace_id(arguments)
    revision = require_revision(arguments, "revision")
    if workspace_id != reader.workspace_id:
        raise ToolError(409, "The selected workspace changed.")
    if refresh:
        reader.forget(session_id, revision)
    conversation = _published_conversation(
        await conversations.read(session_id, revision)
    )
    search = arguments.get("search", "")
    if not isinstance(search, str):
        raise ToolError(400, "Search text must be a string.")
    return history_frame(reader.workspace_id, revision, conversation, search=search)


def _published_conversation(result: ReadResult[Conversation]) -> Conversation:
    """Return confirmed content or a safe status-specific tool rejection.

    Returns
    -------
    Conversation
        History and retained turns confirmed for the selected revision.

    Raises
    ------
    ToolError
        If the selection is missing, stale, unsupported or unavailable.
    """
    if result.value is not None:
        return result.value
    status = {
        ReadStatus.MISSING: 404,
        ReadStatus.STALE: 409,
        ReadStatus.UNSUPPORTED: 501,
        ReadStatus.UNAVAILABLE: 503,
    }.get(result.status, 503)
    messages = {
        404: "No history owner is registered.",
        409: "The selected session changed.",
        501: "This source offers no history.",
        503: "Session history is unavailable.",
    }
    raise ToolError(status, messages[status])


async def _selected_prs(
    store: Store, arguments: Frame
) -> tuple[str, str, dict[str, object], list[str]]:
    """Validate the inspector revision and extract only its PR URLs.

    Returns
    -------
    tuple[str, str, dict[str, object], list[str]]
        Workspace, session, current projection and its pull-request URLs.
    """
    session_id, revision = require_scoped_session(arguments)
    workspace_id = require_workspace_id(arguments)
    projection = await _selected_projection(store, session_id, workspace_id, revision)
    return workspace_id, session_id, projection, pull_request_urls(projection)


async def _selected_projection(
    store: Store, session_id: str, workspace_id: str, revision: int
) -> dict[str, object]:
    """Require the exact current projection before exposing its PR URLs.

    Returns
    -------
    dict[str, object]
        The current stored projection.

    Raises
    ------
    ToolError
        If the workspace or revision is stale or the session cannot be read.
    """
    if workspace_id != store.workspace_id:
        raise ToolError(409, "Inspector workspace changed.")
    try:
        projection = await storage_call(store.session_projection(session_id))
    except StorageUnavailableError as error:
        raise ToolError(503, "Session metadata storage is unavailable.") from error
    if projection is None:
        raise ToolError(404, "Session was not found.")
    if revision != projection.get("lastEventId"):
        raise ToolError(409, "Inspector session changed.")
    return projection
