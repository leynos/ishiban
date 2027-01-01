"""Prove the pace of quiet-session reads on a virtual clock."""

import asyncio
import dataclasses as dc
import itertools
import typing as typ
from unittest import mock

import hypothesis as hyp
import pytest
from diagnostic_drain import drain
from hypothesis import strategies as st
from quiet_poll_support import VirtualTime

from ishiban import diagnostics
from ishiban.lody_source import _diagnostic
from ishiban.poll_admission import PollGate
from ishiban.quiet_polls import (
    RATE_LIMIT_PAUSE_SECONDS,
    PollPorts,
    QuietPoller,
    QuietScan,
)
from ishiban.quiet_queue import (
    BASE_WAIT_SECONDS,
    PollKind,
    PollOutcome,
    QuietSession,
    SessionActivity,
)
from ishiban.read_pacer import READ_INTERVAL_SECONDS
from ishiban.storage.collector_boundary import StorageUnavailableError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

HORIZON_SECONDS = 4000.0


class _DisconnectedError(Exception):
    """Stand in for the end of one observer generation."""


class _FinishedError(Exception):
    """End a run at the virtual horizon."""


@dc.dataclass(frozen=True, slots=True)
class _Read:
    """How one scripted read behaves."""

    permit_delay: int
    duration: int
    has_second_process: bool
    ending: str


READS = st.builds(
    _Read,
    permit_delay=st.integers(0, 40),
    duration=st.integers(0, 45),
    has_second_process=st.booleans(),
    ending=st.sampled_from(["done", "done", "disconnect", "rate_limit"]),
)


@dc.dataclass(slots=True)
class _Lody:
    """Record every process start of a scripted upstream."""

    time: VirtualTime
    poller: QuietPoller
    script: list[_Read]
    sessions: int
    starts: list[float] = dc.field(default_factory=list)
    polled: list[str] = dc.field(default_factory=list)
    pauses: list[float] = dc.field(default_factory=list)
    shared: asyncio.Semaphore = dc.field(default_factory=lambda: asyncio.Semaphore(1))
    archived: set[str] = dc.field(default_factory=set)
    updated: set[str] = dc.field(default_factory=set)
    has_polled: asyncio.Event = dc.field(default_factory=asyncio.Event)

    async def scan(self) -> QuietScan:
        """List sessions that have all been quiet for a day.

        Returns
        -------
        QuietScan
            The same unchanged sessions each time.

        Raises
        ------
        _FinishedError
            Past the virtual horizon.
        """
        if self.time.now > HORIZON_SECONDS:
            raise _FinishedError
        return QuietScan(
            [
                QuietSession(
                    session_id=key,
                    activity=self._activity(key),
                    kind=PollKind.BACKGROUND,
                )
                for key in (f"s{index:02d}" for index in range(self.sessions))
                if key not in self.archived
            ],
            now_ms=86_400_000,
        )

    async def read(self, session: QuietSession) -> PollOutcome:
        """Start one or two processes as the next script entry says.

        Returns
        -------
        PollOutcome
            Always unchanged.

        Raises
        ------
        _DisconnectedError
            When the script ends the generation here.
        """
        step = self.script[len(self.polled) % len(self.script)]
        self.polled.append(session.session_id)
        self.has_polled.set()
        await self._process(step)
        if step.has_second_process:
            await self.poller.pacer.follow_on()
            await self._process(step)
        if step.ending == "disconnect":
            raise _DisconnectedError
        if step.ending == "rate_limit":
            self.poller.note_rate_limit()
            self.pauses.append(self.time.now)
        return PollOutcome.UNCHANGED

    def _activity(self, session_id: str) -> SessionActivity:
        """Describe a session, with a new message once a test updates it.

        Returns
        -------
        SessionActivity
            Old idle facts unless the session was updated.
        """
        at = 86_400_000.0 if session_id in self.updated else 0.0
        return SessionActivity(state="idle", turn=None, last_message_at=at)

    async def observe(self, session_id: str) -> SessionActivity | None:
        """Answer the poller's last check of a chosen session.

        Returns
        -------
        SessionActivity or None
            None once a test archives the session.
        """
        return None if session_id in self.archived else self._activity(session_id)

    async def _process(self, step: _Read) -> None:
        """Queue for a shared permit, then hold it while the process runs."""
        await self.time.sleep(step.permit_delay)
        async with self.poller.gate.guard(self.shared):
            self.starts.append(self.time.now)
            await self.time.sleep(step.duration)

    async def run(self) -> None:
        """Reconnect after each disconnect until the horizon."""
        while True:
            try:
                await self.poller.run(
                    PollPorts(self.scan, self.read, self.observe, mock.AsyncMock())
                )
            except _DisconnectedError:
                continue
            except _FinishedError:
                return


