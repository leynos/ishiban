"""Pace observer reconnects: quick after plain exits, minutes after Lody refusals."""

import logging
import typing as typ

from hypothesis import given
from hypothesis import strategies as st

from ishiban.observer_backoff import (
    EXIT_CAP_SECONDS,
    HEALTHY_SECONDS,
    UPSTREAM_CAP_SECONDS,
    UPSTREAM_FLOOR_SECONDS,
    ObserverBackoff,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    import pytest
from diagnostic_assertions import drain


class _Clock:
    """A settable monotonic clock."""

    def __init__(self) -> None:
        """Start at zero."""
        self.now = 0.0

    def backoff(self, randbelow: cabc.Callable[[int], int]) -> ObserverBackoff:
        """Build a backoff that reads this clock.

        Returns
        -------
        ObserverBackoff
            A policy whose generation lifetimes follow ``now``.
        """
        return ObserverBackoff(clock=lambda: self.now, randbelow=randbelow)


def _waits(backoff: ObserverBackoff, outcomes: list[bool]) -> list[float]:
    """Run one short generation per outcome and collect each wait.

    Returns
    -------
    list[float]
        The waits in order.
    """
    waits = []
    for is_upstream_failure in outcomes:
        backoff.start()
        waits.append(backoff.after_exit(is_upstream_failure=is_upstream_failure))
    return waits


def test_plain_exits_keep_the_existing_thirty_second_cap() -> None:
    """A plain exit doubles from one second and never waits beyond 30 s."""
    backoff = ObserverBackoff(randbelow=lambda _limit: 0)
    assert _waits(backoff, [False] * 7) == [1, 2, 4, 8, 16, 30, 30], (
        "Plain exits keep the existing doubling and 30-second cap."
    )


def test_lody_refusals_wait_minutes_and_warn(caplog: pytest.LogCaptureFixture) -> None:
    """A refusal starts at a minute and doubles to fifteen."""
    backoff = ObserverBackoff(randbelow=lambda _limit: 0)
    with caplog.at_level(logging.WARNING, logger="ishiban.observer_backoff"):
        waits = _waits(backoff, [True] * 6)
    assert waits == [60, 120, 240, 480, 900, 900], (
        "Refusals start at a minute and stop doubling at fifteen."
    )
    drain()
    assert caplog.messages[0] == "Lody refused the observer; reconnecting in 60 s.", (
        "The operator must see when the collector will try again."
    )


def test_a_healthy_generation_resets_the_delay() -> None:
    """Five minutes of following proves recovery, so the next exit is quick."""
    clock = _Clock()
    backoff = clock.backoff(lambda _limit: 0)
    assert _waits(backoff, [True, True]) == [60, 120], "Refusals escalate first."
    backoff.start()
    clock.now += HEALTHY_SECONDS
    assert backoff.after_exit(is_upstream_failure=False) == 1, (
        "A healthy generation must reset the escalated delay."
    )


def test_a_short_generation_keeps_escalating() -> None:
    """A generation that fails within five minutes is not evidence of recovery."""
    clock = _Clock()
    backoff = clock.backoff(lambda _limit: 0)
    _waits(backoff, [True])
    backoff.start()
    clock.now += HEALTHY_SECONDS - 1
    assert backoff.after_exit(is_upstream_failure=True) == 120, (
        "A refusal inside five minutes doubles the previous wait."
    )


@given(
    outcomes=st.lists(
        st.tuples(st.booleans(), st.floats(min_value=0, max_value=2 * HEALTHY_SECONDS)),
        min_size=1,
        max_size=40,
    ),
    spread=st.integers(min_value=0, max_value=10**6),
)
def test_every_wait_stays_within_its_bounds(
    outcomes: list[tuple[bool, float]], spread: int
) -> None:
    """Refusals wait at least a minute, and nothing waits past the jittered cap."""
    clock = _Clock()
    backoff = clock.backoff(lambda limit: min(spread, limit - 1))
    for is_upstream_failure, lifetime in outcomes:
        backoff.start()
        clock.now += lifetime
        wait = backoff.after_exit(is_upstream_failure=is_upstream_failure)
        cap = UPSTREAM_CAP_SECONDS if is_upstream_failure else EXIT_CAP_SECONDS
        assert wait < cap * 1.1 + 1, "Jitter adds at most a tenth or one second."
        if is_upstream_failure:
            assert wait >= UPSTREAM_FLOOR_SECONDS, "A refusal waits a minute."
        else:
            assert wait >= 1, "A plain exit still waits before reconnecting."
