"""Decide which quiet session the collector may read next, without any I/O.

Apply these rules to each live session using an injected monotonic clock:

- A session is due after ``BASE_WAIT_SECONDS`` with no update and no poll. The
  session that has waited longest goes first. An update resets its timer.
- Unchanged answers double the wait unless native background work is visible.
- Failed reads back off separately, starting at ``RETRY_WAIT_SECONDS``.
- Prompt checks after finished turns and settled answers survive a restart.

``ishiban.quiet_selection`` builds the ``QuietSession`` values from stored rows.
``ishiban.quiet_polls`` owns the clock, the pace and the reads. Reuse this
module only for one-at-a-time polling of sessions that also report updates.
"""

import dataclasses as dc
import enum
import typing as typ

from ishiban.runtime_evidence import STALE_ACTIVE_STATES

if typ.TYPE_CHECKING:
    import collections.abc as cabc

BASE_WAIT_SECONDS = 600.0
MAX_WAIT_SECONDS = 3600.0
PROMPT_WAIT_SECONDS = 60.0
RETRY_WAIT_SECONDS = 120.0


class PollKind(enum.StrEnum):
    """Name the single read that could tell us something about a session."""

    REPAIR = "repair"
    ACTIVITY = "activity"
    BACKGROUND = "background"


class PollOutcome(enum.StrEnum):
    """Say what one poll contributed.

    ``FAILED`` means that a read started and gave no usable answer, for example
    after a time limit. ``SKIPPED`` means that no read started.
    """

    CHANGED = "changed"
    UNCHANGED = "unchanged"
    SETTLED = "settled"
    FAILED = "failed"
    SKIPPED = "skipped"


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class SessionActivity:
    """The facts whose change counts as an update.

    Event numbers are absent on purpose: a reconnect replays unchanged facts
    under new numbers, and a replay must not look like activity. Two private
    counters are the exceptions, because a replay does not move them. ``fence``
    moves when evidence is cut off from what came before, for example when a
    removed session is found again. ``message_revision`` moves whenever the
    message time changes, even if it later returns to an earlier value.
    """

    state: str | None
    turn: str | None
    last_message_at: float | None
    fence: int = 0
    message_revision: int = 0
    turn_state: str | None = None
    active_turns_revision: str | None = None

    @property
    def has_terminal_turn(self) -> bool:
        """Whether the latest turn explicitly ended, for example by failing."""
        return self.turn_state in {"completed", "failed", "canceled"}

    @property
    def is_active(self) -> bool:
        """Whether a turn is still in progress.

        Returns
        -------
        bool
            True for running, pending and waiting sessions.
        """
        return self.state in STALE_ACTIVE_STATES


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class QuietSession:
    """One live session with the read that applies to it now, if any.

    An older session gets only the prompt turn check, since its message time
    can lag the latest turn. ``is_settled`` marks a stored final answer.
    ``has_fresh_message`` is true unless the last message is known to be older
    than the base wait. ``has_finished_turn`` says that the observer saw the
    latest turn end, and ``is_turn_checked`` that storage already holds its
    prompt check. ``has_background_work`` covers native work, the only kind
    that a read can clear. ``changed_at`` is the receipt time, in epoch
    milliseconds, of the last journalled change.
    """

    session_id: str
    activity: SessionActivity
    kind: PollKind | None
    has_background_work: bool = False
    is_recent: bool = True
    is_settled: bool = False
    has_fresh_message: bool = False
    has_finished_turn: bool = False
    is_turn_checked: bool = False
    changed_at: float | None = None

    @property
    def cancels_prompt(self) -> bool:
        """A resumed or unresolved turn invalidates an earlier prompt check."""
        if self.activity.state == "unknown" and not self.activity.has_terminal_turn:
            return True
        return self.activity.is_active and self.kind is None

    @property
    def has_unchecked_turn(self) -> bool:
        """Whether a known turn still needs its first check."""
        return self.activity.turn is not None and not self.is_turn_checked

    def should_record_turn(self, outcome: PollOutcome) -> bool:
        """Decide whether a poll used the latest turn's background check.

        Returns
        -------
        bool
            False for a skipped read, which leaves the turn eligible.
        """
        return (
            outcome is not PollOutcome.SKIPPED
            and self.kind is PollKind.BACKGROUND
            and self.has_unchecked_turn
        )


