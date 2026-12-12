"""Pure bounded selection policy for native background-status probes."""

import dataclasses as dc
import math
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.protocol import RawSession

LIVE_STATUS_RECENCY_WINDOW_MS = 24 * 60 * 60 * 1000
MAX_LIVE_STATUS_PROBES = 64
TERMINAL_STAGES = frozenset({"merged", "closed"})


@dc.dataclass(frozen=True, slots=True)
class NativeStatusFacts:
    """Validated status facts independent of Lody's JSON envelope."""

    persisted_state: str | None
    live_state: str | None
    live_source: str | None
    has_active_turn: bool = dc.field(kw_only=True)


def classify_native_background(facts: NativeStatusFacts) -> bool | None:
    """Classify confirmed out-of-turn machine work without I/O.

    Returns
    -------
    bool or None
        Confirmed active, confirmed inactive, or unavailable evidence.

    Examples
    --------
    >>> facts = NativeStatusFacts("idle", "running", "machine", has_active_turn=False)
    >>> classify_native_background(facts)
    True
    """
    if facts.persisted_state is None:
        return None
    if facts.has_active_turn or facts.persisted_state != "idle":
        return False
    if (facts.live_state, facts.live_source) == ("running", "machine"):
        return True
    if facts.live_state in {"unknown", "idle"}:
        return False
    return None


def _finite_timestamp(value: int | float | None) -> float | None:
    """Normalize a JSON numeric millisecond timestamp, rejecting non-finite values.

    Returns
    -------
    float or None
        Finite numeric timestamp, or ``None`` when absent or non-finite.
    """
    if value is None or not math.isfinite(value):
        return None
    return float(value)


def _is_live_status_candidate(
    session: RawSession,
    *,
    stage: str | None,
    tracked_active: frozenset[str],
    cutoff_ms: int,
) -> bool:
    """Check whether one catalogue session qualifies for live-status probing.

    Returns
    -------
    bool
        ``True`` when the session is unarchived, non-terminal, persisted idle,
        and either recently active or already marked with native background work.
    """
    if session.is_archived or stage in TERMINAL_STAGES:
        return False
    if session.status is not None and session.status.type != "idle":
        return False
    if session.id in tracked_active:
        return True
    last_msg = _finite_timestamp(session.last_message_at)
    return last_msg is not None and last_msg >= cutoff_ms


def select_live_status_candidates(
    sessions: cabc.Sequence[RawSession],
    *,
    stages: cabc.Mapping[str, str],
    tracked_active: frozenset[str],
    now_ms: int,
) -> list[str]:
    """Select bounded recent idle candidates, prioritizing active holds first.

    Returns
    -------
    list[str]
        At most ``MAX_LIVE_STATUS_PROBES`` IDs, active holds first.
    """
    return ordered_live_status_candidates(
        sessions,
        stages=stages,
        tracked_active=tracked_active,
        now_ms=now_ms,
    )[:MAX_LIVE_STATUS_PROBES]


def ordered_live_status_candidates(
    sessions: cabc.Sequence[RawSession],
    *,
    stages: cabc.Mapping[str, str],
    tracked_active: frozenset[str],
    now_ms: int,
) -> list[str]:
    """Order every eligible candidate before the sweeper rotates its bounded page.

    Returns
    -------
    list[str]
        Active holds first, followed by recent idle session IDs.
    """
    cutoff_ms = now_ms - LIVE_STATUS_RECENCY_WINDOW_MS
    eligible = [
        session
        for session in sessions
        if _is_live_status_candidate(
            session,
            stage=stages.get(session.id),
            tracked_active=tracked_active,
            cutoff_ms=cutoff_ms,
        )
    ]
    eligible.sort(
        key=lambda session: (
            0 if session.id in tracked_active else 1,
            -(_finite_timestamp(session.last_message_at) or 0.0),
            session.id,
        )
    )
    return [session.id for session in eligible]


def rotating_live_candidates(
    ordered: list[str], rotation_index: int
) -> tuple[list[str], int]:
    """Choose one bounded page while advancing through all eligible IDs.

    Returns
    -------
    tuple[list[str], int]
        Selected IDs and next rotation index.

    Examples
    --------
    >>> rotating_live_candidates(["a", "b"], 1)
    (['b', 'a'], 3)
    """
    if not ordered:
        return [], rotation_index
    start = rotation_index % len(ordered)
    selected = (ordered[start:] + ordered[:start])[:MAX_LIVE_STATUS_PROBES]
    return selected, rotation_index + len(selected)
