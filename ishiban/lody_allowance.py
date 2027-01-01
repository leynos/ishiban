"""Limit how much optional Lody reading one workspace does in any hour.

Each start is charged an estimate, because a command's traffic is unknown until
it ends. ``ishiban.lody_traffic`` then measures it and ``correct`` replaces the
estimate. ``docs/lody-egress.md`` gives the measurements behind both. The limit
covers only the collector's optional checks. Observation, the catalogue that supports
it and requests from the board or MCP are never charged or refused here.
"""

import typing as typ

import msgspec

if typ.TYPE_CHECKING:
    from ishiban.tcp_counters import Received

WINDOW_SECONDS = 3600
DEFAULT_LIMIT = 10_000

# A waiting operation keeps its turn only while something still asks for it.
# Background checks ask with each catalogue refresh, every five minutes.
TURN_SECONDS = 900

ESSENTIAL: typ.Final = frozenset({"session.follow", "session.list"})

# Small lists that start at most every ten minutes. They are charged, but other
# checks give way to them, and a used-up allowance does not hold them back.
PRIORITY: typ.Final = frozenset({"automation.list", "schedule.list"})

# Typical kilobytes received, for starts whose traffic could not be measured.
COSTS: typ.Final[dict[str, int]] = {
    "automation.list": 10,
    "schedule.list": 50,
    "session.observe": 170,
    "session.status": 85,
    "session.show": 115,
    "session.history": 80,
}
DEFAULT_COST = 100


def is_charged(name: str, *, interactive: bool) -> bool:
    """Say whether an operation spends the allowance.

    Returns
    -------
    bool
        False for essential work and for anything that a person asked for.
    """
    return not interactive and name not in ESSENTIAL


class Charge(msgspec.Struct, frozen=True, array_like=True):
    """One admitted start and its kilobytes, estimated until it is measured.

    ``token`` identifies the start, so that a late result corrects its own
    charge. Charges from an earlier version have no token.
    """

    at: float
    cost: int
    token: int = 0
    is_measured: bool = False


class Turn(msgspec.Struct, array_like=True):
    """When an operation was first refused, and when it last asked."""

    since: float
    asked: float


class Allowance(msgspec.Struct):
    """Spending in a window that moves with the clock.

    Each charge expires on its own, so no moment restores the whole limit. The
    minimum time between starts bounds the number of charges.
    """

    limit: int = DEFAULT_LIMIT
    charges: list[Charge] = msgspec.field(default_factory=list)
    waiting: dict[str, Turn] = msgspec.field(default_factory=dict)

    @property
    def spent(self) -> int:
        """Kilobytes of every retained charge."""
        return sum(charge.cost for charge in self.charges)

    def settle(self, now: float) -> None:
        """Drop expired charges, and turns that nobody asks for any more.

        A clock that moved back would keep later charges too long. Date them
        now, so that none outlasts one window.
        """
        self.charges = [
            msgspec.structs.replace(charge, at=min(charge.at, now))
            for charge in self.charges
            if charge.at + WINDOW_SECONDS > now
        ]
        self.waiting = {
            name: Turn(min(turn.since, now), min(turn.asked, now))
            for name, turn in self.waiting.items()
            if turn.asked + TURN_SECONDS > now
        }

    def correct(self, token: int, received: Received, now: float) -> None:
        """Replace one start's estimate with what it really received.

        An incomplete measurement can only raise the estimate, because it is a
        lower bound. Bytes can arrive until the command ends, so the charge
        expires one window after that. One that has already expired stays gone.
        """
        kilobytes = -(-received.count // 1000)
        for index, charge in enumerate(self.charges):
            if charge.token == token:
                self.charges[index] = msgspec.structs.replace(
                    charge,
                    at=max(charge.at, now),
                    cost=kilobytes
                    if received.is_final
                    else max(charge.cost, kilobytes),
                    is_measured=received.is_final,
                )
        # ``opens_at`` takes the charges in the order in which they expire.
        self.charges.sort(key=lambda charge: charge.at)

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
        if opens is None or name in PRIORITY:
            return None if opens is None else 0.0
        mine = self.waiting.get(name)
        ahead = (
            turn.asked + TURN_SECONDS
            for key, turn in self.waiting.items()
            if key != name and (mine is None or turn.since < mine.since)
        )
        return max(opens, *ahead, 0)

    def admits(self, name: str, now: float, token: int = 0) -> bool:
        """Decide whether this operation may start, or give it a turn.

        Call it only when nothing else holds the operation back, so that a turn
        belongs to work that could otherwise run.

        Returns
        -------
        bool
            False while the allowance is spent or another operation is first.
        """
        opens = self.opens_at()
        charge = Charge(now, COSTS.get(name, DEFAULT_COST), token)
        if name in PRIORITY:
            if opens is not None:
                self.charges.append(charge)
            return opens is not None
        turn = self.waiting.pop(name, Turn(now, now))
        is_first = all(turn.since <= other.since for other in self.waiting.values())
        is_open = opens is not None and opens <= now
        if is_open and is_first:
            self.charges.append(charge)
            return True
        self.waiting[name] = Turn(turn.since, now)
        return False
