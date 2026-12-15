"""Order the collector health phases so a stale capture cannot replace a newer one.

A diagnostic recorder captures its phase before it awaits the store write lock,
so its write can run after a refresh has already published a later phase in the
same generation. The quiet startup phase precedes ``following``; every other
state, including ``disconnected`` and ``stopped``, describes a distinct event
rather than a position in that sequence.

This module owns only that ordering rule. ``ishiban.storage.writer`` applies it
at the single health write, so every caller inherits it.
"""

import dataclasses as dc

PHASE_ORDER = {"connecting": 0, "catalogue_ready": 1, "following": 2}


@dc.dataclass(frozen=True, slots=True)
class HealthWrite:
    """One health write's outcome: its cursor and whether it committed.

    A stale captured phase is discarded whole, leaving the stored state and its
    cursor untouched; ``is_written`` makes that visible to the caller.
    """

    cursor: int
    is_written: bool


def is_stale_phase(previous: str, requested: str) -> bool:
    """Return whether ``requested`` predates ``previous`` in one generation.

    A state outside the ordered startup phases is never stale, so a genuine
    transition such as ``disconnected`` always applies.

    Returns
    -------
    bool
        True only when both states are ordered phases and ``requested`` ranks
        below ``previous``.

    Examples
    --------
    >>> is_stale_phase("following", "catalogue_ready")
    True
    >>> is_stale_phase("following", "disconnected")
    False
    >>> is_stale_phase("catalogue_ready", "following")
    False
    """
    previous_rank = PHASE_ORDER.get(previous)
    requested_rank = PHASE_ORDER.get(requested)
    if previous_rank is None or requested_rank is None:
        return False
    return requested_rank < previous_rank
