"""Pure candidate selection for collector-owned activity and recency enrichment.

Select unknown activity and stale multi-session family recency from present
projections without subprocess, storage, or clock side effects.
"""

import dataclasses as dc
import typing as typ

import msgspec

from ishiban.background_policy import finite_timestamp
from ishiban.runtime_evidence import STALE_ACTIVE_STATES
from ishiban.storage.projection_evidence import (
    projection_activity_watermark,
    projection_enrichment_fence,
    projection_message_revision,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import ObservedSession
    from ishiban.protocol import RawSession

MIN_MULTI_SESSION_FAMILY_SIZE = 2
MAX_UNKNOWN_ACTIVITY_PROBES = 64
MAX_RECENCY_PROBES = 64


@dc.dataclass(frozen=True, slots=True)
class UnknownActivityCandidate:
    """One non-removed projection whose activity state is still ``unknown``."""

    session_id: str
    expected_activity_event_id: int
    is_archived: bool
    last_message_at: float
    catalogue_idle: bool = False
    expected_enrichment_fence_id: int | None = None


def reconcile_idle_contradiction(
    observed: ObservedSession, *, is_confirmed_idle: bool
) -> ObservedSession:
    """Resolve an orphaned active turn when ``lody session status`` confirms idle.

    Historical observations can retain an unclosed turn even when both
    ``session list`` and ``session status`` confirm idle without ``activeTurn``.

    Returns
    -------
    ObservedSession
        Normalized idle observation when confirmed idle, else ``observed``.
    """
    if not is_confirmed_idle or observed.state not in STALE_ACTIVE_STATES:
        return observed
    latest = observed.latest_turn
    cleaned_latest = (
        None if latest is not None and latest.state in STALE_ACTIVE_STATES else latest
    )
    return msgspec.structs.replace(
        observed,
        state="idle",
        source="persisted",
        freshness="synced",
        latest_turn=cleaned_latest,
        active_turns=[],
    )


@dc.dataclass(frozen=True, slots=True)
class RecencyCandidate:
    """One member of a multi-session family needing a ``latestHistoryAt`` probe."""

    session_id: str
    expected_activity_event_id: int
    root_archived: bool
    last_message_at: float | None
    expected_enrichment_fence_id: int | None = None
    expected_stored_message_time_null: bool = False
    expected_message_evidence_revision: int | None = None


def _resolve_root_id(
    session_id: str,
    by_id: cabc.Mapping[str, RawSession],
    resolved: dict[str, str],
) -> str:
    """Follow present ``parentSessionId`` links deterministically, breaking cycles.

    Returns
    -------
    str
        Canonical family root session identifier matching ``src/session-families.ts``.
    """
    path: list[str] = []
    indices: dict[str, int] = {}
    current = session_id
    root_id: str | None = None
    while root_id is None:
        if current in resolved:
            root_id = resolved[current]
            break
        if current in indices:
            root_id = min(path[indices[current] :])
            break
        indices[current] = len(path)
        path.append(current)
        parent = by_id[current].parent_session_id
        if parent not in by_id:
            root_id = current
        else:
            current = parent
    for member_id in path:
        resolved[member_id] = root_id
    return root_id


def resolve_multi_session_families(
    sessions: cabc.Sequence[RawSession],
) -> dict[str, tuple[RawSession, ...]]:
    """Group catalogue rows into families with at least two present members.

    Returns
    -------
    dict[str, tuple[RawSession, ...]]
        Mapping from canonical root session ID to sorted family members.
    """
    ordered = sorted(sessions, key=lambda row: row.id)
    by_id = {row.id: row for row in ordered}
    resolved: dict[str, str] = {}
    groups: dict[str, list[RawSession]] = {}
    for row in ordered:
        root_id = _resolve_root_id(row.id, by_id, resolved)
        groups.setdefault(root_id, []).append(row)
    return {
        root_id: tuple(members)
        for root_id, members in groups.items()
        if len(members) >= MIN_MULTI_SESSION_FAMILY_SIZE
    }


def priority_order_key(
    *, is_archived: bool, last_message_at: float, session_id: str
) -> tuple[bool, float, str]:
    """Order unarchived and recently active candidates ahead of archived ones.

    Returns
    -------
    tuple[bool, float, str]
        Deterministic sort key prioritizing unarchived recent sessions.
    """
    return (is_archived, -last_message_at, session_id)


def _projected_session_id(projection: cabc.Mapping[str, object]) -> str | None:
    """Admit only a string identity from an untrusted session projection.

    Returns
    -------
    str or None
        Session identifier, or none when the projection has no usable identity.
    """
    session_id = projection.get("sessionId")
    return session_id if isinstance(session_id, str) else None


def _unknown_activity_candidate(
    projection: cabc.Mapping[str, object],
    catalogue_by_id: cabc.Mapping[str, RawSession],
) -> UnknownActivityCandidate | None:
    """Describe one eligible unknown projection using its catalogue evidence.

    Returns
    -------
    UnknownActivityCandidate or None
        Candidate details, or no candidate for a removed or known session.
    """
    session_id = _projected_session_id(projection)
    if session_id is None or projection.get("removed") is True:
        return None
    if projection.get("state") != "unknown":
        return None
    return _candidate_with_catalogue_facts(
        session_id, projection, catalogue_by_id.get(session_id)
    )


def _candidate_with_catalogue_facts(
    session_id: str,
    projection: cabc.Mapping[str, object],
    raw: RawSession | None,
) -> UnknownActivityCandidate:
    """Use a matching catalogue row when present, else projection fallbacks.

    Returns
    -------
    UnknownActivityCandidate
        Activity candidate with ordering and idle evidence from the best source.
    """
    if raw is None:
        is_archived = bool(projection.get("archived"))
        last_message_at = 0.0
        is_idle = False
    else:
        is_archived = raw.is_archived
        last_message_at = finite_timestamp(raw.last_message_at) or 0.0
        is_idle = raw.status is not None and raw.status.type == "idle"
    return UnknownActivityCandidate(
        session_id=session_id,
        expected_activity_event_id=projection_activity_watermark(projection) or 0,
        is_archived=is_archived,
        last_message_at=last_message_at,
        catalogue_idle=is_idle,
        expected_enrichment_fence_id=projection_enrichment_fence(projection),
    )


def select_unknown_activity_candidates(
    projections: cabc.Sequence[cabc.Mapping[str, object]],
    catalogue_sessions: cabc.Sequence[RawSession],
    *,
    prioritized_ids: cabc.Set[str] = frozenset(),
    start_at: int = 0,
) -> list[UnknownActivityCandidate]:
    """Select bounded ``unknown`` sessions, prioritizing stale overlays first.

    Returns
    -------
    list[UnknownActivityCandidate]
        At most ``MAX_UNKNOWN_ACTIVITY_PROBES`` candidates to observe.
    """
    catalogue_by_id = {row.id: row for row in catalogue_sessions}
    candidates: list[UnknownActivityCandidate] = []
    for projection in projections:
        candidate = _unknown_activity_candidate(projection, catalogue_by_id)
        if candidate is not None:
            candidates.append(candidate)
    candidates.sort(
        key=lambda item: (
            item.is_archived,
            item.session_id not in prioritized_ids,
            -item.last_message_at,
            item.session_id,
        )
    )
    return _rotating_page(candidates, start_at, MAX_UNKNOWN_ACTIVITY_PROBES)


def _rotating_page[T](candidates: list[T], start_at: int, size: int) -> list[T]:
    """Select a bounded wraparound page so failed candidates are revisited.

    Returns
    -------
    list[T]
        At most ``size`` candidates.
    """
    if candidates:
        start = start_at % len(candidates)
        return (candidates[start:] + candidates[:start])[:size]
    return []


def _is_recency_current(
    projection: cabc.Mapping[str, object],
    last_message_at: float | None,
    checked_message_at: cabc.Mapping[str, float | None],
) -> bool:
    """Return whether stored recency already matches watermark and message time.

    Returns
    -------
    bool
        ``True`` when no fresh ``lody session show`` call is needed.
    """
    if not recency_matches_activity_watermark(projection):
        return False
    session_id = _projected_session_id(projection)
    if session_id is not None and session_id in checked_message_at:
        return checked_message_at[session_id] == last_message_at
    return (
        "recencyCheckedMessageAt" in projection
        and projection["recencyCheckedMessageAt"] == last_message_at
    )


def recency_matches_activity_watermark(
    projection: cabc.Mapping[str, object],
) -> bool:
    """Check the persisted recency flag against the current activity watermark.

    Returns
    -------
    bool
        Whether a prior recency read covered this projection's execution.
    """
    return projection.get("recencyChecked") is True and projection.get(
        "recencyActivityEventId"
    ) == (projection_activity_watermark(projection) or 0)


def _recency_candidate(
    member: RawSession,
    projection: cabc.Mapping[str, object] | None,
    checked_message_at: cabc.Mapping[str, float | None],
    *,
    root_archived: bool,
) -> RecencyCandidate | None:
    """Select one present family member when its recency evidence needs refresh.

    Returns
    -------
    RecencyCandidate or None
        Missing or stale recency candidate, or none for a current or removed row.
    """
    if projection is None or projection.get("removed") is True:
        return None
    last_msg = finite_timestamp(member.last_message_at)
    if _is_recency_current(projection, last_msg, checked_message_at):
        return None
    return RecencyCandidate(
        session_id=member.id,
        expected_activity_event_id=projection_activity_watermark(projection) or 0,
        root_archived=root_archived,
        last_message_at=last_msg,
        expected_enrichment_fence_id=projection_enrichment_fence(projection),
        expected_stored_message_time_null=projection.get("lastMessageAt") is None,
        expected_message_evidence_revision=projection_message_revision(projection),
    )


def _family_recency_candidates(
    members: tuple[RawSession, ...],
    projections_by_id: cabc.Mapping[str, cabc.Mapping[str, object]],
    checked_message_at: cabc.Mapping[str, float | None],
    *,
    root_archived: bool,
) -> list[RecencyCandidate]:
    """Select stale members of one family in catalogue order.

    Returns
    -------
    list[RecencyCandidate]
        Members requiring a fresh recency read.
    """
    candidates = (
        _recency_candidate(
            member,
            projections_by_id.get(member.id),
            checked_message_at,
            root_archived=root_archived,
        )
        for member in members
    )
    return [candidate for candidate in candidates if candidate is not None]


def select_recency_candidates(
    projections: cabc.Sequence[cabc.Mapping[str, object]],
    catalogue_sessions: cabc.Sequence[RawSession],
    *,
    checked_message_at: cabc.Mapping[str, float | None],
    start_at: int = 0,
) -> list[RecencyCandidate]:
    """Select multi-session family members whose recency is missing or stale.

    Returns
    -------
    list[RecencyCandidate]
        At most ``MAX_RECENCY_PROBES`` multi-session family members to probe.
    """
    families = resolve_multi_session_families(catalogue_sessions)
    if not families:
        return []
    raw_by_id = {row.id: row for row in catalogue_sessions}
    proj_by_id = {
        sid: proj
        for proj in projections
        if (sid := _projected_session_id(proj)) is not None
    }
    candidates: list[RecencyCandidate] = []
    for root_id, members in families.items():
        root_archived = raw_by_id[root_id].is_archived
        candidates.extend(
            _family_recency_candidates(
                members,
                proj_by_id,
                checked_message_at,
                root_archived=root_archived,
            )
        )
    candidates.sort(
        key=lambda item: priority_order_key(
            is_archived=item.root_archived,
            last_message_at=item.last_message_at or 0.0,
            session_id=item.session_id,
        )
    )
    return _rotating_page(candidates, start_at, MAX_RECENCY_PROBES)
