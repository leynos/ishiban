"""Classify native background status and bound its activity window.

``ishiban.native_status_reader`` translates a wire status into
``NativeStatusFacts`` before classification, so this module performs no wire
decoding and holds no subprocess, storage or clock effects.
``ishiban.quiet_selection`` applies the activity window and the terminal
stages when it chooses which sessions to poll.
"""

import dataclasses as dc
import math

LIVE_STATUS_RECENCY_WINDOW_MS = 24 * 60 * 60 * 1000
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
