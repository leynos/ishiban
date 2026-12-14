"""Keep bounded schedule-scan state and page verification independent of Lody.

``ishiban.background_schedule`` translates decoded pages into these pure
rules. ``ishiban.background_state`` retains the proposed ``ScheduleScan``
checkpoint for the collector's next refresh, and the tracker commits it as a
command. A read never mutates the checkpoint it is handed.

For example, ``scan.resume(known_ids)`` returns the state to read from and an
optional reset reason; ``scan.completed(found, is_single_page=False)`` returns
a proposed replacement scan and whether the result is safe to publish.
"""

import dataclasses as dc
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

MAX_SCHEDULE_MATCHES = 8_192
MAX_SCHEDULE_MATCH_BYTES = 4 * 1024 * 1024
MAX_SCHEDULE_OFFSET = 9_223_372_036_854_775_807

type ScheduleFailure = typ.Literal["deadline", "protocol", "cli", "capacity"]
type ScheduleReason = typ.Literal["scan_changed", "catalogue_changed"]


@dc.dataclass(frozen=True, slots=True)
class ScheduleScan:
    """Retain validated progress until one complete schedule result is safe.

    The record is immutable: every transition returns a proposed replacement
    instead of mutating the caller's checkpoint. The owning command decides
    whether to commit that proposal.
    """

    next_offset: int = 0
    matched_sessions: frozenset[str] = frozenset()
    known_session_ids: frozenset[str] | None = None
    previous_complete: frozenset[str] | None = None

    def resume(self, known_session_ids: frozenset[str] | None) -> ScheduleResume:
        """Start one refresh from retained progress, resetting on a new catalogue.

        Returns
        -------
        ScheduleResume
            The scan to read from, its offset and matches, and an optional
            ``catalogue_changed`` reset reason.
        """
        reason: ScheduleReason | None = None
        scan = self
        if self.known_session_ids != known_session_ids:
            if self.known_session_ids is not None and self.next_offset:
                reason = "catalogue_changed"
            scan = dc.replace(self.discarded(), known_session_ids=known_session_ids)
        offset, sessions = scan.next_offset, scan.matched_sessions
        return ScheduleResume(
            scan=dc.replace(scan, next_offset=0, matched_sessions=frozenset()),
            offset=offset,
            sessions=set(sessions),
            reason=reason,
        )

    def discarded(self) -> ScheduleScan:
        """Return a checkpoint with uncertain progress and verification cleared.

        Returns
        -------
        ScheduleScan
            The proposed checkpoint after discarding partial evidence.
        """
        return dc.replace(
            self,
            next_offset=0,
            matched_sessions=frozenset(),
            previous_complete=None,
        )

    def checkpointed(self, offset: int, sessions: cabc.Iterable[str]) -> ScheduleScan:
        """Return a checkpoint retaining only validated page progress.

        Returns
        -------
        ScheduleScan
            The proposed checkpoint for the next bounded refresh.
        """
        return dc.replace(
            self, next_offset=offset, matched_sessions=frozenset(sessions)
        )

    def completed(
        self, sessions: frozenset[str], *, is_single_page: bool
    ) -> ScheduleVerdict:
        """Record one complete scan and decide whether it may be published.

        Returns
        -------
        ScheduleVerdict
            The proposed checkpoint, whether this complete result is safe to
            publish, and an optional ``scan_changed`` verification reason.
        """
        if self.previous_complete is None and is_single_page:
            return ScheduleVerdict(
                scan=dc.replace(self, previous_complete=None), is_accepted=True
            )
        if self.previous_complete == sessions:
            return ScheduleVerdict(
                scan=dc.replace(self, previous_complete=None), is_accepted=True
            )
        reason: ScheduleReason | None = (
            None if self.previous_complete is None else "scan_changed"
        )
        return ScheduleVerdict(
            scan=dc.replace(self, previous_complete=sessions),
            is_accepted=False,
            reason=reason,
        )


@dc.dataclass(frozen=True, slots=True)
class ScheduleResume:
    """The scan to read from, its retained progress and an optional reset reason."""

    scan: ScheduleScan
    offset: int
    sessions: set[str]
    reason: ScheduleReason | None = None


@dc.dataclass(frozen=True, slots=True)
class ScheduleVerdict:
    """One proposed checkpoint and whether its complete scan may be published."""

    scan: ScheduleScan
    is_accepted: bool
    reason: ScheduleReason | None = None


@dc.dataclass(frozen=True, slots=True)
class ScheduleAdvance:
    """One bounded scan step, its proposed checkpoint and failure category.

    ``scan`` is a proposal, not committed state, so it is excluded from result
    identity and representation. The owning command retains it.
    """

    sessions: frozenset[str] = frozenset()
    available: bool = False
    failure_kind: ScheduleFailure | None = None
    scan: ScheduleScan = dc.field(
        default_factory=ScheduleScan, compare=False, repr=False
    )


class InvalidScheduleOffsetError(ValueError):
    """A page continuation moved backwards or outside the bounded range."""


def checked_next_offset(next_offset: int | None, current: int) -> int | None:
    """Accept a strictly forward continuation inside the signed range.

    Returns
    -------
    int or None
        Valid continuation, or None on the final page.

    Raises
    ------
    InvalidScheduleOffsetError
        If the continuation repeats, reverses or exceeds the supported range.
    """
    if next_offset is not None and not current < next_offset <= MAX_SCHEDULE_OFFSET:
        raise InvalidScheduleOffsetError
    return next_offset


def retain_page_matches(
    sessions: set[str],
    page_sessions: set[str],
    known_session_ids: frozenset[str] | None,
) -> bool:
    """Retain eligible matches within the standalone scan memory budget.

    Returns
    -------
    bool
        Whether accumulated matches fit the applicable bound.
    """
    if known_session_ids is not None:
        page_sessions.intersection_update(known_session_ids)
    sessions.update(page_sessions)
    if known_session_ids is not None:
        return True
    if len(sessions) > MAX_SCHEDULE_MATCHES:
        return False
    return (
        sum(len(session_id.encode()) for session_id in sessions)
        <= MAX_SCHEDULE_MATCH_BYTES
    )
