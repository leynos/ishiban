"""Prove the order, waits and final answers of the quiet-session queue."""

import dataclasses as dc

import hypothesis as hyp
import pytest
from hypothesis import strategies as st

from ishiban.quiet_queue import (
    BASE_WAIT_SECONDS,
    MAX_WAIT_SECONDS,
    PROMPT_WAIT_SECONDS,
    RETRY_WAIT_SECONDS,
    PollKind,
    PollOutcome,
    QuietQueue,
    QuietSession,
    SessionActivity,
    is_turn_end,
)

IDLE = SessionActivity(state="idle", turn=None, last_message_at=1.0)
RUNNING = dc.replace(IDLE, state="running", turn="t2")


def _session(session_id: str = "s1", **changes: object) -> QuietSession:
    """Build one idle session that a background check applies to.

    Returns
    -------
    QuietSession
        The session with any named field replaced.
    """
    base = QuietSession(session_id=session_id, activity=IDLE, kind=PollKind.BACKGROUND)
    return dc.replace(base, **changes)


def _scan(queue: QuietQueue, *sessions: QuietSession, now: float) -> None:
    """Replace the queue with sessions whose last message has just arrived."""
    queue.replace(sessions, now=now, quiet_for=lambda _: 0.0)


def _wait_after(queue: QuietQueue, now: float) -> float:
    """Measure the time from ``now`` until the only session is due.

    Returns
    -------
    float
        One of the waits that the queue can choose.
    """
    waits = (600.0, 1200.0, 2400.0, 3600.0)
    return next(
        wait
        for wait in waits
        if queue.next_due(now + wait) is not None
        and queue.next_due(now + wait - 1) is None
    )


@hyp.given(st.dictionaries(st.text(min_size=1, max_size=4), st.integers(600, 90_000)))
def test_the_session_that_has_waited_longest_goes_first(ages: dict[str, int]) -> None:
    """Draining the queue visits every due session once, oldest first."""
    queue = QuietQueue()
    queue.replace(
        [_session(key) for key in ages],
        now=100_000.0,
        quiet_for=lambda session: ages[session.session_id],
    )
    order = []
    while (due := queue.next_due(100_000.0)) is not None:
        order.append(due.session_id)
        queue.finish(due.session_id, PollOutcome.UNCHANGED, now=100_000.0)
    expected = sorted(ages, key=lambda key: (-ages[key], key))
    assert order == expected, "Serve sessions first in, first out."


@hyp.given(
    quiet=st.dictionaries(st.text("ab", min_size=1), st.integers(600, 90_000)),
    turns=st.dictionaries(st.text("yz", min_size=1), st.integers(0, 900)),
)
def test_finished_turns_go_first_and_each_group_keeps_its_order(
    quiet: dict[str, int], turns: dict[str, int]
) -> None:
    """A long queue of quiet sessions must not delay a finished turn's check."""
    queue = QuietQueue()
    sessions = {key: _session(key) for key in quiet}
    running = {key: _session(key, activity=RUNNING, kind=None) for key in turns}

    def scan(now: float) -> None:
        """Show the queue every session as it now stands."""
        queue.replace(
            [*sessions.values(), *running.values()],
            now=now,
            quiet_for=lambda session: quiet.get(session.session_id, 0),
        )

    scan(0.0)
    for key in sorted(turns, key=turns.__getitem__):
        running[key] = _session(key, activity=dc.replace(RUNNING, state="idle"))
        scan(float(turns[key]))
    now = 900.0 + PROMPT_WAIT_SECONDS
    order = []
    while (due := queue.next_due(now)) is not None:
        order.append(due.session_id)
        queue.finish(due.session_id, PollOutcome.UNCHANGED, now=now)
    by_end = sorted(turns, key=lambda key: (turns[key], key))
    by_wait = sorted(quiet, key=lambda key: (-quiet[key], key))
    assert order == by_end + by_wait, (
        "Check finished turns in the order they ended, then the longest wait."
    )