def is_turn_end(before: SessionActivity, after: SessionActivity) -> bool:
    """Recognize a turn that finished between two observations.

    A short turn can start and finish unseen, so a new turn on a session that
    stayed idle also counts. Learning the state of an unknown session does not.

    Returns
    -------
    bool
        For example, running to idle is a turn end; unknown to idle is not.
    """
    has_ended = after.state == "idle" or after.has_terminal_turn
    if after.is_active or not has_ended:
        return False
    return before.is_active or (
        before.state == after.state == "idle" and before.turn != after.turn
    )


def observed_turn_end(
    before: SessionActivity,
    after: SessionActivity,
    earlier_generation: int | None,
    current_generation: int | None,
) -> bool:
    """Date terminal turns only within a single observer generation.

    Returns
    -------
    bool
        False across a reconnect, when the turn could be of any age.
    """
    return (
        current_generation is not None
        and earlier_generation == current_generation
        and after.has_terminal_turn
        and is_turn_end(before, after)
    )


@dc.dataclass(slots=True)
class _Entry:
    """Waiting state for one session between two scans."""

    session: QuietSession
    waiting_since: float
    wait: float = BASE_WAIT_SECONDS
    prompt_at: float | None = None
    is_settled: bool = False
    failures: int = 0

    @property
    def due_after(self) -> float:
        """How long the session must wait, given its latest failures.

        Returns
        -------
        float
            Seconds from ``waiting_since``.
        """
        if not self.failures:
            return self.wait
        # A long outage must not grow the exponent without limit.
        doublings = min(self.failures - 1, 16)
        return min(RETRY_WAIT_SECONDS * 2**doublings, MAX_WAIT_SECONDS)

    def update(self, session: QuietSession, now: float) -> None:
        """Take the newest facts, restarting the timer only for a real change."""
        previous, self.session = self.session, session
        if session.activity != previous.activity:
            self.waiting_since = now
            self.wait = BASE_WAIT_SECONDS
            self.failures = 0
            self.is_settled = False
        # A contradiction with the catalogue is a turn end that we did not see.
        is_new_repair = (
            session.kind is PollKind.REPAIR and previous.kind is not PollKind.REPAIR
        )
        is_new_end = not session.is_turn_checked and is_turn_end(
            previous.activity, session.activity
        )
        if is_new_end or is_new_repair:
            self.prompt_at = now + PROMPT_WAIT_SECONDS
        elif session.cancels_prompt:
            self.prompt_at = None

    def is_prompt_due(self, now: float) -> bool:
        """Whether a finished turn still needs its one early check.

        Returns
        -------
        bool
            False when no read applies to the session.
        """
        return (
            self.session.kind is not None
            and self.prompt_at is not None
            and self.prompt_at <= now
        )

    def is_quiet_due(self, now: float) -> bool:
        """Whether the session has been quiet for its whole wait.

        Returns
        -------
        bool
            False for a settled session, or one outside the activity window.
        """
        return (
            self.session.kind is not None
            and self.session.is_recent
            and not self.is_settled
            and self.waiting_since + self.due_after <= now
        )


