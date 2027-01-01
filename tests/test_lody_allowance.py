"""Hold optional Lody reading to one rolling hourly allowance (#214)."""

import typing as typ
from unittest import mock

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ishiban import cli
from ishiban.lody_admission import ACTIVE, ON_SPENT, Admission, DeferredError
from ishiban.lody_allowance import (
    COSTS,
    DEFAULT_COST,
    DEFAULT_LIMIT,
    TURN_SECONDS,
    WINDOW_SECONDS,
    Allowance,
)
from ishiban.lody_budget import Budget, Lane
from ishiban.lody_feedback import Feedback
from ishiban.quiet_polls import PollPorts, QuietPoller, QuietScan
from ishiban.quiet_queue import PollKind, PollOutcome, QuietSession, SessionActivity
from tests.quiet_poll_support import HorizonError, VirtualTime

if typ.TYPE_CHECKING:
    import pathlib

_STATUS = COSTS["session.status"]
_SUCCESS = Feedback("success")


def _start(state: Budget, name: str, now: float, *, interactive: bool = False) -> bool:
    """Try one command and, if admitted, finish it at once.

    Returns
    -------
    bool
        Whether the command could start.
    """
    lane = Lane(name)
    token = state.reserve(lane, now, interactive=interactive)
    if token:
        state.finish(lane, token, _SUCCESS, (now, 0))
    return bool(token)


def _spent_budget(limit: int = _STATUS) -> Budget:
    """Spend a small allowance with one status read at zero seconds.

    Returns
    -------
    Budget
        A budget whose next optional start needs a charge to expire.
    """
    state = Budget(allowance=Allowance(limit=limit))
    assert _start(state, "session.status", 0), "The first read fits."
    return state


def _simulate(limit: int, sessions: int, hours: int) -> tuple[list[float], int]:
    """Offer the longest-waiting quiet session every ten seconds.

    Returns
    -------
    tuple
        Start times, and how many different sessions were read.
    """
    state = Budget(allowance=Allowance(limit=limit))
    waiting, read, starts = list(range(sessions)), set[int](), list[float]()
    for now in range(0, hours * 3600, 10):
        if _start(state, "session.status", now):
            starts.append(now)
            session = waiting.pop(0)
            read.add(session)
            waiting.append(session)
    return starts, len(read)


def test_a_large_quiet_population_stays_within_the_limit() -> None:
    """The default allows about a third of the checks that spacing allows."""
    unlimited, _ = _simulate(10**9, sessions=400, hours=8)
    limited, reached = _simulate(DEFAULT_LIMIT, sessions=400, hours=8)
    assert len(unlimited) == 8 * 360, "Ten-second spacing alone allows 360 an hour."
    assert len(limited) == 8 * 118, "Typical checks allow 118 an hour."
    assert reached == 400, "Every session still gets its turn within the day."


def test_essential_and_explicit_reads_are_never_charged() -> None:
    """Observation and operator demand pass a spent allowance."""
    state = _spent_budget()
    before = state.allowance.spent
    assert not _start(state, "session.show", 20), "Optional work waits."
    assert _start(state, "session.follow", 20), "Observation is essential."
    assert _start(state, "session.list", 30), "So is the catalogue behind it."
    assert _start(state, "session.show", 40, interactive=True), "A person asked."
    assert state.allowance.spent == before, "None of them spends the allowance."


@pytest.mark.parametrize("name", ["automation.list", "schedule.list"])
def test_small_lists_start_when_the_allowance_is_spent(name: str) -> None:
    """They are charged, but only a zero limit refuses them."""
    state = _spent_budget()
    assert not _start(state, "session.show", 20), "The hour is spent."
    lane = Lane(name)
    ready = state.ready_at(lane, interactive=False)
    assert ready is not None, "No operator is needed."
    assert ready <= 20, "Report that nothing holds it."
    assert _start(state, name, 20), "A small list does not wait."
    assert state.allowance.spent == _STATUS + COSTS[name], "Charge it."
    off = Budget(allowance=Allowance(limit=0))
    assert not _start(off, name, 20), "Zero stops the lists too."


def test_provider_floors_still_hold_explicit_reads() -> None:
    """Foreground protection does not bypass a cooldown."""
    state = _spent_budget()
    state.refusal(20, 0, 0)
    assert not _start(state, "session.show", 40, interactive=True), "Keep cooling."


