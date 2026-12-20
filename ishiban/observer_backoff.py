"""Choose how long the collector waits before starting another observer.

A plain observer exit is retried quickly, as before. An exit that follows a
Lody error record means Lody itself refused the stream, usually because its
Streams service rate-limited room bootstrap. Each reconnect re-joins every
session room, so retrying every few seconds keeps that limit saturated. Those
failures back off in minutes instead. A generation that stays healthy for
``HEALTHY_SECONDS`` proves the source recovered and resets the delay.

The decision itself depends only on its injected clock and random source, so
the collector owns the sleep and tests own time. The single side effect is the
operator warning ``after_exit`` emits when Lody refused the observer, because a
multi-minute wait would otherwise be invisible.
"""

import dataclasses as dc
import secrets
import time
import typing as typ

from ishiban import diagnostics

if typ.TYPE_CHECKING:
    import collections.abc as cabc

LOGGER = diagnostics.get_logger(__name__)
BASE_SECONDS = 1.0
EXIT_CAP_SECONDS = 30.0
UPSTREAM_FLOOR_SECONDS = 60.0
UPSTREAM_CAP_SECONDS = 900.0
HEALTHY_SECONDS = 300.0
_JITTER_FRACTION = 10
_MAX_COUNT = 2_147_483_647
# Fixed labels for the reconnect path; identity-free and saturating, matching
# the ADR 0011 diagnostic contract rather than a metrics backend.
_OUTCOMES = ("refusal", "plain_exit", "healthy_reset")


@dc.dataclass(slots=True)
class ObserverBackoff:
    """Track one collector's reconnect delay across observer generations.

    For example, two upstream refusals in a row wait about 60 s and then about
    120 s, while a plain exit after a healthy hour waits about 1 s.
    """

    clock: cabc.Callable[[], float] = time.monotonic
    randbelow: cabc.Callable[[int], int] = secrets.randbelow
    log_suffix: str = dc.field(default="", kw_only=True)
    is_lody: bool = dc.field(default=True, kw_only=True)
    _delay: float = BASE_SECONDS
    _started_at: float | None = None
    _stopped_at: float | None = None
    _counts: dict[str, int] = dc.field(
        default_factory=lambda: dict.fromkeys(_OUTCOMES, 0)
    )

    def _count(self, outcome: str) -> None:
        """Saturate one fixed-label reconnect counter."""
        self._counts[outcome] = min(_MAX_COUNT, self._counts[outcome] + 1)

    def outcome_counts(self) -> dict[str, int]:
        """Return a fixed-label snapshot of process-local reconnect counts.

        Returns
        -------
        dict of str to int
            Saturating counts keyed by ``observer_backoff.<outcome>``.
        """
        return {f"observer_backoff.{k}": v for k, v in self._counts.items()}

    def start(self) -> None:
        """Mark the start of one observer generation."""
        self._started_at = self.clock()
        self._stopped_at: float | None = None

    def stop(self) -> None:
        """Freeze this generation's healthy lifetime at the source's exit.

        The collector calls this when the observer ends, before it persists
        source loss. Persisting can retry while storage is unavailable, and
        that wait is not healthy observation, so it must not count toward
        ``HEALTHY_SECONDS``. The first call wins, so a later call on another
        exit path cannot widen the window past the observer's real end.
        """
        if self._stopped_at is None:
            self._stopped_at = self.clock()

    @property
    def _lived(self) -> float:
        """The generation's healthy lifetime up to its first stop."""
        if self._started_at is None:
            return 0.0
        ended = self.clock() if self._stopped_at is None else self._stopped_at
        return ended - self._started_at

    def after_exit(self, *, is_upstream_failure: bool) -> float:
        """Return the jittered wait before the next generation and advance.

        ``is_upstream_failure`` is true when Lody reported an error record
        before the observer ended. Only the lifetime captured by :meth:`stop`
        counts as healthy, so a storage retry during source-loss persistence
        cannot reset the escalated delay.

        Returns
        -------
        float
            Seconds to sleep before starting the next observer generation.
        """
        if self._lived >= HEALTHY_SECONDS:
            self._delay = BASE_SECONDS
            self._count("healthy_reset")
        # Both kinds of failure double one shared delay. A plain exit still waits
        # at most 30 s, as it always has; an upstream refusal waits a minute or more.
        self._count("refusal" if is_upstream_failure else "plain_exit")
        if is_upstream_failure:
            delay = max(self._delay, UPSTREAM_FLOOR_SECONDS)
        else:
            delay = min(self._delay, EXIT_CAP_SECONDS)
        self._delay = min(delay * 2, UPSTREAM_CAP_SECONDS)
        wait = delay + self._jitter(delay)
        if is_upstream_failure:
            label = "Lody" if self.is_lody else "Source"
            LOGGER.warning(
                f"{label} refused the observer; reconnecting in {int(wait)} s."
                f"{self.log_suffix}"
            )
        return wait

    def _jitter(self, delay: float) -> float:
        """Spread reconnects by up to a tenth of the delay, and at least a second.

        Returns
        -------
        float
            Extra seconds to add to ``delay``.
        """
        spread_ms = max(1000, int(delay * 1000) // _JITTER_FRACTION)
        return self.randbelow(spread_ms) / 1000
