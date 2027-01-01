"""Give the automation and schedule lists their turn among busy checks (#229)."""

import contextlib
import typing as typ
from unittest import mock

import pytest

from ishiban import background_tasks
from ishiban.lody_admission import ACTIVE, ON_SPENT, Admission, DeferredError
from ishiban.lody_allowance import Allowance
from ishiban.lody_budget import CLAIM_SECONDS, Budget, Lane
from ishiban.lody_turns import MAX_WAIT_SECONDS, Turns
from tests.lody_process_support import create_fake_lody

if typ.TYPE_CHECKING:
    import pathlib

_STATUS = Lane("session.status")
_LIST = Lane("automation.list")
_CHECK_SECONDS = 5
_ANSWER = """
payload = '[]' if args[0] == 'automation' else '{"schedules":[],"nextOffset":null}'
"""


class _BusyCollector:
    """Move one clock while quiet-session checks try to take every slot."""

    def __init__(self, directory: pathlib.Path) -> None:
        """Start at a fixed time with a new budget."""
        self.now = 1_800_000_000.0
        self.gate = Admission(
            directory / "budget", clock=lambda: self.now, jitter=lambda: 0.0
        )
        self.checks = 0
        self.declined = 0
        self._running: tuple[int, float] | None = None

    async def sleep(self, seconds: float) -> None:
        """Let a check try for the slot each time that the clock moves."""
        self.now += seconds
        await self.compete()

    async def compete(self) -> None:
        """Finish a check that has run long enough, or try to start one."""
        if self._running is not None:
            token, ends = self._running
            if self.now >= ends:
                self._running = None
                await self.gate.apply(
                    lambda state: state.finish(
                        _STATUS, token, mock.Mock(kind="success"), (self.now, 0.0)
                    )
                )
            return
        with contextlib.suppress(DeferredError), ON_SPENT.set(self._decline):
            self._running = (
                await self.gate.start(_STATUS),
                self.now + _CHECK_SECONDS,
            )
            self.checks += 1

    def _decline(self) -> None:
        """Count a check that gave way without losing its place."""
        self.declined += 1


@pytest.mark.asyncio
async def test_both_lists_start_while_checks_want_every_slot(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One refresh completes both lists, and the checks then go on."""
    busy = _BusyCollector(tmp_path)
    executable, calls = create_fake_lody(tmp_path / "cli", _ANSWER)
    monkeypatch.setattr(background_tasks, "Turns", lambda: Turns(sleep=busy.sleep))
    await busy.compete()
    began = busy.now
    with ACTIVE.set(busy.gate):
        lookup = await background_tasks.read_background_tasks("leynos", str(executable))
    started = calls.read_text(encoding="utf-8").splitlines()
    assert [line.split("\t")[0] for line in started] == ["automation", "schedule"], (
        "Each list gets a slot of its own."
    )
    assert lookup.automation_available, "The automation list is complete."
    assert busy.now - began <= MAX_WAIT_SECONDS, "The refresh waits only a little."
    assert busy.checks == 1, "No check overtakes a waiting list."
    assert busy.declined > 0, "A check that gives way keeps its place."
    for _ in range(12):
        await busy.sleep(1)
    assert busy.checks == 2, "Checks resume once the lists have run."


@pytest.mark.asyncio
async def test_the_wait_is_bounded(tmp_path: pathlib.Path) -> None:
    """A command that never ends cannot hold the catalogue back."""
    busy = _BusyCollector(tmp_path)
    await busy.gate.start(Lane("session.follow"))
    began, operation = busy.now, mock.AsyncMock(return_value="tried")
    turns = Turns(sleep=busy.sleep)
    with ACTIVE.set(busy.gate):
        assert await turns.read("automation.list", operation) == "tried", "Try once."
        await turns.read("schedule.list", operation)
    assert busy.now - began == MAX_WAIT_SECONDS, "Both lists share one wait."


@pytest.mark.asyncio
async def test_without_a_budget_nothing_waits() -> None:
    """Library callers have no slots to wait for."""
    sleep = mock.AsyncMock()
    operation = mock.AsyncMock(return_value="read")
    assert await Turns(sleep=sleep).read("automation.list", operation) == "read", (
        "Return the operation's result."
    )
    sleep.assert_not_awaited()


@pytest.mark.parametrize("hold", ["cooldown", "failure", "fresh", "person", "off"])
def test_a_long_hold_is_not_waited_for(hold: str) -> None:
    """Checks do not give way to a list that cannot start soon."""
    state = Budget(next_start=105)
    match hold:
        case "cooldown":
            state.refusal(100, 0, 0)
        case "failure":
            state.defer(_LIST.key, 100, 0, 0)
        case "fresh":
            state.fresh[_LIST.name] = 1000
        case "person":
            state.optional_after = 130
        case _:
            state.allowance = Allowance(limit=0)
    assert not state.claim(_LIST, 100), "Do not wait."
    assert not state.claims, "Hold nobody back."


def test_an_abandoned_claim_lapses() -> None:
    """A collector that stops while it waits does not block the others."""
    state = Budget(next_start=105)
    assert state.claim(_LIST, 104), "Only the spacing is in the way."
    assert not state.reserve(_STATUS, 106, interactive=False), "Give way."
    assert state.ready_at(_STATUS, interactive=False) == 104 + CLAIM_SECONDS, (
        "Say when the claim ends."
    )
    assert state.reserve(_STATUS, 104 + CLAIM_SECONDS, interactive=False), "Go on."


@pytest.mark.parametrize(
    ("lane", "interactive"),
    [(_STATUS, True), (Lane("session.follow"), False), (Lane("session.list"), False)],
)
def test_more_important_work_ignores_a_claim(lane: Lane, *, interactive: bool) -> None:
    """Observation, the catalogue and people do not wait for a list."""
    state = Budget(next_start=105)
    assert state.claim(_LIST, 104), "The list waits."
    assert state.reserve(lane, 106, interactive=interactive), "Start at once."


def test_a_clock_that_moved_back_strands_no_claim() -> None:
    """A claim from the future would hold the checks back for too long."""
    state = Budget(next_start=5)
    state.claims[_LIST.name] = 100_000
    assert state.reserve(_STATUS, 50, interactive=False), "Ignore that claim."
