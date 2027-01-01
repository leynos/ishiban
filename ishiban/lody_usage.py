"""Count Lody command outcomes by operation, without identifiers or bytes.

These counts live in the shared admission file, so the collector and server
add to the same totals across restarts. They describe commands, not traffic.
``docs/lody-egress.md`` explains how to measure transferred bytes.
"""

import collections
import contextvars
import typing as typ

import msgspec

MAX_OPERATIONS = 32
OVERFLOW = "other"

type Outcome = typ.Literal[
    "starts", "completed", "failed", "refused", "deferred", "reused"
]


class Tally(msgspec.Struct):
    """Totals for one operation since the counts began.

    ``starts`` can exceed the outcomes while a command runs, or after a process
    ends without recording one. ``reused`` counts answers from Ishiban's own
    caches. They start no online command. A reused ``session.list`` can still run
    Lody's offline listing, which moves no data.
    """

    starts: int = 0
    completed: int = 0
    failed: int = 0
    refused: int = 0
    deferred: int = 0
    reused: int = 0


class Usage(msgspec.Struct):
    """Bounded totals by fixed operation name, for example ``session.list``."""

    since: float = 0
    operations: dict[str, Tally] = msgspec.field(default_factory=dict)

    def count(self, name: str, outcome: Outcome, now: float, by: int = 1) -> None:
        """Add to one total, grouping names beyond the bound together."""
        self.since = self.since or now
        if name not in self.operations and len(self.operations) >= MAX_OPERATIONS:
            name = OVERFLOW
        tally = self.operations.setdefault(name, Tally())
        setattr(tally, outcome, getattr(tally, outcome) + by)

    def rows(self) -> list[dict[str, object]]:
        """List each operation's totals in name order.

        Returns
        -------
        list
            For example, ``{"operation": "session.list", "starts": 1, ...}``.
        """
        return [
            {"operation": name, **msgspec.structs.asdict(tally)}
            for name, tally in sorted(self.operations.items())
        ]


REUSED = contextvars.ContextVar[collections.Counter[str] | None](
    "lody_reused", default=None
)


def note_reuse(operation: str) -> None:
    """Count an answer from a cache in memory, for the next budget write.

    Pass a fixed operation name, never a session or a query. A process that
    ends before its next budget write loses the counts that it still holds.
    """
    pending = REUSED.get()
    if pending is not None:
        pending[operation] += 1