@hyp.given(
    outcomes=st.lists(st.sampled_from(["changed", "unchanged"]), max_size=12),
    has_background_work=st.booleans(),
)
def test_the_wait_doubles_only_while_nothing_changes(
    outcomes: list[str], *, has_background_work: bool
) -> None:
    """Compare every wait with a direct statement of the doubling rule."""
    queue = QuietQueue()
    session = _session(has_background_work=has_background_work)
    now = 0.0
    _scan(queue, session, now=now)
    expected = BASE_WAIT_SECONDS
    for outcome in outcomes:
        now += expected
        queue.finish(session.session_id, PollOutcome(outcome), now=now)
        is_flat = has_background_work or outcome == "changed"
        expected = BASE_WAIT_SECONDS if is_flat else min(expected * 2, MAX_WAIT_SECONDS)
        assert _wait_after(queue, now) == pytest.approx(expected), (
            "Double after an empty poll, up to an hour, unless background work shows."
        )


@hyp.given(failures=st.integers(1, 9), empty=st.integers(0, 3))
def test_a_failed_read_is_retried_soon_and_then_less_often(
    failures: int, empty: int
) -> None:
    """Failures back off on their own, and an answer returns to the usual wait."""
    queue = QuietQueue()
    _scan(queue, _session(), now=0.0)
    for _ in range(empty):
        queue.finish("s1", PollOutcome.UNCHANGED, now=0.0)
    usual = queue.wait_seconds("s1")
    for count in range(failures):
        queue.finish("s1", PollOutcome.FAILED, now=0.0)
        expected = min(RETRY_WAIT_SECONDS * 2**count, MAX_WAIT_SECONDS)
        assert queue.wait_seconds("s1") == expected, "Double from two minutes."
        assert queue.next_due(expected - 1) is None, "Wait for the whole time."
        assert queue.next_due(expected) == _session(), "Then ask again."
    queue.finish("s1", PollOutcome.UNCHANGED, now=0.0)
    assert queue.wait_seconds("s1") == min(usual * 2, MAX_WAIT_SECONDS), (
        "A failure does not count as an answer that found nothing."
    )


def test_an_update_ends_the_retries() -> None:
    """A session that changes after a failure waits as any other does."""
    queue = QuietQueue()
    _scan(queue, _session(), now=0.0)
    queue.finish("s1", PollOutcome.FAILED, now=0.0)
    _scan(queue, _session(activity=dc.replace(IDLE, last_message_at=2.0)), now=60.0)
    assert queue.wait_seconds("s1") == BASE_WAIT_SECONDS, "Start the wait again."


@hyp.given(st.floats(0, 1e7, allow_nan=False))
def test_a_settled_answer_is_final_until_the_session_changes(elapsed: float) -> None:
    """No amount of time makes a settled session due again."""
    unknown = _session(
        activity=dc.replace(IDLE, state="unknown"), kind=PollKind.ACTIVITY
    )
    queue = QuietQueue()
    _scan(queue, unknown, now=0.0)
    queue.finish("s1", PollOutcome.SETTLED, now=600.0)
    later = 600.0 + elapsed
    _scan(queue, unknown, now=later)
    assert queue.next_due(later) is None, "Do not reread a settled session."

    changed = dc.replace(
        unknown, activity=dc.replace(unknown.activity, last_message_at=2.0)
    )
    _scan(queue, changed, now=later)
    assert queue.next_due(later + BASE_WAIT_SECONDS) == changed, (
        "A new message makes the question worth asking again."
    )


@hyp.given(
    updates=st.lists(st.floats(1, 599, allow_nan=False), min_size=1, max_size=20)
)
def test_an_update_restarts_the_timer(updates: list[float]) -> None:
    """A session that keeps changing is never quiet."""
    queue = QuietQueue()
    now = 0.0
    _scan(queue, _session(), now=now)
    for index, gap in enumerate(updates):
        now += gap
        assert queue.next_due(now) is None, "An active session needs no poll."
        activity = dc.replace(IDLE, last_message_at=float(index + 2))
        _scan(queue, _session(activity=activity), now=now)
    assert _wait_after(queue, now) == pytest.approx(BASE_WAIT_SECONDS), (
        "Count the wait from the last update."
    )


def test_a_finished_turn_is_checked_once_ahead_of_quiet_sessions() -> None:
    """The early check runs first and does not repeat."""
    queue = QuietQueue()
    quiet = _session("a-quiet")
    _scan(queue, quiet, _session("turn", activity=RUNNING, kind=None), now=0.0)
    finished = _session("turn", activity=dc.replace(RUNNING, state="idle"))
    _scan(queue, quiet, finished, now=1000.0)
    assert queue.next_due(1000.0) == quiet, "The turn has not settled yet."

    due_at = 1000.0 + PROMPT_WAIT_SECONDS
    assert queue.next_due(due_at) == finished, "Check a finished turn first."
    queue.finish("turn", PollOutcome.UNCHANGED, now=due_at)
    assert queue.next_due(due_at) == quiet, "Check each finished turn only once."


