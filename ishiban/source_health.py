"""Decide source health, generation access and attachment conflicts.

A diagnostic recorder captures its phase before it awaits the store write lock,
so its write can run after a refresh has already published a later phase in the
same generation. The quiet startup phase precedes ``following``; every other
state, including ``disconnected`` and ``stopped``, describes a distinct event
rather than a position in that sequence.

The journal adapters evaluate these decisions against the generation they
locked. Only a new attachment from the original workspace can restart a
disabled source.
"""

import dataclasses as dc
import typing as typ

type HealthState = typ.Literal[
    "connecting",
    "catalogue_ready",
    "following",
    "disconnected",
    "stopped",
    "error",
    "disabled",
]
PHASE_ORDER = {"connecting": 0, "catalogue_ready": 1, "following": 2}


@dc.dataclass(frozen=True, slots=True)
class HealthWrite:
    """One health write's outcome: its cursor and whether it committed.

    A stale captured phase is discarded whole, leaving the stored state and its
    cursor untouched; ``is_written`` makes that visible to the caller.
    ``superseded_by`` then names the later phase, so that a caller whose
    diagnostic still matters can report it against that phase instead.
    """

    cursor: int
    is_written: bool
    superseded_by: HealthState | None = None

    @classmethod
    def stale(cls, cursor: int, previous: str, requested: str) -> HealthWrite:
        """Describe a discarded write.

        Returns
        -------
        HealthWrite
            For example, a disabled source names no phase to retry with.
        """
        later = previous if is_stale_phase(previous, requested) else None
        return cls(
            cursor,
            is_written=False,
            superseded_by=typ.cast("HealthState | None", later),
        )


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


@dc.dataclass(frozen=True, slots=True)
class HealthReport:
    """Request one source phase and a replacement diagnostic, if any."""

    state: HealthState
    summary: str | None = None

    def __post_init__(self) -> None:
        """Validate the phase even for untyped callers.

        Raises
        ------
        ValueError
            For example, provider error text cannot act as a health state.
        """
        if self.state not in typ.get_args(HealthState.__value__):
            message = "Invalid source health state."
            raise ValueError(message)

    def accepts_previous(self, previous: str) -> bool:
        """Decide whether a health report can replace a stored phase.

        Returns
        -------
        bool
            For example, a disabled worker cannot start following again.
        """
        return previous != "disabled" and not is_stale_phase(previous, self.state)


def conflict_report(
    registered: str, requested: str, previous: str
) -> HealthReport | None:
    """Fence a conflicting attachment once without changing the binding.

    Returns
    -------
    HealthReport or None
        For example, repeating the same conflict cannot advance a disabled generation.
    """
    if registered == requested or previous == "disabled":
        return None
    return HealthReport(
        "disabled", "Source disabled because the configured workspace changed."
    )


@dc.dataclass(frozen=True, slots=True)
class SourceGeneration:
    """Read the durable attachment without deciding which command to execute."""

    generation: int
    state: HealthState

    @property
    def writable(self) -> int | None:
        """Allow a disabled attachment to resume only via a new generation.

        Returns
        -------
        int or None
            For example, a disabled worker retains only checkpoint access.
        """
        return None if self.state == "disabled" else self.generation

    @property
    def current(self) -> int | None:
        """Choose whether a reader can start new work on this generation.

        Returns
        -------
        int or None
            For example, a disconnected peer cannot admit a live sweep.
        """
        return None if self.state in {"disconnected", "stopped"} else self.writable
