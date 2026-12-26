"""Prove the pace of quiet-session reads on a virtual clock."""

import asyncio
import dataclasses as dc
import itertools

import hypothesis as hyp
import pytest
from diagnostic_drain import drain
from hypothesis import strategies as st
from quiet_poll_support import VirtualTime

from ishiban import diagnostics
from ishiban.lody_source import _diagnostic
from ishiban.poll_admission import AdmissionSemaphore
from ishiban.quiet_polls import (
    RATE_LIMIT_PAUSE_SECONDS,
    PollPorts,
    QuietPoller,
    QuietScan,
)
from ishiban.quiet_queue import PollKind, PollOutcome, QuietSession, SessionActivity
from ishiban.read_pacer import READ_INTERVAL_SECONDS
from ishiban.storage.collector_boundary import StorageUnavailableError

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
    permits: AdmissionSemaphore = dc.field(
        default_factory=lambda: AdmissionSemaphore(1)
    )
    archived: set[str] = dc.field(default_factory=set)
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
        idle = SessionActivity(state="idle", turn=None, last_message_at=0.0)
        return QuietScan(
            [
                QuietSession(
                    session_id=f"s{index:02d}", activity=idle, kind=PollKind.BACKGROUND
                )
                for index in range(self.sessions)
                if f"s{index:02d}" not in self.archived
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

    async def is_live(self, session_id: str) -> bool:
        """Answer the poller's last check of a chosen session.

        Returns
        -------
        bool
            False once a test archives the session.
        """
        return session_id not in self.archived

    async def _process(self, step: _Read) -> None:
        """Queue for a shared permit, then hold it while the process runs."""
        await self.time.sleep(step.permit_delay)
        async with self.permits:
            self.starts.append(self.time.now)
            await self.time.sleep(step.duration)

    async def run(self) -> None:
        """Reconnect after each disconnect until the horizon."""
        while True:
            try:
                await self.poller.run(PollPorts(self.scan, self.read, self.is_live))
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
        asyncio.run(lody.poller.run(PollPorts(lody.scan, read, lody.is_live)))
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


@pytest.mark.parametrize("reason", ["rate_limit", "archive"])
def test_a_poll_is_checked_again_once_it_holds_a_permit(
    reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A change during the permit wait stops the process, not the queue."""
    lody = _lody([_Read(0, 0, has_second_process=False, ending="done")], 2)

    async def scenario() -> None:
        """Hold the only permit until the first poll queues, then change facts."""
        await lody.permits.acquire()
        running = asyncio.create_task(lody.run())
        await lody.has_polled.wait()
        if reason == "archive":
            lody.archived.add("s00")
        else:
            lody.poller.note_rate_limit()
            lody.pauses.append(lody.time.now)
        lody.permits.release()
        await running

    asyncio.run(scenario())
    summaries = [text for text in _messages(caplog) if "operation=quiet_poll " in text]
    assert "outcome=declined" in summaries[0], "Record the declined poll."
    assert lody.starts, "The queue must go on afterwards."
    if reason == "archive":
        assert set(lody.polled[1:]) == {"s01"}, "Never read the archived session."
        return
    assert lody.polled[1] == "s00", "Keep the declined session due."
    assert lody.starts[0] >= lody.pauses[0] + RATE_LIMIT_PAUSE_SECONDS, (
        "Start nothing during the pause."
    )


def test_reads_outside_a_poll_need_only_a_permit() -> None:
    """Family recency shares the permits but not the queue's checks."""

    async def scenario() -> bool:
        """Acquire without any poll in progress.

        Returns
        -------
        bool
            Whether the permit was granted.
        """
        return await AdmissionSemaphore(1).acquire()

    assert asyncio.run(scenario()), "Grant the permit at once."
