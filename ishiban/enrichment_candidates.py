"""Pure candidate selection for collector-owned activity and recency enrichment.

This module has no subprocess, storage, or clock side effects. It selects:

- non-removed projections whose ``state == "unknown"`` for bounded
  ``lody session observe --json`` backfills, and
- members of multi-session ``parentSessionId`` families (two or more present
  members) whose persisted ``latestHistoryAt`` is absent or stale.
"""

import dataclasses as dc
import typing as typ

import msgspec

from ishiban.domain import Envelope, ObservedSession
from ishiban.live_background_probe import finite_timestamp
from ishiban.runtime_evidence import STALE_ACTIVE_STATES, projection_activity_watermark

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.protocol import RawSession
    from ishiban.stale_active_reconciler import ReconcileStamp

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


def reconcile_idle_contradiction(
    observed: ObservedSession, *, is_confirmed_idle: bool
) -> ObservedSession:
    """Resolve an orphaned active turn when ``lody session status`` confirms idle.

    Some historical Lody sessions retain an unclosed turn in ``session observe``
    even though both ``session list`` and ``session status`` report
    ``status.type == "idle"`` with ``activeTurn`` absent.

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


def resolve_parent_root(
    session_id: str,
    parents: cabc.Mapping[str, str | None],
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
    while root_id is None and len(path) <= len(parents):
        if current in resolved:
            root_id = resolved[current]
            break
        if current in indices:
            root_id = min(path[indices[current] :])
            break
        indices[current] = len(path)
        path.append(current)
        parent = parents[current]
        if parent is None or parent not in parents:
            root_id = current
        else:
            current = parent
    if root_id is None:
        root_id = min(path)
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
    parents = {row.id: row.parent_session_id for row in ordered}
    resolved: dict[str, str] = {}
    groups: dict[str, list[RawSession]] = {}
    for row in ordered:
        root_id = resolve_parent_root(row.id, parents, resolved)
        groups.setdefault(root_id, []).append(row)
    return {
        root_id: tuple(members)
        for root_id, members in groups.items()
        if len(members) >= MIN_MULTI_SESSION_FAMILY_SIZE
    }


def priority_order_key(
    *, is_archived: bool, last_message_at: float, session_id: str
) -> tuple[int, float, str]:
    """Order unarchived and recently active candidates ahead of archived ones.

    Returns
    -------
    tuple[int, float, str]
        Deterministic sort key prioritizing unarchived recent sessions.
    """
    return (1 if is_archived else 0, -last_message_at, session_id)


def select_unknown_activity_candidates(
    projections: cabc.Sequence[cabc.Mapping[str, object]],
    catalogue_sessions: cabc.Sequence[RawSession],
    *,
    prioritized_ids: cabc.Set[str] = frozenset(),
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
        session_id = projection.get("sessionId")
        if not isinstance(session_id, str) or projection.get("removed") is True:
            continue
        if projection.get("state") != "unknown":
            continue
        raw = catalogue_by_id.get(session_id)
        is_archived = (
            raw.is_archived if raw is not None else bool(projection.get("archived"))
        )
        last_msg = finite_timestamp(raw.last_message_at) if raw is not None else None
        is_idle = (
            raw is not None and raw.status is not None and raw.status.type == "idle"
        )
        candidates.append(
            UnknownActivityCandidate(
                session_id=session_id,
                expected_activity_event_id=projection_activity_watermark(projection)
                or 0,
                is_archived=is_archived,
                last_message_at=last_msg or 0.0,
                catalogue_idle=is_idle,
            )
        )
    candidates.sort(
        key=lambda item: (
            0 if item.session_id in prioritized_ids else 1,
            *priority_order_key(
                is_archived=item.is_archived,
                last_message_at=item.last_message_at,
                session_id=item.session_id,
            ),
        )
    )
    return candidates[:MAX_UNKNOWN_ACTIVITY_PROBES]


def _is_recency_current(
    projection: cabc.Mapping[str, object],
    watermark: int,
    last_message_at: float | None,
    checked_message_at: cabc.Mapping[str, float | None],
) -> bool:
    """Return whether stored recency already matches watermark and message time.

    Returns
    -------
    bool
        ``True`` when no fresh ``lody session show`` call is needed.
    """
    if projection.get("recencyChecked") is not True:
        return False
    if projection.get("recencyActivityEventId") != watermark:
        return False
    session_id = projection.get("sessionId")
    if not isinstance(session_id, str) or session_id not in checked_message_at:
        return True
    return checked_message_at[session_id] == last_message_at


def select_recency_candidates(
    projections: cabc.Sequence[cabc.Mapping[str, object]],
    catalogue_sessions: cabc.Sequence[RawSession],
    *,
    checked_message_at: cabc.Mapping[str, float | None],
) -> list[RecencyCandidate]:
    """Select multi-session family members whose recency is missing or stale.

    Single-session tasks are never queued. Unarchived family roots take
    precedence over archived roots, ordered by newest message timestamp first.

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
        if isinstance((sid := proj.get("sessionId")), str)
    }
    candidates: list[RecencyCandidate] = []
    for root_id, members in families.items():
        root_archived = raw_by_id[root_id].is_archived
        for member in members:
            proj = proj_by_id.get(member.id)
            if proj is None or proj.get("removed") is True:
                continue
            watermark = projection_activity_watermark(proj) or 0
            last_msg = finite_timestamp(member.last_message_at)
            if _is_recency_current(proj, watermark, last_msg, checked_message_at):
                continue
            candidates.append(
                RecencyCandidate(
                    session_id=member.id,
                    expected_activity_event_id=watermark,
                    root_archived=root_archived,
                    last_message_at=last_msg,
                )
            )
    candidates.sort(
        key=lambda item: priority_order_key(
            is_archived=item.root_archived,
            last_message_at=item.last_message_at or 0.0,
            session_id=item.session_id,
        )
    )
    return candidates[:MAX_RECENCY_PROBES]


def build_targeted_envelope(
    workspace_id: str,
    observed: ObservedSession,
    stamp: ReconcileStamp,
    *,
    prefix: str = "enrich",
) -> Envelope:
    """Wrap one targeted persisted observation in a deduplicatable v1 envelope.

    Returns
    -------
    Envelope
        Snapshot envelope with a deterministic per-generation stream identity.
    """
    stream_id = (
        f"{prefix}:{stamp.generation}:{observed.session_id}"
        f":{stamp.expected_activity_event_id}"
    )
    return Envelope(
        version=1,
        stream_id=stream_id,
        sequence=1,
        observed_at=stamp.observed_at,
        workspace_id=workspace_id,
        type="snapshot",
        session_id=observed.session_id,
        session=observed,
    )
