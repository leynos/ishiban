"""Pure bounded selection policy for native background-status probes.

The Lody adapter translates wire sessions into ``LiveStatusCandidate`` values
before selection, so this module performs no wire decoding and holds no
subprocess, storage or clock effects. ``ishiban.live_background_probe`` owns
that translation and the probe itself.
"""

import dataclasses as dc
import math
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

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


@dc.dataclass(frozen=True, slots=True)
class LiveStatusCandidate:
    """One domain-shaped session eligible for native status probing.

    ``last_activity_ms`` is a finite epoch-millisecond value or ``None``; the
    adapter rejects non-finite wire timestamps before constructing a candidate.

    Examples
    --------
    >>> candidate = LiveStatusCandidate("s1", False, True, 1_000.0)
    >>> candidate.persisted_idle
    True
    """

    session_id: str
    is_archived: bool
    persisted_idle: bool
    last_activity_ms: float | None = None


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


def finite_timestamp(value: int | float | None) -> float | None:
    """Normalize a wire millisecond timestamp, rejecting non-finite values.

    Returns
    -------
    float or None
        Finite numeric timestamp, or ``None`` when absent or non-finite.
    """
    if value is None or not math.isfinite(value):
        return None
    return float(value)


def _is_live_status_candidate(
    candidate: LiveStatusCandidate,
    *,
    stage: str | None,
    tracked_active: frozenset[str],
    cutoff_ms: int,
) -> bool:
    """Check whether one session qualifies for live-status probing.

    Returns
    -------
    bool
        ``True`` when the session is unarchived, non-terminal, persisted idle,
        and either recently active or already marked with native background work.
    """
    if candidate.is_archived or stage in TERMINAL_STAGES:
        return False
    if not candidate.persisted_idle:
        return False
    if candidate.session_id in tracked_active:
        return True
    last_activity = candidate.last_activity_ms
    return last_activity is not None and last_activity >= cutoff_ms


def select_live_status_candidates(
    candidates: cabc.Sequence[LiveStatusCandidate],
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
        candidates,
        stages=stages,
        tracked_active=tracked_active,
        now_ms=now_ms,
    )[:MAX_LIVE_STATUS_PROBES]


def ordered_live_status_candidates(
    candidates: cabc.Sequence[LiveStatusCandidate],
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
        candidate
        for candidate in candidates
        if _is_live_status_candidate(
            candidate,
            stage=stages.get(candidate.session_id),
            tracked_active=tracked_active,
            cutoff_ms=cutoff_ms,
        )
    ]
    eligible.sort(
        key=lambda candidate: (
            0 if candidate.session_id in tracked_active else 1,
            -(candidate.last_activity_ms or 0.0),
            candidate.session_id,
        )
    )
    return [candidate.session_id for candidate in eligible]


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
