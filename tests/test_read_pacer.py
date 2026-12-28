"""Verify the promised timings, and what a collector restart forgets."""

import asyncio
import dataclasses as dc
import typing as typ
from unittest import mock

import pytest
from hypothesis import given
from hypothesis import strategies as st
from quiet_poll_support import VirtualTime
from storage_support import opened_store
from test_quiet_poll_units import _session
from test_source_read_admission import _source

from ishiban import background_policy, quiet_polls, quiet_queue, read_pacer
from ishiban.collector import Collector, CollectorOptions
from ishiban.quiet_polls import (
    RATE_LIMIT_PAUSE_SECONDS,
    PollPorts,
    QuietPoller,
    QuietScan,
)
from ishiban.quiet_queue import PollKind, PollOutcome, QuietSession
from ishiban.read_pacer import READ_INTERVAL_SECONDS
from ishiban.source_supervision import SourceSupervision
from ishiban.source_workers import build_worker

if typ.TYPE_CHECKING:
    from pathlib import Path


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


@given(durations=st.lists(st.integers(0, 60), min_size=1, max_size=30))
def test_a_burst_waits_a_full_interval_after_each_read(durations: list[int]) -> None:
    """A read delayed on a permit must not let the next process start early."""
    time = VirtualTime()
    pacer = time.pacer()
    for duration in durations:
        time.now += READ_INTERVAL_SECONDS - 1
        assert not pacer.try_start(), "The interval starts when the last read ends."
        time.now += 1
        assert pacer.try_start(), "The first waiting reader can claim this slot."
        assert not pacer.try_start(), "A second reader cannot share the slot."
        time.now += duration
        pacer.finish()


@pytest.mark.asyncio
async def test_primary_and_peer_share_one_pace_and_pause(tmp_path: Path) -> None:
    """One provider's slow read and rate limit must hold back the other."""
    time = VirtualTime()
    source = _source("peer")
    options = CollectorOptions(
        poll_pacer=time.pacer(),
        supervision=SourceSupervision(additional_sources=(source,)),
    )
    async with opened_store(tmp_path) as store:
        primary = Collector.primary(store, "selector", options=options)
        peer = build_worker(primary, source)
        first, second = primary.polls.poller, peer.polls.poller
        starts: list[float] = []

        async def read(_session: QuietSession) -> PollOutcome:
            """Delay the first read for longer than a normal interval.

            Returns
            -------
            PollOutcome
                A settled answer.
            """
            starts.append(time.now)
            await time.sleep(15)
            return PollOutcome.SETTLED

        session = dc.replace(_session(PollKind.ACTIVITY), changed_at=0)
        ports = PollPorts(
            mock.AsyncMock(return_value=QuietScan([session], 86_400_000)),
            read,
            mock.AsyncMock(),
            mock.AsyncMock(),
        )
        await first.pacer.wait_ready()
        await asyncio.gather(first._poll_next(ports), second._poll_next(ports))
        await second.pacer.wait_ready()
        await second._poll_next(ports)
        assert starts == [10.0, 35.0], "Count from the previous read's completion."
        second.note_rate_limit()
        assert first.pacer.is_paused, "Pause the whole collector."
