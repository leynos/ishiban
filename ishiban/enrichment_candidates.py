"""Pure candidate selection for collector-owned activity and recency enrichment.

Select unknown activity and stale multi-session family recency from persisted
``EnrichmentProjection`` rows and domain ``CatalogueFacts`` without I/O. This
module owns eligibility, ordering and contradiction rules only; it never
performs side effects or reads Lody protocol structs. Candidate fence and
message-revision tokens pass unchanged to guarded storage writers, while
``ishiban.enrichment_selection`` pages results for collector sweeps.
"""

import dataclasses as dc
import typing as typ

import msgspec

from ishiban.background_policy import finite_timestamp
from ishiban.enrichment_families import resolve_multi_session_families
from ishiban.runtime_evidence import STALE_ACTIVE_STATES

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import CatalogueFacts, ConfirmedIdleFacts, ObservedSession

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


@dc.dataclass(frozen=True, slots=True)
class EnrichmentProjection:
    """Typed domain view of one persisted session for candidate selection.

    The fence and message-revision values are opaque storage tokens forwarded
    unchanged to guarded writers for validation.
    """

    session_id: str
    is_removed: bool
    state: str | None
    is_archived: bool
    activity_watermark: int
    enrichment_fence: int
    recency_checked: bool
    recency_activity_event_id: int | None
    has_checked_message_at: bool
    checked_message_at: float | None
    stored_message_time_null: bool
    message_revision: int


@dc.dataclass(frozen=True, slots=True)
class RecencyEvidence:
    """Minimal persisted facts that decide published recency availability.

    For example, missing ``recencyActivityEventId`` publishes ``pending``.
    """

    recency_checked: bool
    recency_activity_event_id: int | None
    activity_watermark: int | None


type RecencyState = typ.Literal["available", "pending"]


def classify_confirmed_idle(facts: ConfirmedIdleFacts) -> bool:
    """Decide whether persisted status rules out an orphaned active turn.

    For example, persisted idle with an active turn is contrary evidence.

    Returns
    -------
    bool
        True only for persisted idle without an active turn.
    """
    return facts.persisted_state == "idle" and not facts.has_active_turn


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


def _unknown_activity_candidate(
    projection: EnrichmentProjection,
    catalogue_by_id: cabc.Mapping[str, CatalogueFacts],
) -> UnknownActivityCandidate | None:
    """Describe one eligible unknown projection using its catalogue evidence.

    Returns
    -------
    UnknownActivityCandidate or None
        Candidate details, or no candidate for a removed or known session.
    """
    session_id = projection.session_id
    if projection.is_removed:
        return None
    if projection.state != "unknown":
        return None
    return _candidate_with_catalogue_facts(
        session_id, projection, catalogue_by_id.get(session_id)
    )


def _candidate_with_catalogue_facts(
    session_id: str,
    projection: EnrichmentProjection,
    raw: CatalogueFacts | None,
) -> UnknownActivityCandidate:
    """Use a matching catalogue row when present, else projection fallbacks.

    Returns
    -------
    UnknownActivityCandidate
        Activity candidate with ordering and idle evidence from the best source.
    """
    if raw is None:
        is_archived = projection.is_archived
        last_message_at = 0.0
        is_idle = False
    else:
        is_archived = raw.is_archived
        last_message_at = finite_timestamp(raw.last_message_at) or 0.0
        is_idle = raw.catalogue_idle
    return UnknownActivityCandidate(
        session_id=session_id,
        expected_activity_event_id=projection.activity_watermark,
        is_archived=is_archived,
        last_message_at=last_message_at,
        catalogue_idle=is_idle,
        expected_enrichment_fence_id=projection.enrichment_fence,
    )


def select_unknown_activity_candidates(
    projections: cabc.Sequence[EnrichmentProjection],
    catalogue_sessions: cabc.Sequence[CatalogueFacts],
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
    catalogue_by_id = {row.session_id: row for row in catalogue_sessions}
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


def _checked_recency_matches_message(
    projection: EnrichmentProjection,
    last_message_at: float | None,
) -> bool:
    """Return whether a checked recency read matches the last message time.

    Returns
    -------
    bool
        ``True`` when the stored read covered this message timestamp.
    """
    return (
        projection.has_checked_message_at
        and projection.checked_message_at == last_message_at
    )


def _is_recency_current(
    projection: EnrichmentProjection,
    last_message_at: float | None,
) -> bool:
    """Return whether stored recency already matches watermark and message time.

    Returns
    -------
    bool
        ``True`` when no fresh ``lody session show`` call is needed.
    """
    if not _checked_recency_matches_message(projection, last_message_at):
        return False
    return recency_matches_activity_watermark(projection)


def recency_matches_activity_watermark(
    projection: EnrichmentProjection | RecencyEvidence,
) -> bool:
    """Check the persisted recency flag against the current activity watermark.

    Returns
    -------
    bool
        Whether a prior recency read covered this projection's execution.
    """
    return (
        projection.recency_checked
        and projection.activity_watermark is not None
        and projection.recency_activity_event_id == projection.activity_watermark
    )


def recency_state(
    projection: EnrichmentProjection | RecencyEvidence,
) -> RecencyState:
    """Publish explicit recency availability for one session projection.

    For example, a checked read matching the execution watermark publishes
    ``available``; otherwise the state is ``pending``.

    Returns
    -------
    RecencyState
        ``available`` when confirmed recency covers the current execution,
        otherwise ``pending``.
    """
    if recency_matches_activity_watermark(projection):
        return "available"
    return "pending"


def _recency_candidate(
    member: CatalogueFacts,
    projection: EnrichmentProjection | None,
    *,
    root_archived: bool,
) -> RecencyCandidate | None:
    """Select one present family member when its recency evidence needs refresh.

    Returns
    -------
    RecencyCandidate or None
        Missing or stale recency candidate, or none for a current or removed row.
    """
    if projection is None or projection.is_removed:
        return None
    last_msg = finite_timestamp(member.last_message_at)
    if _is_recency_current(projection, last_msg):
        return None
    return RecencyCandidate(
        session_id=member.session_id,
        expected_activity_event_id=projection.activity_watermark,
        root_archived=root_archived,
        last_message_at=last_msg,
        expected_enrichment_fence_id=projection.enrichment_fence,
        expected_stored_message_time_null=projection.stored_message_time_null,
        expected_message_evidence_revision=projection.message_revision,
    )


def _family_recency_candidates(
    members: tuple[CatalogueFacts, ...],
    projections_by_id: cabc.Mapping[str, EnrichmentProjection],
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
            projections_by_id.get(member.session_id),
            root_archived=root_archived,
        )
        for member in members
    )
    return [candidate for candidate in candidates if candidate is not None]


def select_recency_candidates(
    projections: cabc.Sequence[EnrichmentProjection],
    catalogue_sessions: cabc.Sequence[CatalogueFacts],
    *,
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
    raw_by_id = {row.session_id: row for row in catalogue_sessions}
    proj_by_id = {projection.session_id: projection for projection in projections}
    candidates: list[RecencyCandidate] = []
    for root_id, members in families.items():
        root_archived = raw_by_id[root_id].is_archived
        candidates.extend(
            _family_recency_candidates(
                members,
                proj_by_id,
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