def _lody(script: list[_Read], sessions: int) -> _Lody:
    """Bind a scripted upstream to a new collector's poller.

    Returns
    -------
    _Lody
        The upstream, before its first read.
    """
    time = VirtualTime()
    return _Lody(time, QuietPoller(time.pacer()), script, sessions)


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Read the poller's delivered log messages.

    Returns
    -------
    list[str]
        Messages in delivery order.
    """
    drain(diagnostics.get_logger("root").flush_handlers)
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == "ishiban.quiet_polls"
    ]


@hyp.settings(max_examples=60, deadline=None)
@hyp.given(script=st.lists(READS, min_size=1, max_size=12), sessions=st.integers(1, 40))
def test_reads_never_start_closer_than_the_interval(
    script: list[_Read], sessions: int
) -> None:
    """Hold the ceiling through slow reads, reconnects and permit queues."""
    lody = _lody(script, sessions)
    asyncio.run(lody.run())
    assert lody.starts, "The queue must make progress."
    assert lody.starts[0] >= READ_INTERVAL_SECONDS, "A restart starts no read at once."
    gaps = [later - earlier for earlier, later in itertools.pairwise(lody.starts)]
    assert all(gap >= READ_INTERVAL_SECONDS for gap in gaps), f"Reads bunched: {gaps}"


@hyp.settings(max_examples=40, deadline=None)
@hyp.given(script=st.lists(READS, min_size=1, max_size=12))
def test_no_read_starts_during_a_rate_limit_pause(script: list[_Read]) -> None:
    """Every reported rate limit silences the queue for the whole pause."""
    lody = _lody(script, 40)
    asyncio.run(lody.run())
    for paused_at in lody.pauses:
        during = [
            start
            for start in lody.starts
            if paused_at < start < paused_at + RATE_LIMIT_PAUSE_SECONDS
        ]
        assert not during, f"Reads started in the pause at {paused_at}: {during}"


def test_a_reconnect_continues_with_the_read_it_interrupted() -> None:
    """Keep the order when a disconnect cancels a poll."""
    disconnect = _Read(0, 5, has_second_process=False, ending="disconnect")
    done = dc.replace(disconnect, ending="done")
    lody = _lody([disconnect, done, done, done], 3)
    asyncio.run(lody.run())
    assert lody.polled[:4] == ["s00", "s00", "s01", "s02"], (
        "Repeat only the interrupted read, then carry on in order."
    )


def test_repeated_rate_limits_extend_one_logged_pause(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Log the start of a pause once, without any identity."""
    time = VirtualTime()
    poller = QuietPoller(time.pacer())
    poller.note_rate_limit()
    time.now = 200.0
    poller.note_rate_limit()
    time.now = 499.0
    assert not poller.pacer.try_start(), "The second report extends the pause."
    time.now = 500.0
    assert poller.pacer.try_start(), "Resume at the same pace afterwards."
    assert _messages(caplog) == [
        "operation=quiet_poll_pause category=rate_limited pause_seconds=300"
    ], "Report one pause."


