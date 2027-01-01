"""Decide durable admission from wall time, independent of process lifetimes."""

import hashlib
import typing as typ

import msgspec

from ishiban.lody_allowance import PRIORITY, Allowance, is_charged
from ishiban.lody_usage import Usage

if typ.TYPE_CHECKING:
    from ishiban.lody_feedback import Feedback
    from ishiban.lody_usage import Outcome

_MAX_KEYS = 8192
# A claim outlives the gap between two renewals, but not a stopped collector.
CLAIM_SECONDS = 5.0
_SUCCESS_WINDOW = 5

# Separate minimum lifetimes for successfully read sources. Negative evidence
# has its own deadline, so a failed catalogue cannot starve other probes.
TTL = {"session.list": 3600, "automation.list": 900, "schedule.list": 600}

# An ``auth`` result is a refused sign-in, so it counts with rate limits.
_OUTCOMES: typ.Final[dict[str, Outcome]] = {
    "success": "completed",
    "limited": "refused",
    "auth": "refused",
    "failure": "failed",
}


def opaque(value: str) -> str:
    """Keep provider identifiers out of the local admission file.

    Returns
    -------
    str
        A stable lookup key, for example across a collector restart.
    """
    return hashlib.sha256(value.encode()).hexdigest()


class Lane(msgspec.Struct, frozen=True):
    """One command family and optional opaque member key."""

    name: str
    member: str = ""

    @classmethod
    def parse(cls, args: tuple[str, ...]) -> Lane:
        """Classify fixed argument vectors without inspecting user content.

        Returns
        -------
        Lane
            History names its member before flags, show after the separator.
        """
        name = ".".join(args[:2])
        if name in {"session.history", "agent-config.show"}:
            return cls(name, opaque(args[2]))
        if "--" in args:
            return cls(name, opaque(args[-1]))
        return cls(name)

    @property
    def key(self) -> str:
        """Group repeated failures by operation and member.

        Returns
        -------
        str
            A page offset never gives a failed scan a new identity.
        """
        return self.name + self.member


class Negative(msgspec.Struct):
    """A deferred member or source, with a bounded failure exponent."""

    until: float
    count: int