class QuietQueue:
    """Order quiet sessions by waiting time and remember what each poll found.

    >>> idle = SessionActivity(state="idle", turn=None, last_message_at=None)
    >>> queue = QuietQueue()
    >>> session = QuietSession(session_id="s1", activity=idle, kind=PollKind.BACKGROUND)
    >>> queue.replace([session], now=0.0, quiet_for=lambda _: 0.0)
    >>> queue.next_due(599.0) is None
    True
    >>> queue.next_due(600.0).session_id
    's1'
    """

    def __init__(self) -> None:
        """Start with no sessions; the first scan supplies them."""
        self._entries: dict[str, _Entry] = {}
        self._has_scanned = False

    def __len__(self) -> int:
        """Return the number of live sessions held, whether or not one is due.

        Returns
        -------
        int
            The membership after the last scan.
        """
        return len(self._entries)

    def replace(
        self,
        sessions: cabc.Iterable[QuietSession],
        *,
        now: float,
        quiet_for: cabc.Callable[[QuietSession], float],
    ) -> None:
        """Adopt one complete scan, dropping every session it omits.

        ``quiet_for`` gives the seconds since a session last changed. It
        seeds only a session seen for the first time, so that a restart does
        not make an already quiet session wait again. A session that arrives
        with a freshly finished turn still earns its prompt check.
        """
        entries: dict[str, _Entry] = {}
        for session in sessions:
            entry = self._entries.get(session.session_id)
            if entry is None:
                age = max(0.0, quiet_for(session))
                entry = _Entry(session, now - age, is_settled=session.is_settled)
                if session.kind is PollKind.REPAIR or self._ended_unseen(session):
                    entry.prompt_at = now + PROMPT_WAIT_SECONDS
            else:
                entry.update(session, now)
            entries[session.session_id] = entry
        self._entries = entries
        self._has_scanned = True

    def _ended_unseen(self, session: QuietSession) -> bool:
        """Recognize a turn that finished before the session's first scan.

        Returns
        -------
        bool
            False once the turn has had its check. Also false on a restart
            when neither the observer nor a message time dates the turn,
            because it could then be of any age.
        """
        activity = session.activity
        if activity.state != "idle" or not session.has_unchecked_turn:
            return False
        is_dated = self._has_scanned or activity.last_message_at is not None
        return session.has_finished_turn or (session.has_fresh_message and is_dated)

    def next_due(self, now: float) -> QuietSession | None:
        """Choose the next session to read without removing it.

        Returns
        -------
        QuietSession or None
            The earliest finished turn, else the session that has waited
            longest, else None.
        """
        rank = self.priority(now)
        return self._entries[rank[2]].session if rank else None

    def priority(self, now: float) -> tuple[int, float, str] | None:
        """Rank a provider's best candidate against all other providers.

        Returns
        -------
        tuple or None
            Prompt checks sort before ordinary waits, then by time and ID.
        """
        prompts = (
            (0, entry.prompt_at, key)
            for key, entry in self._entries.items()
            if entry.prompt_at is not None and entry.is_prompt_due(now)
        )
        ordinary = (
            (1, entry.waiting_since, key)
            for key, entry in self._entries.items()
            if entry.is_quiet_due(now)
        )
        return min(prompts, default=None) or min(ordinary, default=None)

    def wait_seconds(self, session_id: str) -> float:
        """Report the quiet time that a session needs before its next poll.

        Returns
        -------
        float
            Zero for a session that has left the queue.
        """
        entry = self._entries.get(session_id)
        return 0.0 if entry is None else entry.due_after

    def finish(self, session_id: str, outcome: PollOutcome, *, now: float) -> None:
        """Record one poll and set the session's next wait.

        A skipped poll learned nothing, so the session returns to the base
        wait and a finished turn keeps its check. The check moves back by the
        same wait, or it would block the queue while a provider is away. A session
        that left the queue during its poll is ignored. A failed poll leaves the
        usual wait as it was, and is repeated on its own shorter one.
        """
        entry = self._entries.get(session_id)
        if entry is None:
            return
        entry.waiting_since = now
        entry.failures = entry.failures + 1 if outcome is PollOutcome.FAILED else 0
        if outcome is PollOutcome.SKIPPED:
            entry.wait = BASE_WAIT_SECONDS
            if entry.prompt_at is not None:
                entry.prompt_at = now + BASE_WAIT_SECONDS
            return
        entry.prompt_at = None
        entry.is_settled = outcome is PollOutcome.SETTLED
        if outcome is PollOutcome.FAILED:
            return
        is_flat = outcome is PollOutcome.CHANGED or entry.session.has_background_work
        entry.wait = (
            BASE_WAIT_SECONDS if is_flat else min(entry.wait * 2, MAX_WAIT_SECONDS)
        )
