"""Hold a few recent conversations until a fixed deadline.

``SessionHistoryReader`` decides what to read and what may be cached. This
module only stores the replies: it bounds their number, expires them by an
injected clock and releases their text through an injected scheduler.
"""

import asyncio
import collections
import dataclasses as dc
import functools
import typing as typ

from ishiban.cache_entries import fresh_cache_entry, remember_cache_entry

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.history_facts import SessionHistory
    from ishiban.session_read_results import ReadResult
    from ishiban.session_registry import ExternalSessionRef

_CAPACITY = 8
_RETENTION_SECONDS = 15


class ExpiryTimer(typ.Protocol):
    """Withdraw one scheduled expiry, as ``asyncio.TimerHandle`` does."""

    def cancel(self) -> None:
        """Stop the callback from running."""
        ...


type TimerScheduler = cabc.Callable[[float, cabc.Callable[[], None]], ExpiryTimer]


def call_later(delay: float, callback: cabc.Callable[[], None]) -> ExpiryTimer:
    """Schedule on whichever event loop is running when the entry is cached.

    Returns
    -------
    ExpiryTimer
        The loop's handle for this callback.
    """
    return asyncio.get_running_loop().call_later(delay, callback)


class HistoryKey(typ.NamedTuple):
    """Fence one cached conversation by revision, owner and connection."""

    session_id: str
    revision: int
    owner: ExternalSessionRef | None = None
    generation: int | None = None


@dc.dataclass(frozen=True, slots=True)
class _Cached:
    """Keep a short-lived result bound to its deadline."""

    expires_at: float
    result: ReadResult[SessionHistory]


class HistoryCache:
    """Keep up to eight replies for fifteen seconds each.

    For example, ``remember(key, result)`` makes ``fresh(key)`` return
    ``result`` until the clock reaches the deadline. A timer then drops the
    text, even if nobody asks for the key again.
    """

    def __init__(
        self, *, clock: cabc.Callable[[], float], schedule: TimerScheduler
    ) -> None:
        """Follow one clock; a test that replaces it replaces the scheduler too."""
        self._clock = clock
        self._schedule = schedule
        self._replies: collections.OrderedDict[HistoryKey, _Cached] = (
            collections.OrderedDict()
        )
        self._timers: dict[HistoryKey, ExpiryTimer] = {}

    def keys(self) -> tuple[HistoryKey, ...]:
        """List the held keys, for example to discard one selection.

        Returns
        -------
        tuple[HistoryKey, ...]
            Keys from the least to the most recently used.
        """
        return tuple(self._replies)

    def fresh(self, key: HistoryKey) -> ReadResult[SessionHistory] | None:
        """Return a reply that has not expired, and mark it recently used.

        Returns
        -------
        ReadResult[SessionHistory] | None
            ``None`` for a missing or expired key, whose timer also stops.
        """
        cached = fresh_cache_entry(self._replies, key, now=self._clock())
        if cached is None:
            self._cancel(key)
            return None
        return cached.result

    def remember(self, key: HistoryKey, result: ReadResult[SessionHistory]) -> int:
        """Keep one reply until its deadline, cancelling displaced timers.

        Returns
        -------
        int
            How many other replies this one displaced.
        """
        self._cancel(key)
        expires_at = self._clock() + _RETENTION_SECONDS
        remember_cache_entry(
            self._replies, key, _Cached(expires_at, result), capacity=_CAPACITY
        )
        displaced = [held for held in self._timers if held not in self._replies]
        for held in displaced:
            self._cancel(held)
        self._expire_after(_RETENTION_SECONDS, key, expires_at)
        return len(displaced)

    def discard(self, key: HistoryKey) -> None:
        """Drop one reply and its timer, for example after a refresh."""
        self._replies.pop(key, None)
        self._cancel(key)

    def _expire_after(self, delay: float, key: HistoryKey, expires_at: float) -> None:
        """Schedule one expiry whose callback holds no message text."""
        self._timers[key] = self._schedule(
            delay, functools.partial(self._expire, key, expires_at)
        )

    def _cancel(self, key: HistoryKey) -> None:
        """Discard an obsolete timer after refresh, expiry or LRU eviction."""
        timer = self._timers.pop(key, None)
        if timer is not None:
            timer.cancel()

    def _expire(self, key: HistoryKey, expires_at: float) -> None:
        """Drop cached prose at its deadline without capturing it in the timer."""
        self._timers.pop(key, None)
        cached = self._replies.get(key)
        if cached is None or cached.expires_at != expires_at:
            return
        remaining = expires_at - self._clock()
        if remaining > 0:
            self._expire_after(remaining, key, expires_at)
            return
        del self._replies[key]
