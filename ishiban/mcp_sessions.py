"""Publish MCP tools for the shared session inspection use cases.

The tool factory is a driving adapter. It receives the same read ports and
caches as the HTTP composition root, then binds closed JSON schemas to
transport-neutral handlers in :mod:`ishiban.mcp_sessions_ops`.
"""

import dataclasses as dc
import typing as typ

from ishiban.mcp_contract import Frame, Tool
from ishiban.mcp_sessions_details import (
    batch_pull_request_details,
    history_read,
    pull_request_details,
)
from ishiban.mcp_sessions_ops import (
    MAX_BATCH_SESSIONS,
    agent_details,
    batch_activity,
    batch_recency,
    single_activity,
)

if typ.TYPE_CHECKING:
    from ishiban.activity_resolution import ActivityResolver
    from ishiban.pull_request_details import PullRequestTitles
    from ishiban.session_conversations import SessionConversations
    from ishiban.session_history import SessionHistoryReader
    from ishiban.session_reads import SessionReads
    from ishiban.storage import Store
    from ishiban.storage.session_queries import CapturedProjection

_SESSION_ID: Frame = {"type": "string", "minLength": 1, "maxLength": 256}
_REVISION: Frame = {
    "type": "integer",
    "minimum": 0,
    "maximum": 9_223_372_036_854_775_807,
}
_SESSION_IDS: Frame = {
    "type": "array",
    "items": _SESSION_ID,
    "maxItems": MAX_BATCH_SESSIONS,
}
_SCOPED_SESSION: Frame = {
    "type": "object",
    "properties": {
        "sessionId": _SESSION_ID,
        "workspaceId": {"type": "string", "minLength": 1},
        "lastEventId": _REVISION,
    },
    "required": ["sessionId", "workspaceId", "lastEventId"],
    "additionalProperties": False,
}
_BATCH_PR_SESSIONS: Frame = {
    "type": "array",
    "maxItems": MAX_BATCH_SESSIONS,
    "items": {
        "type": "object",
        "properties": {"sessionId": _SESSION_ID, "lastEventId": _REVISION},
        "required": ["sessionId", "lastEventId"],
        "additionalProperties": False,
    },
}
_BATCH_PR_SCOPE: Frame = {
    "type": "object",
    "properties": {
        "workspaceId": {"type": "string", "minLength": 1},
        "sessions": _BATCH_PR_SESSIONS,
    },
    "required": ["workspaceId", "sessions"],
    "additionalProperties": False,
}
_HISTORY: Frame = {
    "type": "object",
    "properties": {
        "sessionId": _SESSION_ID,
        "workspaceId": {"type": "string", "minLength": 1},
        "revision": _REVISION,
        "search": {"type": "string"},
    },
    "required": ["sessionId", "workspaceId", "revision"],
    "additionalProperties": False,
}


@dc.dataclass(frozen=True, slots=True)
class SessionBindings:
    """Hold the shared session read ports at the MCP composition boundary."""

    reads: SessionReads
    store: Store
    activity: ActivityResolver[CapturedProjection]
    history: SessionHistoryReader
    conversations: SessionConversations
    titles: PullRequestTitles


def session_tools(bindings: SessionBindings) -> list[Tool]:
    """Bind session reads to closed, transport-neutral MCP tool handlers.

    For example, the activity tool receives the resolver already mounted for
    HTTP and therefore shares its sidecar cache and guarded persistence path.

    Returns
    -------
    list[Tool]
        The complete bounded session inspection surface.
    """
    return [
        *_activity_tools(bindings),
        *_metadata_tools(bindings),
        *_pull_request_tools(bindings),
        *_history_tools(bindings),
    ]


def _activity_tools(bindings: SessionBindings) -> list[Tool]:
    """Bind activity reads to the shared resolver.

    Returns
    -------
    list[Tool]
        The single and bounded batch activity tools.
    """
    return [
        Tool(
            "session_activity",
            "Read one current session projection and resolve unknown activity.",
            {
                "type": "object",
                "properties": {
                    "sessionId": _SESSION_ID,
                    "includeKnown": {"type": "boolean"},
                },
                "required": ["sessionId"],
                "additionalProperties": False,
            },
            lambda args: single_activity(bindings.activity, args),
        ),
        Tool(
            "session_activity_batch",
            "Resolve activity for at most eight session IDs independently.",
            {
                "type": "object",
                "properties": {"sessionIds": _SESSION_IDS},
                "required": ["sessionIds"],
                "additionalProperties": False,
            },
            lambda args: batch_activity(bindings.activity, args),
        ),
    ]


def _metadata_tools(bindings: SessionBindings) -> list[Tool]:
    """Bind owner-routed recency and agent reads.

    Returns
    -------
    list[Tool]
        The recency batch and single agent tools.
    """
    return [
        Tool(
            "session_recency_batch",
            "Read history timestamps for at most eight owner-routed sessions.",
            {
                "type": "object",
                "properties": {"sessionIds": _SESSION_IDS},
                "required": ["sessionIds"],
                "additionalProperties": False,
            },
            lambda args: batch_recency(bindings.reads, args),
        ),
        Tool(
            "session_agent",
            "Read cached agent labels for one exact workspace session revision.",
            _SCOPED_SESSION,
            lambda args: agent_details(bindings.reads, args),
        ),
    ]


def _pull_request_tools(bindings: SessionBindings) -> list[Tool]:
    """Bind cached and refreshing pull-request detail operations.

    Returns
    -------
    list[Tool]
        Single and bounded batch pull-request detail tools.
    """
    return [
        Tool(
            "session_pull_requests",
            "Read cached pull-request titles and stack facts for one session.",
            _SCOPED_SESSION,
            lambda args: pull_request_details(bindings.store, bindings.titles, args),
        ),
        Tool(
            "session_pull_requests_batch",
            "Read pull-request details for at most eight scoped sessions.",
            _BATCH_PR_SCOPE,
            lambda args: batch_pull_request_details(
                bindings.store, bindings.titles, args
            ),
        ),
        Tool(
            "refresh_session_pull_requests",
            "Refresh bounded pull-request title details for one scoped session.",
            _SCOPED_SESSION,
            lambda args: pull_request_details(
                bindings.store, bindings.titles, args, refresh=True
            ),
            writes=True,
        ),
        Tool(
            "refresh_session_pull_requests_batch",
            "Refresh pull-request title details for at most eight scoped sessions.",
            _BATCH_PR_SCOPE,
            lambda args: batch_pull_request_details(
                bindings.store, bindings.titles, args, refresh=True
            ),
            writes=True,
        ),
    ]


def _history_tools(bindings: SessionBindings) -> list[Tool]:
    """Bind history reads and selected-cache refresh.

    Returns
    -------
    list[Tool]
        Read-only and explicitly refreshing history tools.
    """
    return [
        Tool(
            "session_history",
            "Read one selected conversation and apply a literal text search.",
            _HISTORY,
            lambda args: history_read(bindings.history, bindings.conversations, args),
        ),
        Tool(
            "refresh_session_history",
            "Drop the selected history cache entry and reread that revision.",
            _HISTORY,
            lambda args: history_read(
                bindings.history, bindings.conversations, args, refresh=True
            ),
            writes=True,
        ),
    ]
