"""Keep bounded schedule-scan state and page verification independent of Lody.

``ishiban.background_schedule`` translates decoded pages into these pure
rules. ``ishiban.background_state`` retains a ``ScheduleScan`` for the
collector's next refresh.
"""

import dataclasses as dc
import typing as typ

MAX_SCHEDULE_MATCHES = 8_192
MAX_SCHEDULE_MATCH_BYTES = 4 * 1024 * 1024
MAX_SCHEDULE_OFFSET = 9_223_372_036_854_775_807

type ScheduleFailure = typ.Literal["deadline", "protocol", "cli", "capacity"]
type ScheduleReason = typ.Literal["scan_changed", "catalogue_changed"]


@dc.dataclass(frozen=True, slots=True)
class ScheduleAdvance:
    """One bounded scan step and its explicit failure category, if any."""

    sessions: frozenset[str] = frozenset()
    available: bool = False
    failure_kind: ScheduleFailure | None = None


@dc.dataclass(slots=True)
class ScheduleScan:
    """Retain validated progress until one complete schedule result is safe."""

    next_offset: int = 0
    matched_sessions: set[str] = dc.field(default_factory=set)
    known_session_ids: frozenset[str] | None = None
    previous_complete: frozenset[str] | None = None
    pending_reason: ScheduleReason | None = None

    def discard(self) -> None:
        """Discard uncertain page progress and any unverified complete scan."""
        self.next_offset = 0
        self.matched_sessions = set()
        self.previous_complete = None

    def checkpoint(self, offset: int, sessions: set[str]) -> None:
        """Retain only validated page progress for the next bounded refresh."""
        self.next_offset = offset
        self.matched_sessions = sessions

    def accepts_complete(
        self, sessions: frozenset[str], *, is_single_page: bool
    ) -> bool:
        """Accept one page immediately or two agreeing complete scans.

        Returns
        -------
        bool
            Whether this complete result is safe to publish.
        """
        if self.previous_complete is None and is_single_page:
            return True
        if self.previous_complete == sessions:
            self.previous_complete = None
            return True
        if self.previous_complete is not None:
            self.pending_reason = "scan_changed"
        self.previous_complete = sessions
        return False

    def consume(self, known_session_ids: frozenset[str] | None) -> tuple[int, set[str]]:
        """Take progress and reset it if the catalogue identity set changed.

        Returns
        -------
        tuple[int, set[str]]
            Offset and matches validated before this refresh.
        """
        if self.known_session_ids != known_session_ids:
            if self.known_session_ids is not None and self.next_offset:
                self.pending_reason = "catalogue_changed"
            self.discard()
            self.known_session_ids = known_session_ids
        offset, sessions = self.next_offset, self.matched_sessions
        self.next_offset = 0
        self.matched_sessions = set()
        return offset, sessions

    def take_reason(self) -> ScheduleReason | None:
        """Return and clear the fixed reason for a reset policy decision.

        Returns
        -------
        ScheduleReason or None
            One pending reason, if a scan or catalogue change caused a reset.
        """
        reason, self.pending_reason = self.pending_reason, None
        return reason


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