class Budget(msgspec.Struct):
    """One shared allowance. A lease covers the longest bounded CLI read."""

    next_start: float = 0
    lease: float = 0
    sequence: int = 0
    cooldown: float = 0
    strikes: int = 0
    successes: int = 0
    optional_after: float = 0
    disabled: bool = False
    refused: int = 0
    rooms: int = 0
    fresh: dict[str, float] = msgspec.field(default_factory=dict)
    negatives: dict[str, Negative] = msgspec.field(default_factory=dict)
    members: list[str] | None = None
    offline_after: float = 0
    usage: Usage = msgspec.field(default_factory=Usage)
    allowance: Allowance = msgspec.field(default_factory=Allowance)
    claims: dict[str, float] = msgspec.field(default_factory=dict)

    def reserve(self, lane: Lane, now: float, *, interactive: bool) -> int:
        """Reserve before spawning, with one non-accumulating half-open slot.

        Returns
        -------
        int
            Zero on deferral or a unique completion token.
        """
        if not self._admits(lane, now, interactive=interactive):
            self.usage.count(lane.name, "deferred", now)
            return 0
        self.claims.pop(lane.name, None)
        self.sequence += 1
        self.lease = now + 90
        self.next_start = now + (60 if self.strikes else 10)
        self.usage.count(lane.name, "starts", now)
        return self.sequence

    def _admits(self, lane: Lane, now: float, *, interactive: bool) -> bool:
        """Check every hold, and charge optional work only once it may start.

        Returns
        -------
        bool
            True when the caller must start the command.
        """
        self.settle(now)
        ready = self._free_at(lane, interactive=interactive)
        if ready is None or now < ready:
            return False
        if not is_charged(lane.name, interactive=interactive):
            return True
        if self._yields_until(lane) > now:
            return False
        return self.allowance.admits(lane.name, now, self.sequence + 1)

    def settle(self, now: float) -> None:
        """Drop what has expired, including claims that a moved clock stranded."""
        self.allowance.settle(now)
        self.claims = {
            name: until
            for name, until in self.claims.items()
            if now < until <= now + CLAIM_SECONDS
        }

    def claim(self, lane: Lane, now: float) -> bool:
        """Ask other optional checks to leave the next slot to a small list.

        Call it again within ``CLAIM_SECONDS`` while the answer is True. A
        cooldown, a recent failure, a fresh result or interactive demand can last
        for minutes, so nobody waits for those.

        Returns
        -------
        bool
            True while only the spacing or a running command is in the way.
        """
        self.claims.pop(lane.name, None)
        held = self._held_until(lane, interactive=False)
        is_due = held is not None and held <= now
        if not is_due or self.allowance.limit <= 0:
            return False
        self.claims[lane.name] = now + CLAIM_SECONDS
        return max(self.lease, self.next_start) > now

    def _yields_until(self, lane: Lane) -> float:
        """Find when this optional lane no longer gives way to a claim.

        Returns
        -------
        float
            Zero when no small list waits, or for such a list itself.
        """
        if lane.name in PRIORITY:
            return 0
        return max(self.claims.values(), default=0)

    def ready_at(self, lane: Lane, *, interactive: bool) -> float | None:
        """Find when this lane may next start, assuming no other start first.

        Returns
        -------
        float or None
            Wall-clock seconds, or None while starts need the operator.
        """
        ready = self._free_at(lane, interactive=interactive)
        if not is_charged(lane.name, interactive=interactive):
            return ready
        opens = self.allowance.ready_for(lane.name)
        if ready is None or opens is None:
            return None
        return max(ready, opens, self._yields_until(lane))

    def is_declined(self, lane: Lane, now: float) -> bool:
        """Say whether only the limit or a claim holds an optional lane back.

        The caller should then keep its place, because its own work did not fail.

        Returns
        -------
        bool
            False for a lane that a cooldown, failure or spacing also holds.
        """
        is_yielding = self._yields_until(lane) > now
        if not is_yielding and lane.name not in self.allowance.waiting:
            return False
        ready = self._free_at(lane, interactive=False)
        return ready is not None and ready <= now

    def _free_at(self, lane: Lane, *, interactive: bool) -> float | None:
        """Find when spacing, cooldowns and failures stop holding a lane back.

        A failed operation and its enclosing room can each hold it back.

        Returns
        -------
        float or None
            Wall-clock seconds, or None while starts need the operator.
        """
        held = self._held_until(lane, interactive=interactive)
        return None if held is None else max(held, self.lease, self.next_start)

    def _held_until(self, lane: Lane, *, interactive: bool) -> float | None:
        """Find when everything except a running command and its spacing ends.

        Returns
        -------
        float or None
            Wall-clock seconds, or None while starts need the operator.
        """
        if self.disabled:
            return None
        held = (
            self.negatives[key].until
            for key in (lane.key, lane.member)
            if key in self.negatives
        )
        return max(
            self.cooldown,
            0 if interactive else self.optional_after,
            self.fresh.get(lane.name, 0),
            *held,
        )

    def defer(self, key: str, now: float, minimum: float, jitter: float) -> None:
        """Retain repeated failures for a day beyond their retry floor."""
        old = self.negatives.get(key)
        count = min(7, old.count + 1) if old else 1
        delay = min(3600, 60 * 2 ** (count - 1) * (1 + jitter))
        until = max(now + max(delay, minimum), old.until if old else 0)
        self.negatives[key] = Negative(until, count)
        if len(self.negatives) > _MAX_KEYS:
            self.negatives = {
                k: v for k, v in self.negatives.items() if v.until + 86400 > now
            }
            if len(self.negatives) > _MAX_KEYS:
                # Fail closed instead of evicting live refusal evidence.
                self.disabled = True
                self.negatives.pop(key)

    def refusal(self, now: float, minimum: float, jitter: float) -> None:
        """Interrupt recovery even when the alert came from another process."""
        self.refused += 1
        self.successes = 0
        self.strikes = min(self.strikes + 1, 6)
        delay = min(7200, 300 * 2 ** (self.strikes - 1) * (1 + jitter))
        self.cooldown = max(self.cooldown, now + max(delay, minimum))

    def finish(
        self, lane: Lane, token: int, result: Feedback, timing: tuple[float, float]
    ) -> None:
        """Release only the caller's lease. Late refusals still apply."""
        now, jitter = timing
        self.usage.count(lane.name, _OUTCOMES[result.kind], now)
        if result.kind == "limited":
            self.refusal(now, result.minimum, jitter)
        if result.kind == "auth":
            self.disabled = True
        if self.sequence != token:
            return
        self.lease = 0
        self.next_start = max(self.next_start, now + (60 if self.strikes else 10))
        if result.kind != "success":
            self.successes = 0
            self.defer(lane.key, now, result.minimum, jitter)
            return
        self._success(lane, now)

    def _success(self, lane: Lane, now: float) -> None:
        """Count completed successful reads, never observer uptime."""
        self.negatives.pop(lane.key, None)
        if lane.name in TTL:
            self.fresh[lane.name] = now + TTL[lane.name]
        if lane.name == "session.follow":
            return
        if self.strikes and now >= self.cooldown:
            self.successes += 1
            if self.successes == _SUCCESS_WINDOW:
                self.strikes -= 1
                self.successes = 0
