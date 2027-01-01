"""Apply board controls to public session families using the export policy."""

import typing as typ

from ishiban.dashboard_families import (
    ACTIVITIES,
    group_families,
    has_current_recency,
    select_activity_member,
)
from ishiban.mcp_contract import Frame, Tool

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_SCHEMA: Frame = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "q": {"type": "string", "maxLength": 256},
        "provider": {"type": "string", "maxLength": 256},
        "activity": {"enum": ["all", *ACTIVITIES]},
        "includeArchived": {"type": "boolean"},
    },
}


def _matches(context: Frame, members: list[Frame], args: Frame) -> bool:
    """Match the context provider and search across all family titles and IDs.

    Returns
    -------
    bool
        Whether the family passes the non-activity controls.
    """
    hidden = context.get("archived") or all(row.get("removed") for row in members)
    if hidden and not args.get("includeArchived"):
        return False
    provider = args.get("provider")
    source = context.get("providerInstance") or "Unspecified"
    if provider and provider != source:
        return False
    return str(args.get("q", "")).strip().lower() in _search_text(context, members)


def _search_text(context: Frame, members: list[Frame]) -> str:
    """Collect the public fields searched by the family directory.

    Returns
    -------
    str
        Lowercase branch, repository, session IDs and titles.
    """
    terms = [context.get("repoFullName"), context.get("branchName")]
    for row in members:
        terms.extend((row["sessionId"], row.get("title")))
    text = " ".join(str(value) for value in terms if value is not None)
    return text.lower()


def _filter(data: Frame, args: Frame) -> Frame:
    """Select the activity representative before filtering on runtime state.

    Returns
    -------
    dict
        Public family identities, member rows and selected activity IDs.
    """
    families = []
    for root, context, members in group_families(
        typ.cast("list[Frame]", data["sessions"])
    ):
        if not _matches(context, members, args):
            continue
        incomplete = len(members) > 1 and any(
            not has_current_recency(m) for m in members
        )
        selected = select_activity_member(members, recency_incomplete=incomplete)
        state = str(selected.get("state")).lower()
        activity = state if state in ACTIVITIES else "unknown"
        if args.get("activity", "all") in {"all", activity}:
            families.append({
                "taskId": root,
                "members": members,
                "activitySessionId": selected["sessionId"],
                "activity": activity,
                "recencyIncomplete": incomplete,
            })
    return {
        "workspaceId": data["workspaceId"],
        "cursor": data["cursor"],
        "families": families,
    }


def visible_directory_sessions(sessions: list[Frame], args: Frame) -> list[Frame]:
    """Match the viewer directory, then apply its newest-first ordering.

    Removed sessions are excluded even when archived sessions are requested.
    Python's stable sort preserves the snapshot's session-ID order for equal
    event revisions, matching the browser's stable ``toSorted`` operation.

    Returns
    -------
    list[Frame]
        Every matching visible session, ordered by descending ``lastEventId``.
    """
    keys = ("repoFullName", "title", "branchName", "sessionId")
    needle = str(args.get("q", "")).lower()
    matches = [
        row
        for row in sessions
        if not row.get("removed")
        and (args.get("includeArchived") or not row.get("archived"))
        and needle in " ".join(str(row.get(key) or "") for key in keys).lower()
    ]
    return sorted(
        matches,
        key=lambda row: typ.cast("int", row["lastEventId"]),
        reverse=True,
    )


def family_tool(snapshot: cabc.Callable[[], cabc.Awaitable[Frame]]) -> Tool:
    """Expose board filtering independently of the viewer directory.

    Returns
    -------
    Tool
        A read-only operation over the current public snapshot.
    """

    async def search(args: Frame) -> Frame:
        """Apply search and activity controls to the live projection.

        Returns
        -------
        dict
            The matching families at a single cursor.
        """
        return _filter(await snapshot(), args)

    return Tool(
        "board_families",
        "Filter families by title, ID, branch, repository, provider and activity.",
        _SCHEMA,
        search,
    )
