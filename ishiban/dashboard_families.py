"""Pure family grouping, activity normalization, and Lody URL resolution.

This module mirrors the browser's ``src/session-families.ts`` and
``src/ui/lody-link.ts`` contracts in Python for read-only server exports such
as ``GET /.json``.
"""

import datetime as dt
import re
import typing as typ
import urllib.parse as urlparse

from ishiban.enrichment_families import resolve_parent_root

if typ.TYPE_CHECKING:
    import collections.abc as cabc

ACTIVITIES: tuple[str, ...] = (
    "running",
    "awaiting_background",
    "waiting",
    "pending",
    "idle",
    "unknown",
)

_SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*\Z")
_DOT_SEGMENTS = frozenset({".", ".."})
_ISO_TIMESTAMP = re.compile(
    r"\A(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?(?:Z|[+-]\d{2}:\d{2})\Z"
)
_MAX_TIMESTAMP_CHARS = 64
_EPOCH_ORDINAL = dt.date(1970, 1, 1).toordinal()


def _parse_timestamp(value: object) -> tuple[int, int] | None:
    """Parse an aware ISO timestamp without rounding its fractional seconds.

    Returns
    -------
    tuple[int, int] or None
        UTC whole seconds and a fixed-width fraction, or ``None`` if invalid.
    """
    if not isinstance(value, str) or len(value) > _MAX_TIMESTAMP_CHARS:
        return None
    match = _ISO_TIMESTAMP.fullmatch(value)
    if match is None:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    offset = parsed.utcoffset()
    if offset is None:
        return None
    local_seconds = (
        (parsed.date().toordinal() - _EPOCH_ORDINAL) * 86_400
        + parsed.hour * 3_600
        + parsed.minute * 60
        + parsed.second
    )
    offset_seconds = offset.days * 86_400 + offset.seconds
    fraction = (match.group(7) or "").ljust(_MAX_TIMESTAMP_CHARS, "0")
    return local_seconds - offset_seconds, int(fraction)


def has_current_recency(session: cabc.Mapping[str, object]) -> bool:
    """Check whether a session carries fresh persisted family recency evidence.

    Returns
    -------
    bool
        ``True`` when recency has been verified for the current execution watermark.
    """
    if session.get("source") == "demo":
        return True
    basis = session.get("lastActivityEventId", 0)
    checked = session.get("recencyActivityEventId", basis)
    return session.get("recencyChecked") is True and checked == basis


def _effective_recency(session: cabc.Mapping[str, object]) -> tuple[int, int] | None:
    """Return the best known history or creation timestamp for family ordering.

    Returns
    -------
    tuple[int, int] or None
        Exact history timestamp or fallback creation timestamp.
    """
    history_time = _parse_timestamp(session.get("latestHistoryAt"))
    if history_time is not None:
        return history_time
    return _parse_timestamp(session.get("createdAt"))


def _descending_timestamp_key(value: tuple[int, int] | None) -> tuple[int, int, int]:
    """Order valid timestamps newest first, followed by absent timestamps.

    Returns
    -------
    tuple[int, int, int]
        Missing rank, descending whole seconds, and descending fraction.
    """
    if value is None:
        return 1, 0, 0
    return 0, -value[0], -value[1]


def select_activity_member(
    members: cabc.Sequence[dict[str, object]], *, recency_incomplete: bool
) -> dict[str, object]:
    """Select the family member whose runtime activity represents the task.

    Returns
    -------
    dict[str, object]
        The winning family member projection matching ``src/session-families.ts``.
    """

    def _sort_key(
        member: dict[str, object],
    ) -> tuple[int, int, int, int, int, int, int, str]:
        """Order running, effective recency, creation time, then ID.

        Returns
        -------
        tuple[int, int, int, int, int, int, int, str]
            Deterministic comparison key for family member selection.
        """
        running_rank = (
            0 if recency_incomplete and member.get("state") == "running" else 1
        )
        recency_key = _descending_timestamp_key(_effective_recency(member))
        creation_key = _descending_timestamp_key(
            _parse_timestamp(member.get("createdAt"))
        )
        return (
            running_rank,
            *recency_key,
            *creation_key,
            str(member["sessionId"]),
        )

    return min(members, key=_sort_key)


def effective_activity(session: cabc.Mapping[str, object]) -> str:
    """Normalize runtime activity, mapping idle with background work cleanly.

    Returns
    -------
    str
        One of ``ACTIVITIES``.
    """
    raw = str(session.get("state", "unknown")).lower()
    if raw == "idle" and session.get("hasBackgroundTask") is True:
        return "awaiting_background"
    return raw if raw in ACTIVITIES else "unknown"


def _is_valid_web_slug(workspace_slug: str | None, workspace_id: str) -> bool:
    """Return whether ``workspace_slug`` identifies a valid web workspace route.

    Returns
    -------
    bool
        ``True`` when ``workspace_slug`` is a distinct lowercase slug.
    """
    if workspace_slug is None or workspace_slug == workspace_id:
        return False
    return _SLUG_PATTERN.fullmatch(workspace_slug) is not None


def resolve_lody_url(
    context_id: str,
    activity_id: str,
    workspace_id: str,
    workspace_slug: str | None,
) -> str | None:
    """Resolve the canonical read-only Lody web or native URL for one task.

    For example, a workspace with slug ``"leynos"`` resolves root ``"r1"`` and
    child ``"c2"`` to ``"https://lody.ai/leynos/sessions/r1?tab=session%3Ac2"``.

    Returns
    -------
    str or None
        Canonical external Lody URL, or ``None`` for dot-segment session IDs.
    """
    if _is_valid_web_slug(workspace_slug, workspace_id) and workspace_slug is not None:
        if context_id in _DOT_SEGMENTS:
            return None
        quoted_slug = urlparse.quote(workspace_slug, safe="")
        quoted_root = urlparse.quote(context_id, safe="")
        base = f"https://lody.ai/{quoted_slug}/sessions/{quoted_root}"
        if activity_id == context_id:
            return base
        query = urlparse.urlencode({"tab": f"session:{activity_id}"})
        return f"{base}?{query}"
    if activity_id in _DOT_SEGMENTS:
        return None
    quoted_activity = urlparse.quote(activity_id, safe="")
    quoted_workspace = urlparse.quote(workspace_id, safe="")
    return f"lody://session/{quoted_activity}?workspace={quoted_workspace}"


def group_families(
    sessions: cabc.Sequence[dict[str, object]],
) -> list[tuple[str, dict[str, object], list[dict[str, object]]]]:
    """Group public session projections by canonical parent-chain root ID.

    Returns
    -------
    list[tuple[str, dict[str, object], list[dict[str, object]]]]
        Sorted ``(root_id, root_projection, members)`` tuples.
    """
    ordered = sorted(sessions, key=lambda item: str(item["sessionId"]))
    by_id = {str(item["sessionId"]): item for item in ordered}
    parents: dict[str, str | None] = {
        sid: (
            str(parent)
            if isinstance(parent := row.get("parentSessionId"), str)
            else None
        )
        for sid, row in by_id.items()
    }
    resolved: dict[str, str] = {}
    groups: dict[str, list[dict[str, object]]] = {}
    for row in ordered:
        sid = str(row["sessionId"])
        root_id = resolve_parent_root(sid, parents, resolved)
        groups.setdefault(root_id, []).append(row)
    return [(root_id, by_id[root_id], groups[root_id]) for root_id in sorted(groups)]