def test_a_skipped_poll_keeps_the_check_without_blocking_others() -> None:
    """A provider that is away costs one slot now and one after the base wait."""
    queue = QuietQueue()
    _scan(queue, _session(activity=RUNNING, kind=None), _session("other"), now=0.0)
    ended = _session(activity=dc.replace(RUNNING, state="idle"), is_recent=False)
    _scan(queue, ended, _session("other"), now=600.0)
    assert queue.next_due(660.0) == ended, "Check the finished turn first."
    queue.finish("s1", PollOutcome.SKIPPED, now=660.0)
    assert queue.next_due(660.0) == _session("other"), "Let the others go on."
    queue.finish("other", PollOutcome.UNCHANGED, now=660.0)
    assert queue.next_due(660.0 + BASE_WAIT_SECONDS) == ended, "Keep the check due."
    assert queue.wait_seconds("s1") == BASE_WAIT_SECONDS, "Do not double the wait."


def test_a_skipped_poll_returns_to_the_base_wait() -> None:
    """A long back-off must not delay the retry of a poll that read nothing."""
    queue = QuietQueue()
    _scan(queue, _session(), now=0.0)
    queue.finish("s1", PollOutcome.UNCHANGED, now=600.0)
    queue.finish("s1", PollOutcome.UNCHANGED, now=1800.0)
    assert _wait_after(queue, 1800.0) == pytest.approx(4 * BASE_WAIT_SECONDS), (
        "Start from a doubled wait."
    )
    queue.finish("s1", PollOutcome.SKIPPED, now=4200.0)
    assert _wait_after(queue, 4200.0) == pytest.approx(BASE_WAIT_SECONDS), (
        "Try again after ten minutes."
    )


def test_a_replayed_turn_does_not_earn_a_second_check() -> None:
    """A reconnect can show the same turn running and finished again."""
    queue = QuietQueue()
    _scan(queue, _session(activity=RUNNING, kind=None), now=0.0)
    ended = _session(activity=dc.replace(RUNNING, state="idle"), is_turn_checked=True)
    _scan(queue, ended, now=10.0)
    assert queue.next_due(10.0 + PROMPT_WAIT_SECONDS) is None, "It had its check."


def _pending_check(*, ended_at: float) -> QuietQueue:
    """Observe one turn ending before the next catalogue update.

    Returns
    -------
    QuietQueue
        A queue with one outstanding turn check.
    """
    queue = QuietQueue()
    _scan(queue, _session(activity=RUNNING, kind=None), now=0.0)
    _scan(queue, _session(activity=dc.replace(RUNNING, state="idle")), now=ended_at)
    return queue


def test_a_new_turn_cancels_the_check_of_the_last_one() -> None:
    """A session that is running again has no background answer to give."""
    queue = _pending_check(ended_at=10.0)
    _scan(
        queue,
        _session(activity=dc.replace(RUNNING, turn="t3"), kind=None),
        now=20.0,
    )
    _scan(
        queue,
        _session(activity=dc.replace(RUNNING, turn="t3", state="idle")),
        now=65.0,
    )
    assert queue.next_due(70.0) is None, "Do not check the turn that was replaced."
    assert queue.next_due(125.0) is not None, "Check the turn that finished last."


def test_a_catalogue_contradiction_counts_as_an_unseen_turn_end() -> None:
    """A stale active session is repaired promptly, now or after a restart."""
    stale = _session(activity=RUNNING, kind=PollKind.REPAIR)
    restarted = QuietQueue()
    _scan(restarted, stale, now=0.0)
    assert restarted.next_due(PROMPT_WAIT_SECONDS) == stale, "Repair after a restart."

    reconnected = QuietQueue()
    _scan(reconnected, dc.replace(stale, kind=None), now=0.0)
    _scan(reconnected, stale, now=500.0)
    assert reconnected.next_due(500.0 + PROMPT_WAIT_SECONDS) == stale, (
        "Repair after a reconnect."
    )