def test_only_admitted_work_is_charged() -> None:
    """A read that spacing or a failure holds back costs nothing."""
    state = _spent_budget(limit=10_000)
    assert not _start(state, "session.status", 5), "The spacing still applies."
    state.defer("session.history", 5, 600, 0)
    assert not _start(state, "session.history", 30), "So does the failure."
    assert state.allowance.spent == _STATUS, "Neither attempt was charged."
    assert not state.allowance.waiting, "Neither attempt takes a turn."


def test_the_longest_waiting_operation_goes_first() -> None:
    """A frequent caller cannot keep a rare one out."""
    state = _spent_budget()
    assert not _start(state, "session.show", 100), "It begins to wait."
    for now in range(110, WINDOW_SECONDS, 10):
        assert not _start(state, "session.status", now), "The hour is spent."
        if now % 250 == 0:
            assert not _start(state, "session.show", now), "It still waits."
    assert not _start(state, "session.status", WINDOW_SECONDS), "Its turn is later."
    assert _start(state, "session.show", WINDOW_SECONDS), "First come, first read."


def test_a_newcomer_learns_when_an_earlier_turn_lapses() -> None:
    """A caller that sleeps for the reported time does not spin."""
    state = _spent_budget()
    late = WINDOW_SECONDS - 100
    assert not _start(state, "session.show", late), "It begins to wait."
    assert not _start(state, "session.status", WINDOW_SECONDS), "Another is first."
    ready = state.ready_at(Lane("session.status"), interactive=False)
    assert ready == late + TURN_SECONDS, "Wait for the turn, not for zero seconds."
    assert _start(state, "session.status", ready), "The abandoned turn has lapsed."


def test_an_abandoned_turn_does_not_block_others() -> None:
    """Work that stops asking gives up its place."""
    state = _spent_budget()
    assert not _start(state, "session.show", 100), "It begins to wait."
    assert _start(state, "session.status", WINDOW_SECONDS), "Nobody else asks now."


@pytest.mark.parametrize(
    ("jump", "wait"), [(-50_000, WINDOW_SECONDS), (WINDOW_SECONDS, 0)]
)
def test_a_changed_clock_holds_work_for_one_window_at_most(
    jump: int, wait: int
) -> None:
    """A clock that moves back cannot strand charges in the future."""
    state = Budget(allowance=Allowance(limit=_STATUS))
    state.allowance.admits("session.status", 100_000)
    now = 100_000 + jump
    state.allowance.settle(now)
    opens = state.allowance.opens_at()
    assert opens is not None, "A positive limit always recovers."
    assert max(0, opens - now) == wait, "Recover within one window."


def test_a_zero_limit_stops_optional_work_only() -> None:
    """No wait helps, so no recovery time is promised."""
    state = Budget(allowance=Allowance(limit=0))
    assert not _start(state, "session.status", 100), "Optional checks are off."
    assert state.ready_at(Lane("session.status"), interactive=False) is None, (
        "Report that only the operator can resume them."
    )
    assert _start(state, "session.show", 100, interactive=True), "Requests continue."


@given(
    steps=st.lists(
        st.tuples(
            st.integers(min_value=0, max_value=900),
            st.sampled_from(["session.status", "session.show", "session.observe"]),
        ),
        max_size=120,
    ),
    limit=st.integers(min_value=1, max_value=3000),
)
def test_no_hour_exceeds_the_limit_by_more_than_one_start(
    steps: list[tuple[int, str]], limit: int
) -> None:
    """No choice of window start finds a burst at a boundary."""
    allowance, now, admitted = Allowance(limit=limit), 0, list[tuple[int, int]]()
    for gap, name in steps:
        now += gap
        allowance.settle(now)
        if allowance.admits(name, now):
            admitted.append((now, COSTS.get(name, DEFAULT_COST)))
    for index, (began, _) in enumerate(admitted):
        inside = [cost for at, cost in admitted[index:] if at < began + WINDOW_SECONDS]
        assert sum(inside[:-1]) < limit, "Only the last start may pass the limit."


