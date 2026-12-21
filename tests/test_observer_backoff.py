"""Pace observer reconnects: quick after plain exits, minutes after Lody refusals."""

import logging
import typing as typ

from diagnostic_assertions import drain
from hypothesis import given
from hypothesis import strategies as st

from ishiban.observer_backoff import (
    EXIT_CAP_SECONDS,
    HEALTHY_SECONDS,
    UPSTREAM_CAP_SECONDS,
    UPSTREAM_FLOOR_SECONDS,
    ObserverBackoff,
)
from ishiban.observer_diagnostics import ObserverKind

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    import pytest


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
        backoff.stop()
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


def _intentional_refusal(backoff: ObserverBackoff) -> None:
    """Run one short generation that ends in an upstream refusal."""
    backoff.start()
    backoff.stop()
    backoff.after_exit(is_upstream_failure=True)


def _escalated_backoff(clock: _Clock) -> ObserverBackoff:
    """Return a backoff already escalated to a two-minute refusal delay.

    Returns
    -------
    ObserverBackoff
        A policy whose refusals have escalated from 60 s to 120 s.
    """
    backoff = clock.backoff(lambda _limit: 0)
    assert _waits(backoff, [True, True]) == [60, 120], "Refusals escalate first."
    return backoff


def test_a_healthy_generation_resets_the_delay() -> None:
    """Five minutes of following proves recovery, so the next exit is quick."""
    clock = _Clock()
    backoff = _escalated_backoff(clock)
    backoff.start()
    clock.now += HEALTHY_SECONDS
    backoff.stop()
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
    backoff.stop()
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
        backoff.stop()
        wait = backoff.after_exit(is_upstream_failure=is_upstream_failure)
        cap = UPSTREAM_CAP_SECONDS if is_upstream_failure else EXIT_CAP_SECONDS
        assert wait < cap * 1.1 + 1, "Jitter adds at most a tenth or one second."
        if is_upstream_failure:
            assert wait >= UPSTREAM_FLOOR_SECONDS, "A refusal waits a minute."
        else:
            assert wait >= 1, "A plain exit still waits before reconnecting."


def test_storage_retries_after_exit_do_not_count_as_healthy_time() -> None:
    """A storage retry during source-loss persistence cannot reset the delay."""
    clock = _Clock()
    backoff = _escalated_backoff(clock)
    backoff.start()
    clock.now += 1  # The observer ran for only a second before it exited.
    backoff.stop()  # The healthy window freezes at the exit.
    clock.now += HEALTHY_SECONDS * 2  # Persisting source loss waits for storage.
    assert backoff.after_exit(is_upstream_failure=True) == 240, (
        "A storage wait after exit must not count toward the healthy window."
    )


def test_reconnect_outcomes_are_counted_within_fixed_labels() -> None:
    """The reconnect path exposes bounded, identity-free outcome counts.

    ADR 0011 forbids a metrics backend, so the counts are process-local,
    saturating and fixed-label, matching ``DefaultBranchCache.outcome_counts``.
    """
    clock = _Clock()
    backoff = clock.backoff(lambda _limit: 0)
    _intentional_refusal(backoff)
    _intentional_refusal(backoff)
    backoff.start()
    clock.now += HEALTHY_SECONDS
    backoff.stop()
    backoff.after_exit(is_upstream_failure=False)
    assert backoff.outcome_counts() == {
        "observer_backoff.refusal": 2,
        "observer_backoff.plain_exit": 1,
        "observer_backoff.healthy_reset": 1,
    }, "Each exit records exactly one fixed-label outcome."


def test_peer_refusal_uses_a_neutral_label(caplog: pytest.LogCaptureFixture) -> None:
    """A configured peer need not be Lody."""
    backoff = ObserverBackoff(kind=ObserverKind.INJECTED, randbelow=lambda _limit: 0)
    _intentional_refusal(backoff)
    drain()
    assert caplog.messages[0].startswith("Source refused the observer"), (
        "The default Lody label must not leak into peer diagnostics."
    )


def test_peer_refusal_preserves_provider_tag(caplog: pytest.LogCaptureFixture) -> None:
    """Keep the exact peer suffix after the jittered delay."""
    suffix = " provider_tag=0123456789abcdef"
    backoff = ObserverBackoff(
        kind=ObserverKind.INJECTED, log_suffix=suffix, randbelow=lambda _: 0
    )
    _intentional_refusal(backoff)
    drain()
    assert caplog.messages == [
        f"Source refused the observer; reconnecting in 60 s.{suffix}"
    ], "Retain the provider tag on the reconnect warning."