def test_a_session_outside_the_window_is_read_only_after_a_turn() -> None:
    """Old idle sessions cost nothing until somebody uses them again."""
    queue = QuietQueue()
    old = _session(is_recent=False)
    _scan(queue, old, now=0.0)
    assert queue.next_due(1e6) is None, "Leave an old idle session alone."

    _scan(queue, _session(activity=RUNNING, kind=None), now=1e6)
    resumed = _session(activity=dc.replace(RUNNING, state="idle"), is_recent=False)
    _scan(queue, resumed, now=1e6 + 10)
    assert queue.next_due(1e6 + 70) == resumed, "Check the turn that just finished."


def test_a_session_that_leaves_the_scan_leaves_the_queue() -> None:
    """Archiving a session removes it, even while its poll is running."""
    queue = QuietQueue()
    _scan(queue, _session(), now=0.0)
    _scan(queue, now=600.0)
    queue.finish("s1", PollOutcome.CHANGED, now=601.0)
    assert len(queue) == 0, "Hold only sessions from the latest scan."
    assert queue.next_due(1e6) is None, "Never poll an archived session."


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        (RUNNING, dc.replace(RUNNING, state="idle"), True),
        (dc.replace(IDLE, state="waiting"), IDLE, True),
        (IDLE, dc.replace(IDLE, turn="t2"), True),
        (IDLE, RUNNING, False),
        (RUNNING, dc.replace(RUNNING, state="unknown", turn_state="running"), False),
        (RUNNING, dc.replace(RUNNING, state="unknown", turn_state="unknown"), False),
        (RUNNING, dc.replace(RUNNING, state="unknown", turn_state="failed"), True),
        (dc.replace(IDLE, state="unknown", turn=None), IDLE, False),
        (IDLE, dc.replace(IDLE, last_message_at=9.0), False),
    ],
)
def test_turn_ends_are_recognized(
    before: SessionActivity, after: SessionActivity, *, expected: bool
) -> None:
    """Only a turn that stopped counts, including one too short to be seen."""
    assert is_turn_end(before, after) is expected, f"{before} then {after}"


@pytest.mark.parametrize(
    ("scans_before", "last_message_at", "is_fresh", "is_due"),
    [
        (1, 1.0, True, True),
        (1, None, True, True),
        (0, 1.0, True, True),
        (0, None, True, False),
        (1, 1.0, False, False),
    ],
    ids=["new", "new-undated", "restart-recent", "restart-undated", "long-quiet"],
)
def test_a_session_first_seen_after_its_turn_is_still_checked(
    scans_before: int,
    last_message_at: float | None,
    *,
    is_fresh: bool,
    is_due: bool,
) -> None:
    """A short turn can finish before the first scan that sees its session."""
    queue = QuietQueue()
    for _ in range(scans_before):
        _scan(queue, now=0.0)
    activity = dc.replace(IDLE, turn="t1", last_message_at=last_message_at)
    _scan(queue, _session(activity=activity, has_fresh_message=is_fresh), now=10.0)
    assert queue.next_due(69.0) is None, "Give the turn a minute to settle."
    assert (queue.next_due(70.0) is not None) is is_due, "Check only a fresh turn end."


def test_a_stored_final_answer_survives_a_restart() -> None:
    """A new queue does not ask again until the session changes."""
    unknown = dc.replace(IDLE, state="unknown")
    settled = _session(activity=unknown, kind=PollKind.ACTIVITY, is_settled=True)
    queue = QuietQueue()
    _scan(queue, settled, now=0.0)
    assert queue.next_due(1e7) is None, "Keep the stored answer."
    changed = dc.replace(unknown, last_message_at=2.0)
    _scan(queue, dc.replace(settled, activity=changed, is_settled=False), now=100.0)
    assert queue.next_due(700.0) is not None, "A change makes it due again."


def test_inconclusive_update_cancels_an_earlier_prompt() -> None:
    """A still-running turn cannot borrow an earlier turn's pending check."""
    queue = _pending_check(ended_at=1.0)
    unresolved = _session(
        kind=PollKind.ACTIVITY,
        activity=dc.replace(RUNNING, state="unknown", turn="t3", turn_state="running"),
    )
    _scan(queue, unresolved, now=2.0)
    assert queue.next_due(2.0 + BASE_WAIT_SECONDS - 1) is None, "No early check."
    assert queue.next_due(2.0 + BASE_WAIT_SECONDS) == unresolved, "Poll normally."