def test_a_storage_outage_keeps_the_session_due(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Retry the same session after a locked database, and log no identity."""
    lody = _lody([_Read(0, 0, has_second_process=False, ending="done")], 1)
    failures = iter([True])

    async def read(session: QuietSession) -> PollOutcome:
        """Fail the first read at the storage boundary.

        Returns
        -------
        PollOutcome
            The scripted result of every later read.

        Raises
        ------
        StorageUnavailableError
            On the first read only.
        """
        if next(failures, False):
            message = "locked"
            raise StorageUnavailableError(message)
        return await lody.read(session)

    with pytest.raises(_FinishedError):
        asyncio.run(
            lody.poller.run(PollPorts(lody.scan, read, lody.observe, mock.AsyncMock()))
        )
    messages = _messages(caplog)
    assert messages[0] == "Quiet session poll storage unavailable; retrying.", (
        "Warn before the retry."
    )
    assert messages[1].startswith(
        "operation=quiet_poll kind=background outcome=unchanged sessions=1 elapsed_ms="
    ), f"Unexpected summary: {messages[1]}"
    assert "s00" not in " ".join(messages), "Log no session identity."


@pytest.mark.parametrize(
    ("suffix", "expected"),
    [
        ("(HTTP 429)", True),
        ("(HTTP 429, rate_limited)", True),
        ("(rate_limited)", True),
        ("(HTTP 503, server_error)", False),
        ("rate_limited", False),
        ("", False),
    ],
)
def test_only_an_allowlisted_suffix_reports_a_rate_limit(
    suffix: str, *, expected: bool
) -> None:
    """Free text in Lody's headline cannot pause the queue."""
    summary = f"Lody observer error: Streams sync failed: server_error {suffix}"
    assert _diagnostic(summary).is_rate_limited is expected, f"Classify {suffix!r}"


def _change_during_the_permit_wait(
    change: cabc.Callable[[_Lody], object],
) -> _Lody:
    """Hold the only permit until the first poll queues, then change the facts.

    Returns
    -------
    _Lody
        The upstream after a whole run over two sessions.
    """
    lody = _lody([_Read(0, 0, has_second_process=False, ending="done")], 2)

    async def scenario() -> None:
        """Release the permit only after the change."""
        await lody.shared.acquire()
        running = asyncio.create_task(lody.run())
        await lody.has_polled.wait()
        change(lody)
        lody.shared.release()
        await running

    asyncio.run(scenario())
    assert lody.starts, "The queue must go on afterwards."
    return lody


def test_a_rate_limit_during_the_permit_wait_starts_no_process(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Keep the declined session due, and read it after the pause."""
    lody = _change_during_the_permit_wait(lambda lody: lody.poller.note_rate_limit())
    summaries = [text for text in _messages(caplog) if "operation=quiet_poll " in text]
    assert "outcome=declined" in summaries[0], "Record the declined poll."
    assert lody.polled[1] == "s00", "Keep the declined session due."
    assert lody.starts[0] >= RATE_LIMIT_PAUSE_SECONDS, "Start nothing in the pause."


def test_an_archive_during_the_permit_wait_starts_no_process() -> None:
    """Never read a session that was archived after it was chosen."""
    lody = _change_during_the_permit_wait(lambda lody: lody.archived.add("s00"))
    assert set(lody.polled[1:]) == {"s01"}, "The other session still gets its turn."
    assert len(lody.starts) == len(lody.polled) - 1, "The first poll started nothing."


def test_an_update_during_the_permit_wait_restarts_the_timer() -> None:
    """A new message makes the chosen session wait ten minutes again."""
    lody = _change_during_the_permit_wait(lambda lody: lody.updated.add("s00"))
    assert len(lody.starts) == len(lody.polled) - 1, "The first poll started nothing."
    assert lody.polled[1] == "s01", "Move on to the session that is still quiet."
    again = lody.starts[lody.polled.index("s00", 1) - 1]
    assert again >= BASE_WAIT_SECONDS, "Wait again after the update."


def test_a_guarded_permit_without_a_poll_is_only_a_permit() -> None:
    """Take and return the shared permit when no poll is in progress."""

    async def scenario() -> tuple[bool, bool]:
        """Hold one guarded permit and look at the shared limit.

        Returns
        -------
        tuple[bool, bool]
            Whether the shared limit was used up during and after the block.
        """
        shared = asyncio.Semaphore(1)
        async with PollGate().guard(shared):
            during = shared.locked()
        return during, shared.locked()

    assert asyncio.run(scenario()) == (True, False), "Count only in the shared limit."