@pytest.mark.asyncio
async def test_workers_and_restarts_share_one_allowance(tmp_path: pathlib.Path) -> None:
    """A second worker sees the charge, and learns when to return."""
    now, spent = [1000.0], list[str]()
    first, second = (
        Admission(tmp_path, clock=lambda: now[0], optional_limit=_STATUS)
        for _ in range(2)
    )
    await first.start(Lane("session.status"))
    # The first worker ends without a result. Its lease lasts 90 seconds.
    now[0] += 100
    with (
        ON_SPENT.set(lambda: spent.append("declined")),
        pytest.raises(DeferredError) as deferred,
    ):
        await second.start(Lane("session.status"))
    assert deferred.value.retry_after == WINDOW_SECONDS - 100, "Name the recovery."
    assert spent == ["declined"], "Tell the poll that only the allowance refused it."
    now[0] += WINDOW_SECONDS - 100
    assert await second.start(Lane("session.status")), "The charge has expired."


@pytest.mark.asyncio
async def test_a_spent_allowance_keeps_every_session_in_its_place(
    tmp_path: pathlib.Path,
) -> None:
    """The refused session is read first once the allowance recovers."""
    time, activity = (
        VirtualTime(),
        SessionActivity(state="idle", turn=None, last_message_at=0.0),
    )
    poller = QuietPoller(time.pacer_until(2 * WINDOW_SECONDS))
    asked, read = list[str](), list[str]()
    gate = Admission(tmp_path, clock=lambda: time.now, optional_limit=_STATUS)

    online = mock.AsyncMock(return_value=b'{"ok":true}')

    async def poll(session: QuietSession) -> PollOutcome:
        """Report a deferral as the real services do, without its reason.

        Returns
        -------
        PollOutcome
            Failure for any read that did not start.
        """
        asked.append(session.session_id)
        try:
            await gate.read(Lane("session.status"), online)
        except DeferredError:
            return PollOutcome.FAILED
        read.append(session.session_id)
        return PollOutcome.UNCHANGED

    sessions = [
        QuietSession(session_id=key, activity=activity, kind=PollKind.BACKGROUND)
        for key in ("s0", "s1", "s2")
    ]
    ports = PollPorts(
        scan=mock.AsyncMock(return_value=QuietScan(sessions, 86_400_000)),
        read=poll,
        observe=mock.AsyncMock(return_value=activity),
        record=mock.AsyncMock(),
    )
    with ACTIVE.set(gate), pytest.raises(HorizonError):
        await poller.run(ports)
    assert read == ["s0", "s1"], "One read fits in each hour, in order."
    assert set(asked[1 : asked.index("s2")]) == {"s1"}, "Nobody overtakes s1."


@pytest.mark.asyncio
async def test_a_clock_that_moved_back_does_not_overstate_the_wait(
    tmp_path: pathlib.Path,
) -> None:
    """Report the time at which the next start really becomes possible."""
    now = [10_000.0]
    gate = Admission(tmp_path, clock=lambda: now[0], optional_limit=_STATUS)
    await gate.read(Lane("session.status"), mock.AsyncMock(return_value=b'{"ok":true}'))
    now[0] -= 300
    with pytest.raises(DeferredError) as deferred:
        await gate.start(Lane("session.status"))
    assert deferred.value.retry_after == WINDOW_SECONDS, "Wait for one window."


@pytest.mark.parametrize(
    ("option", "expected"),
    [((), (1, DEFAULT_LIMIT)), (("0",), (0, 0)), (("1",), (1, 1))],
)
def test_the_collect_option_sets_the_limit(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    option: tuple[str, ...],
    expected: tuple[int, int],
) -> None:
    """The documented flag decides whether an optional read may start."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    starts, limits = list[bool](), list[int]()

    async def observe(*_args: object) -> None:
        """Try one optional read in place of the collector's work."""
        admission = ACTIVE.get()
        assert admission is not None, "The command binds its budget."
        try:
            await admission.start(Lane("session.status"))
            starts.append(True)
        except DeferredError:
            pass
        limits.append(await admission.apply(lambda state: state.allowance.limit))

    monkeypatch.setattr(cli, "collect_workspace", observe)
    flags = [word for value in option for word in ("--optional-lody-kilobytes", value)]
    arguments = ["collect", "--no-github", "--state-directory", str(tmp_path / "state")]
    cli.app([*arguments, *flags], result_action="return_value")
    assert (len(starts), *limits) == expected, "The option reaches the shared budget."
