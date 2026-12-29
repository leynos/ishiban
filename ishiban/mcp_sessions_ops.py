"""Owner-routed activity, recency and agent MCP use cases."""

import typing as typ

import msgspec

from ishiban import activity_resolution, diagnostics
from ishiban.activity_resolution import MissingSessionError
from ishiban.domain import StorageUnavailableError
from ishiban.mcp_contract import Frame, ToolError
from ishiban.public_projection import public_session
from ishiban.session_batch import completed_results, start_results
from ishiban.session_identity import is_safe_session_id
from ishiban.session_inspection import (
    activity_frame,
    resolve_activity_member,
    resolve_recency,
)
from ishiban.storage.collector_boundary import storage_call
from ishiban.storage.session_queries import projection_row

if typ.TYPE_CHECKING:
    from ishiban.activity_resolution import ActivityResolver
    from ishiban.session_reads import SessionReads
    from ishiban.storage.session_queries import CapturedProjection
from ishiban.task_ownership import cancel_and_reap

MAX_BATCH_SESSIONS = 8
MAX_SQLITE_EVENT_ID = 9_223_372_036_854_775_807
LOGGER = diagnostics.get_logger(__name__)


async def single_activity(
    resolver: ActivityResolver[CapturedProjection], arguments: Frame
) -> Frame:
    """Resolve one activity projection through the shared sidecar binding.

    Returns
    -------
    Frame
        The workspace identity and optional public session.

    Raises
    ------
    ToolError
        For an invalid, missing or unavailable selection.
    """
    session_id = require_session_id(arguments, "sessionId")
    try:
        outcome = await resolver.resolve_and_remember_activity(
            session_id,
            options=activity_resolution.ActivityResolutionOptions(
                include_known=arguments.get("includeKnown") is True
            ),
        )
    except MissingSessionError as error:
        raise ToolError(404, "Session was not found.") from error
    except StorageUnavailableError as error:
        raise ToolError(503, "Session activity storage is unavailable.") from error
    projection = outcome.projection
    return {
        "workspaceId": resolver.workspace_id,
        "session": public_session(projection_row(projection))
        if projection is not None
        else None,
    }


async def batch_activity(
    resolver: ActivityResolver[CapturedProjection], arguments: Frame
) -> Frame:
    """Resolve a bounded set while containing each member's failures.

    Returns
    -------
    Frame
        One scoped result for each unique session ID.

    Raises
    ------
    ToolError
        If the request exceeds the batch or storage bound.
    """
    session_ids = require_session_ids(arguments, "sessionIds")
    try:
        batch = await resolver.prepare_batch(session_ids)
    except StorageUnavailableError as error:
        raise ToolError(503, "Session activity storage is unavailable.") from error
    projections: dict[str, CapturedProjection | None] = dict.fromkeys(
        (*batch.immediate, *batch.failed), None
    )
    projections.update(dict(batch.cached))
    tasks = start_results(
        batch.pending, lambda session_id: resolve_activity_member(resolver, session_id)
    )
    try:
        projections.update([result async for result in completed_results(tasks)])
    finally:
        await cancel_and_reap(tasks)
    return {
        "results": [
            activity_frame(resolver.workspace_id, session_id, projections[session_id])
            for session_id in session_ids
        ]
    }


async def batch_recency(reads: SessionReads, arguments: Frame) -> Frame:
    """Read bounded recency members and retain each execution watermark.

    Returns
    -------
    Frame
        Independently scoped results with their activity event bases.
    """
    session_ids = require_session_ids(arguments, "sessionIds")
    tasks = start_results(
        session_ids, lambda session_id: _recency_member(reads, session_id)
    )
    try:
        results = [result async for result in completed_results(tasks)]
    finally:
        await cancel_and_reap(tasks)
    return {"results": results}


async def _recency_member(reads: SessionReads, session_id: str) -> Frame:
    """Contain projection storage failure in one recency batch member.

    Returns
    -------
    Frame
        The available recency or a redacted unavailable outcome.
    """
    try:
        return await resolve_recency(reads, session_id)
    except StorageUnavailableError:
        LOGGER.warning("Session recency unavailable category=storage")
        return {
            "workspaceId": reads.queries.workspace_id,
            "sessionId": session_id,
            "lastActivityEventId": 0,
            "outcome": "unavailable",
        }


