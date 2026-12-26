"""Verify the promised timings, and what a collector restart forgets."""

import asyncio

import pytest
from quiet_poll_support import VirtualTime

from ishiban import background_policy, quiet_polls, quiet_queue, read_pacer
from ishiban.quiet_polls import RATE_LIMIT_PAUSE_SECONDS, QuietPoller
from ishiban.read_pacer import READ_INTERVAL_SECONDS


@pytest.mark.parametrize(
    ("actual", "promised"),
    [
        pytest.param(read_pacer.READ_INTERVAL_SECONDS, 10, id="read-interval"),
        pytest.param(quiet_queue.BASE_WAIT_SECONDS, 600, id="first-wait"),
        pytest.param(quiet_queue.MAX_WAIT_SECONDS, 3_600, id="longest-wait"),
        pytest.param(quiet_queue.PROMPT_WAIT_SECONDS, 60, id="finished-turn"),
        pytest.param(quiet_polls.RATE_LIMIT_PAUSE_SECONDS, 300, id="rate-limit"),
        pytest.param(
            background_policy.LIVE_STATUS_RECENCY_WINDOW_MS,
            86_400_000,
            id="idle-session",
        ),
    ],
)
def test_the_timings_match_the_users_guide(actual: float, promised: int) -> None:
    """Other tests use the names, so they would accept a faster pace."""
    assert actual == promised, "Lower request rates are part of the contract."


def test_a_restart_during_a_pause_allows_one_read_before_the_next_pause() -> None:
    """The pause is not stored, so only the interval holds back a new process."""
    time = VirtualTime()
    QuietPoller(time.pacer()).note_rate_limit()

    restarted = QuietPoller(time.pacer())
    assert not restarted.pacer.try_start(), "A restart starts no read at once."
    asyncio.run(restarted.pacer.wait_ready())
    assert time.now == READ_INTERVAL_SECONDS, "Wait one interval after a restart."
    assert restarted.pacer.try_start(), "The new process does not know the pause."

    restarted.note_rate_limit()
    asyncio.run(restarted.pacer.wait_ready())
    assert time.now == READ_INTERVAL_SECONDS + RATE_LIMIT_PAUSE_SECONDS, (
        "Pause again when Lody repeats the report."
    )
