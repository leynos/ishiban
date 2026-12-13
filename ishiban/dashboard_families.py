"""Pure family grouping, activity normalization, and Lody URL resolution.

This module mirrors the browser's ``src/session-families.ts`` and
``src/ui/lody-link.ts`` contracts in Python for read-only server exports such
as ``GET /.json``.
"""

import datetime as dt
import functools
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
    r"\A([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})"
    r"(?:\.([0-9]+))?(?:Z|[+-]([0-9]{2}):([0-9]{2}))\Z"
)
_MAX_TIMESTAMP_CHARS = 64
_MAX_OFFSET_HOUR = 23
_MAX_OFFSET_MINUTE = 59
_EPOCH_ORDINAL = dt.date(1970, 1, 1).toordinal()


def _valid_offset(match: re.Match[str]) -> bool:
    """Reject offsets that Python would normalize but the browser rejects.

    Returns
    -------
    bool
        Whether the matched offset has in-range hour and minute fields.
    """
    hour = match.group(8)
    if hour is None:
        return True
    if int(hour) > _MAX_OFFSET_HOUR:
        return False
    return int(match.group(9)) <= _MAX_OFFSET_MINUTE


def _timestamp_match(value: object, max_chars: int | None) -> re.Match[str] | None:
    """Validate the strict ISO shape before standard-library date parsing.

    Returns
    -------
    re.Match[str] or None
        Matched parts for a valid shape and offset, or ``None``.
    """
    if not isinstance(value, str):
        return None
    if max_chars is not None and len(value) > max_chars:
        return None
    match = _ISO_TIMESTAMP.fullmatch(value)
    if match is None or not _valid_offset(match):
        return None
    return match


def _parse_timestamp(
    value: object, *, max_chars: int | None = None
) -> tuple[int, str] | None:
    """Parse an aware ISO timestamp without rounding its fractional seconds.

    Returns
    -------
    tuple[int, str] or None
        UTC whole seconds and exact fractional digits, or ``None`` if invalid.
    """
    match = _timestamp_match(value, max_chars)
    if match is None:
        return None
    try:
        parsed = dt.datetime.fromisoformat(match.group(0))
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
    fraction = (match.group(7) or "").rstrip("0")
    return local_seconds - offset_seconds, fraction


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


def _effective_recency(session: cabc.Mapping[str, object]) -> tuple[int, str] | None:
    """Return the best known history or creation timestamp for family ordering.

    An unchecked legacy projection with no history field has no recency fact;
    an explicit null or checked empty history may use creation time.

    Returns
    -------
    tuple[int, str] or None
        Exact history timestamp or fallback creation timestamp.
    """
    if "latestHistoryAt" not in session and session.get("recencyChecked") is not True:
        return None
    history_time = _parse_timestamp(
        session.get("latestHistoryAt"), max_chars=_MAX_TIMESTAMP_CHARS
    )
    if history_time is not None:
        return history_time
    return _parse_timestamp(session.get("createdAt"))


def _compare_timestamps(
    left: tuple[int, str] | None, right: tuple[int, str] | None
) -> int:
    """Order exact instants newest first, with absent values last.

    Returns
    -------
    int
        Negative when ``left`` is newer, positive when ``right`` is newer.
    """
    if left is None or right is None:
        return (left is None) - (right is None)
    if left[0] != right[0]:
        return (right[0] > left[0]) - (right[0] < left[0])
    width = max(len(left[1]), len(right[1]))
    left_fraction = left[1].ljust(width, "0")
    right_fraction = right[1].ljust(width, "0")
    return (right_fraction > left_fraction) - (right_fraction < left_fraction)


def _compare_activity_members(
    left: dict[str, object], right: dict[str, object], *, recency_incomplete: bool
) -> int:
    """Compare running evidence, exact recency, creation, then stable identity.

    Returns
    -------
    int
        Ordering compatible with the browser's family activity comparator.
    """
    if recency_incomplete:
        left_running = left.get("state") == "running"
        right_running = right.get("state") == "running"
        if left_running != right_running:
            return int(right_running) - int(left_running)
    recency_order = _compare_timestamps(
        _effective_recency(left), _effective_recency(right)
    )
    if recency_order:
        return recency_order
    creation_order = _compare_timestamps(
        _parse_timestamp(left.get("createdAt")),
        _parse_timestamp(right.get("createdAt")),
    )
    if creation_order:
        return creation_order
    left_id = str(left["sessionId"])
    right_id = str(right["sessionId"])
    return (left_id > right_id) - (left_id < right_id)


def select_activity_member(
    members: cabc.Sequence[dict[str, object]], *, recency_incomplete: bool
) -> dict[str, object]:
    """Select the family member whose runtime activity represents the task.

    Returns
    -------
    dict[str, object]
        The winning family member projection matching ``src/session-families.ts``.
    """
    compare = functools.partial(
        _compare_activity_members, recency_incomplete=recency_incomplete
    )
    return min(members, key=functools.cmp_to_key(compare))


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