async def agent_details(reads: SessionReads, arguments: Frame) -> Frame:
    """Read public agent labels for one exact current session revision.

    Returns
    -------
    Frame
        The safe agent label, outcome and confirmed event revision.

    Raises
    ------
    ToolError
        If the selection is invalid, foreign, stale or unavailable.
    """
    session_id, revision = require_scoped_session(arguments)
    workspace_id = require_workspace_id(arguments)
    if workspace_id != reads.queries.workspace_id:
        raise ToolError(409, "Inspector workspace changed.")
    try:
        projection = await storage_call(reads.queries.projection(session_id))
    except StorageUnavailableError as error:
        raise ToolError(503, "Session metadata storage is unavailable.") from error
    if projection is None:
        raise ToolError(404, "Session was not found.")
    if revision != projection.event_revision:
        raise ToolError(409, "Inspector session changed.")
    result = await reads.lookup(
        session_id, projection, lambda ports: ports.agent, show=True
    )
    return {
        "workspaceId": workspace_id,
        "sessionId": session_id,
        "agent": msgspec.to_builtins(result.value),
        "lastEventId": projection.event_revision,
        "outcome": result.status.value,
    }


def require_session_id(arguments: Frame, field: str) -> str:
    """Return one validated raw session identity from a tool frame.

    Returns
    -------
    str
        The exact safe identifier supplied by the caller.

    Raises
    ------
    ToolError
        If the field is absent, unsafe or outside the identity bound.
    """
    value = arguments.get(field)
    if not isinstance(value, str) or not is_safe_session_id(value):
        raise ToolError(400, "A bounded session ID is required.")
    return value


def require_session_ids(arguments: Frame, field: str) -> list[str]:
    """Validate, bound and first-seen-deduplicate a session ID batch.

    Returns
    -------
    list[str]
        Unique safe IDs in request order.

    Raises
    ------
    ToolError
        If the array or any raw identity is invalid.
    """
    value = arguments.get(field)
    if not isinstance(value, list) or len(value) > MAX_BATCH_SESSIONS:
        raise ToolError(400, "A session batch must contain at most eight IDs.")
    if any(not isinstance(item, str) for item in value):
        raise ToolError(400, "Session IDs must be bounded strings.")
    return list(dict.fromkeys(require_session_id({"id": item}, "id") for item in value))


def require_workspace_id(arguments: Frame) -> str:
    """Return one nonempty, NUL-free selected workspace identity.

    Returns
    -------
    str
        The caller's selected workspace identity.

    Raises
    ------
    ToolError
        If the field is missing or malformed.
    """
    value = arguments.get("workspaceId")
    if not isinstance(value, str):
        raise ToolError(400, "A workspaceId is required.")
    if not value or "\0" in value:
        raise ToolError(400, "A workspaceId is required.")
    return value


def require_revision(arguments: Frame, field: str) -> int:
    """Return one supported non-negative journal revision.

    Returns
    -------
    int
        The selected revision in the SQLite event-ID range.

    Raises
    ------
    ToolError
        If the value is not an integer in the supported range.
    """
    value = arguments.get(field)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError(400, "A non-negative session revision is required.")
    if value < 0 or value > MAX_SQLITE_EVENT_ID:
        raise ToolError(400, "The session revision is outside the supported range.")
    return value


def require_scoped_session(arguments: Frame) -> tuple[str, int]:
    """Return a selected session ID and its exact event revision.

    Returns
    -------
    tuple[str, int]
        The validated identity and current event revision.
    """
    return (
        require_session_id(arguments, "sessionId"),
        require_revision(arguments, "lastEventId"),
    )


def require_scoped_sessions(arguments: Frame) -> list[tuple[str, int]]:
    """Validate a batch while rejecting conflicting duplicate revisions.

    Returns
    -------
    list[tuple[str, int]]
        Unique session selections in first-seen order.

    Raises
    ------
    ToolError
        If an item is invalid or one identity names different revisions.
    """
    values = arguments.get("sessions")
    if not isinstance(values, list) or len(values) > MAX_BATCH_SESSIONS:
        raise ToolError(400, "A session batch must contain at most eight sessions.")
    selected: dict[str, int] = {}
    for value in values:
        if not isinstance(value, dict) or not all(
            isinstance(key, str) for key in value
        ):
            raise ToolError(400, "Each batch member must be a scoped session.")
        session_id = require_session_id(typ.cast("Frame", value), "sessionId")
        revision = require_revision(typ.cast("Frame", value), "lastEventId")
        previous = selected.get(session_id)
        if previous is not None and previous != revision:
            raise ToolError(400, "A session cannot have two selected revisions.")
        selected[session_id] = revision
    return list(selected.items())


def outcome_for_status(status: int) -> str:
    """Translate a bounded tool error into its stable per-item outcome.

    Returns
    -------
    str
        A fixed status label safe to include in a batch result.
    """
    return {
        404: "missing",
        409: "stale",
        501: "unsupported",
        503: "unavailable",
    }.get(status, "unavailable")
