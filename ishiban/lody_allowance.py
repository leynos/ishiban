"""Limit how much optional Lody reading one workspace does in any hour.

Lody does not report what a command transfers. Each start is therefore charged
an estimate from the measurements in ``docs/lody-egress.md``. The limit covers
only the collector's optional checks. Observation, the catalogue that supports
it and requests from the board or MCP are never charged or refused here.
"""

import typing as typ

import msgspec

WINDOW_SECONDS = 3600
DEFAULT_LIMIT = 25_000

# A waiting operation keeps its turn only while something still asks for it.
# Background checks ask with each catalogue refresh, every five minutes.
TURN_SECONDS = 900

ESSENTIAL: typ.Final = frozenset({"session.follow", "session.list"})

# Kilobytes received in the baseline, rounded up. Others use the default.
COSTS: typ.Final[dict[str, int]] = {
    "session.status": 430,
    "session.show": 115,
    "session.history": 80,
}
DEFAULT_COST = 100


class Charge(msgspec.Struct, frozen=True, array_like=True):
    """One admitted start and its estimated kilobytes."""

    at: float
    cost: int


class Turn(msgspec.Struct, array_like=True):
    """When an operation was first refused, and when it last asked."""

    since: float
    asked: float


class Allowance(msgspec.Struct):
    """Estimated spending in a window that moves with the clock.

    Each charge expires on its own, so no moment restores the whole limit. The
    minimum time between starts bounds the number of charges.
    """

    limit: int = DEFAULT_LIMIT
    charges: list[Charge] = msgspec.field(default_factory=list)
    waiting: dict[str, Turn] = msgspec.field(default_factory=dict)

    @property
    def spent(self) -> int:
        """Estimated kilobytes of every retained charge."""
        return sum(charge.cost for charge in self.charges)

    def settle(self, now: float) -> None:
        """Drop expired charges, and turns that nobody asks for any more.

        A clock that moved back would keep later charges too long. Date them
        now, so that none outlasts one window.
        """
        self.charges = [
            Charge(min(charge.at, now), charge.cost)
            for charge in self.charges
            if charge.at + WINDOW_SECONDS > now
        ]
        self.waiting = {
            name: Turn(min(turn.since, now), min(turn.asked, now))
            for name, turn in self.waiting.items()
            if turn.asked + TURN_SECONDS > now
        }

    def opens_at(self) -> float | None:
        """Find when enough charges will have expired.

        One start may pass the limit, because an operation's size must not
        decide whether it is ever admitted. Later starts then wait longer.

        Returns
        -------
        float or None
            Zero while allowance remains, or None when the limit is zero.
        """
        if self.limit <= 0:
            return None
        remaining = self.spent
        opens = 0.0
        for charge in self.charges:
            if remaining < self.limit:
                break
            remaining -= charge.cost
            opens = charge.at + WINDOW_SECONDS
        return opens

    def ready_for(self, name: str) -> float | None:
        """Find when this operation may start, behind any earlier turns.

        An earlier operation can start sooner and end its turn. If it never
        asks again, its turn lapses at the time given here.

        Returns
        -------
        float or None
            Zero when nothing holds it back, or None when the limit is zero.
        """
        opens = self.opens_at()
        if opens is None:
            return None
        mine = self.waiting.get(name)
        ahead = (
            turn.asked + TURN_SECONDS
            for key, turn in self.waiting.items()
            if key != name and (mine is None or turn.since < mine.since)
        )
        return max(opens, *ahead, 0)

    def admits(self, name: str, now: float) -> bool:
        """Decide whether this operation may start, or give it a turn.

        Call it only when nothing else holds the operation back, so that a turn
        belongs to work that could otherwise run.

        Returns
        -------
        bool
            False while the allowance is spent or another operation is first.
        """
        opens = self.opens_at()
        turn = self.waiting.pop(name, Turn(now, now))
        is_first = all(turn.since <= other.since for other in self.waiting.values())
        is_open = opens is not None and opens <= now
        if is_open and is_first:
            self.charges.append(Charge(now, COSTS.get(name, DEFAULT_COST)))
            return True
        self.waiting[name] = Turn(turn.since, now)
        return False
