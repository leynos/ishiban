"""Choose which read, if any, could tell the board more about a live session.

``QuietRow`` holds typed facts that ``ishiban.storage.quiet_rows`` decodes from
one stored projection. ``QuietScope`` holds the collector's own facts for one
scan: the current generation, the catalogue membership and the providers that
have a reader. ``quiet_session`` joins them into the value that
``ishiban.quiet_queue`` orders. The rules here decide eligibility only; the
queue decides timing.
"""

import dataclasses as dc

from ishiban.background_policy import LIVE_STATUS_RECENCY_WINDOW_MS, TERMINAL_STAGES
from ishiban.quiet_queue import (
    BASE_WAIT_SECONDS,
    PollKind,
    QuietSession,
    SessionActivity,
)
from ishiban.runtime_evidence import ProjectionEvidence, is_stale_active_projection
from ishiban.session_registry import LEGACY_PROVIDER


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class QuietRow:
    """Decoded facts of one session, including its admission flags.

    ``has_background_work`` covers native work only. Schedules and automations
    come from the catalogue, so no poll can confirm or clear them.
    """

    provider: str
    session_id: str
    activity: SessionActivity
    evidence: ProjectionEvidence
    upstream_workspace: str | None = None
    is_archived: bool = False
    stage: str | None = None
    has_background_work: bool = False
    is_settled: bool = False
    has_finished_turn: bool = False
    is_turn_checked: bool = False
    changed_at: float | None = None


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class PollRoutes:
    """Providers with a reader for each kind of poll.

    For example, an injected source without a Lody reader repairs nothing.
    """

    activity: frozenset[tuple[str, str]] = frozenset()
    background: frozenset[tuple[str, str]] = frozenset()
    has_lody: bool = False

    def supports(self, row: QuietRow, readers: frozenset[tuple[str, str]]) -> bool:
        """Require the exact upstream workspace for a peer.

        Returns
        -------
        bool
            For example, a peer without an ownership binding cannot be read.
        """
        if row.provider == LEGACY_PROVIDER:
            return self.has_lody
        return (
            row.upstream_workspace is not None
            and (row.provider, row.upstream_workspace) in readers
        )


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class QuietScope:
    """Collector facts shared by every session in one scan.

    ``idle_ids`` are the sessions that the latest catalogue reports idle, and
    ``published_ids`` those whose catalogue entry can accept a native status.
    """

    routes: PollRoutes
    generation: int
    now_ms: int
    idle_ids: frozenset[str] = frozenset()
    published_ids: frozenset[str] = frozenset()


def _contradicts_catalogue(row: QuietRow, scope: QuietScope) -> bool:
    """Find an active state that ended while the collector was not attached.

    Returns
    -------
    bool
        True when an older generation left a session active and the catalogue
        now reports it idle.
    """
    return row.session_id in scope.idle_ids and is_stale_active_projection(
        row.evidence, generation=scope.generation
    )


def _accepts_background(row: QuietRow, scope: QuietScope) -> bool:
    """Check that a native status could be read, published and shown.

    Returns
    -------
    bool
        False for a merged or closed session.
    """
    return (
        scope.routes.supports(row, scope.routes.background)
        and row.session_id in scope.published_ids
        and row.stage not in TERMINAL_STAGES
    )


def _poll_kind(row: QuietRow, scope: QuietScope) -> PollKind | None:
    """Pick the one read that applies, preferring a known contradiction.

    Returns
    -------
    PollKind or None
        None for a running session, a finished stage or a missing reader.
    """
    can_repair = scope.routes.has_lody and row.provider == LEGACY_PROVIDER
    if can_repair and _contradicts_catalogue(row, scope):
        return PollKind.REPAIR
    match row.activity.state:
        case "unknown" if scope.routes.supports(row, scope.routes.activity):
            return PollKind.ACTIVITY
        case "idle" if _accepts_background(row, scope):
            return PollKind.BACKGROUND
        case _:
            return None


def quiet_session(row: QuietRow, scope: QuietScope) -> QuietSession | None:
    """Describe one stored session for the queue.

    The activity window applies only to background checks. An idle session
    leaves the queue a day after its last message unless it still shows
    native background work.

    Returns
    -------
    QuietSession or None
        None for archived or removed sessions. A live session stays visible
        even without a reader, so the queue can recognize its next turn end.
    """
    if row.is_archived or row.evidence.removed:
        return None
    kind = _poll_kind(row, scope)
    last = row.activity.last_message_at
    is_in_window = (
        last is not None and last >= scope.now_ms - LIVE_STATUS_RECENCY_WINDOW_MS
    )
    return QuietSession(
        session_id=row.session_id,
        activity=row.activity,
        kind=kind,
        has_background_work=row.has_background_work,
        is_settled=row.is_settled,
        has_finished_turn=row.has_finished_turn,
        is_turn_checked=row.is_turn_checked,
        changed_at=row.changed_at,
        has_fresh_message=last is None
        or last > scope.now_ms - BASE_WAIT_SECONDS * 1000,
        is_recent=kind is not PollKind.BACKGROUND
        or row.has_background_work
        or is_in_window,
    )


def quiet_seconds(session: QuietSession, now_ms: int) -> float:
    """Measure how long ago the latest known change to a session arrived.

    Returns
    -------
    float
        Seconds, never negative. Without any time nothing shows that the
        session is quiet yet, so its wait starts now.
    """
    times = (session.activity.last_message_at, session.changed_at)
    changes = [at for at in times if at is not None]
    return max(0.0, (now_ms - max(changes)) / 1000) if changes else 0.0
