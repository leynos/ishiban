"""Verify what a collector restart keeps of the pace, and what it forgets."""

import asyncio

from quiet_poll_support import VirtualTime

from ishiban.quiet_polls import RATE_LIMIT_PAUSE_SECONDS, QuietPoller
from ishiban.read_pacer import READ_INTERVAL_SECONDS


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
