"""Verify the promised timings, and what a collector restart forgets."""

import asyncio
import contextlib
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
from ishiban.domain import StorageUnavailableError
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


@pytest.mark.asyncio
@pytest.mark.parametrize("finished", [True, False], ids=["turn", "oldest"])
async def test_selection_compares_providers_at_the_slot(*, finished: bool) -> None:
    """A peer can outrank the first waiter, even with the same session ID."""
    time = VirtualTime()
    pacer = time.pacer()
    first, peer = QuietPoller(pacer), QuietPoller(pacer)
    ordinary = dc.replace(_session(PollKind.ACTIVITY), changed_at=100_000)
    candidate = dc.replace(ordinary, changed_at=0)
    if finished:
        candidate = dc.replace(
            ordinary,
            kind=PollKind.BACKGROUND,
            activity=dc.replace(ordinary.activity, turn="done"),
            has_finished_turn=True,
            changed_at=980_000,
        )
    peer.queue.replace(
        [candidate], now=0, quiet_for=lambda _: 1000 if not finished else 0
    )
    winner: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    def ports(session: QuietSession, name: str) -> PollPorts:
        """Build a provider that stops at its first read.

        Returns
        -------
        PollPorts
            A scan and a read owned by this provider.
        """

        async def read(_selected: QuietSession) -> PollOutcome:
            """Record the winner and hold its permit until cancellation.

            Returns
            -------
            PollOutcome
                A settled answer if released.
            """
            winner.set_result(name)
            await asyncio.Event().wait()
            return PollOutcome.SETTLED

        return PollPorts(
            mock.AsyncMock(return_value=QuietScan([session], 1_000_000)),
            read,
            mock.AsyncMock(),
            mock.AsyncMock(),
        )

    time.now = 55
    async with asyncio.TaskGroup() as group:
        async with pacer.poll_lock:
            tasks = [
                group.create_task(first.run(ports(ordinary, "primary"))),
                group.create_task(peer.run(ports(candidate, "peer"))),
            ]
            await time.sleep(0)
            time.now = 61
        async with asyncio.timeout(3):
            selected = await winner
        for task in tasks:
            task.cancel()
    assert selected == "peer", "Compare every provider when the slot opens."


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [asyncio.CancelledError, StorageUnavailableError])
async def test_withdrawal_releases_waiting_provider(
    failure: type[BaseException],
) -> None:
    """A missing scan cannot block a live peer after its provider leaves."""
    time = VirtualTime()
    selection = time.pacer().selection
    active, leaving = quiet_queue.QuietQueue(), quiet_queue.QuietQueue()
    session = _session(PollKind.ACTIVITY)
    active.replace([session], now=0, quiet_for=lambda _: 900)
    with selection.participating(active, lambda: time.now):
        with (
            contextlib.suppress(failure),
            selection.participating(leaving, lambda: time.now),
        ):
            pending = selection.submit(active, time.now)
            assert not pending.done(), "The peer has not submitted a scan."
            raise failure
        assert pending.done(), "The missing provider no longer holds the slot."
        assert await pending == session, "Withdrawal completes the comparison."


@pytest.mark.asyncio
@given(
    ages=st.lists(st.integers(900, 90_000), min_size=4, max_size=4, unique=True),
    ends=st.lists(st.integers(0, 90), min_size=4, max_size=4, unique=True),
    providers=st.permutations([0, 1, 2, 3]),
)
async def test_each_provider_gets_its_own_polls_in_global_order(
    ages: list[int], ends: list[int], providers: list[int]
) -> None:
    """Vary submission order independently of quiet ages and turn deadlines."""
    time = VirtualTime(now=150)
    selection = time.pacer().selection
    queues = [quiet_queue.QuietQueue() for _ in providers]
    ordinary = _session(PollKind.ACTIVITY)
    prompt = dc.replace(
        _session(PollKind.BACKGROUND),
        session_id="finished",
        activity=dc.replace(ordinary.activity, turn="done"),
        has_finished_turn=True,
    )
    expected = [(index, prompt) for index in sorted(providers, key=ends.__getitem__)]
    expected.extend(
        (index, ordinary)
        for index in sorted(providers, key=ages.__getitem__, reverse=True)
    )
    with contextlib.ExitStack() as stack:
        for index in providers:
            queue = queues[index]
            stack.enter_context(selection.participating(queue, lambda: time.now))
            # Ages describe the first shared slot. Seed each queue earlier,
            # when its finished turn was first seen.
            age_at_scan = ages[index] - (time.now - ends[index])
            queue.replace(
                [ordinary, prompt],
                now=ends[index],
                quiet_for=lambda session, age=age_at_scan: (
                    age if session == ordinary else 0
                ),
            )
        for owner, session in expected:
            choices = {
                index: selection.submit(queues[index], time.now) for index in providers
            }
            winners = {
                index: selected
                for index, choice in choices.items()
                if (selected := await choice) is not None
            }
            assert winners == {owner: session}, "Only the owning reader may poll."
            queues[owner].finish(session.session_id, PollOutcome.SETTLED, now=time.now)
            await time.sleep(READ_INTERVAL_SECONDS)
