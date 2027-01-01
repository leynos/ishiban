"""Own bounded cache and task lifecycles for read-only Lody metadata calls."""

import collections
import dataclasses
import typing as typ

import msgspec

from ishiban import diagnostics
from ishiban.cache_entries import fresh_cache_entry, remember_cache_entry
from ishiban.lody_usage import note_reuse
from ishiban.protocol import ProtocolError
from ishiban.task_ownership import (
    cancel_and_reap,
    shield_read,
    singleflight_task,
)

LOGGER = diagnostics.get_logger(__name__)
CAPACITY_WARNING_INTERVAL_SECONDS = 30.0

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc

    from ishiban.task_ownership import FlightKey, ReadGroup


@dataclasses.dataclass(frozen=True, slots=True)
class CachedReadPolicy:
    """Configure one adapter's cache and pending-read limits."""

    capacity: int
    max_inflight: int
    success_seconds: float
    failure_seconds: float
    # The fixed name under which usage counts a cache hit.
    operation: str = "other"


@dataclasses.dataclass(frozen=True, slots=True)
class _CacheEntry[Value]:
    """Retain a successful or unavailable value until its monotonic expiry."""

    expires_at: float
    value: Value | None


class CachedLodyReads[Key, Value]:
    """Share one validated CLI result per key within bounded cache ownership.

    For example, an unavailable observation receives a shorter TTL than a
    verified show result; each adapter supplies its own identity checks and
    subprocess deadline through ``load``.
    """

    def __init__(
        self,
        policy: CachedReadPolicy,
        clock: cabc.Callable[[], float],
        load: cabc.Callable[[Key], cabc.Coroutine[object, object, Value | None]],
        *,
        is_success: cabc.Callable[[Value], bool] | None = None,
    ) -> None:
        """Bind one adapter's policy, clock and verified CLI loader."""
        self._policy = policy
        self._clock = clock
        self._loader = load
        self._is_success = is_success
        self._cache: collections.OrderedDict[Key, _CacheEntry[Value]] = (
            collections.OrderedDict()
        )
        self._inflight: dict[FlightKey[Key], asyncio.Task[Value | None]] = {}
        # At most one writer per active key, bounded by max_inflight. The
        # cache can expire or evict a newer result while an old load runs.
        self._writers: dict[Key, object] = {}
        self._is_closed = False
        self._next_capacity_warning_at: float | None = None
        self._suppressed_capacity_warnings = 0

    async def read(self, key: Key, *, group: ReadGroup | None = None) -> Value | None:
        """Return a cached or shared verified result, without waiter ownership.

        For example, cancelling one HTTP waiter leaves a shared CLI task
        available to another caller until this service closes. The HTTP adapters
        pass ``group=None``. The observer supplies its generation's group for
        shared readers. Only pending work is partitioned by group, so a fresh
        entry for this key remains available to either caller.

        Returns
        -------
        Value or None
            A verified result, cached unavailability, or capacity rejection.
        """
        if self._is_closed:
            return None
        entry = fresh_cache_entry(self._cache, key, now=self._clock())
        if entry is not None:
            note_reuse(self._policy.operation)
            return entry.value
        task = singleflight_task(
            self._inflight,
            (group, key),
            capacity=self._policy.max_inflight,
            load=self._load,
        )
        if task is None:
            self._warn_capacity()
            return None
        return await shield_read(task)

    def _warn_capacity(self) -> None:
        """Log one fixed-category warning per interval for this reader.

        For example, three rejections at one instant log once; the next
        interval reports the two suppressed warnings without revealing keys.
        """
        now = self._clock()
        next_warning = self._next_capacity_warning_at
        if next_warning is not None and now < next_warning:
            self._suppressed_capacity_warnings += 1
            return
        if self._suppressed_capacity_warnings:
            LOGGER.warning(
                "Lody metadata unavailable category=capacity "
                f"suppressed={self._suppressed_capacity_warnings}",
            )
        else:
            LOGGER.warning("Lody metadata unavailable category=capacity")
        self._next_capacity_warning_at = now + CAPACITY_WARNING_INTERVAL_SECONDS
        self._suppressed_capacity_warnings = 0

    async def close(self) -> None:
        """Stop admission, then cancel and reap every owned pending CLI read."""
        if self._is_closed:
            return
        self._is_closed = True
        await cancel_and_reap(self._inflight.values())
        self._inflight.clear()
        self._cache.clear()

    async def _load(self, key: Key) -> Value | None:
        """Map expected CLI failures to short-lived unavailable results.

        Returns
        -------
        Value or None
            Verified adapter output or a bounded failure marker.
        """
        token = object()
        self._writers[key] = token
        try:
            value = await self._read_adapter(key)
            if self._writers.get(key) is token:
                self._remember(key, value)
            return value
        finally:
            if self._writers.get(key) is token:
                del self._writers[key]

    async def _read_adapter(self, key: Key) -> Value | None:
        """Collect a result without exposing exception text in diagnostics.

        Returns
        -------
        Value or None
            For example, a timed-out CLI read returns an unavailable result.
        """
        # Exception text can contain credentials or source payloads.
        try:
            return await self._loader(key)
        except TimeoutError:
            LOGGER.warning("Lody metadata unavailable category=deadline")
        except ProtocolError, msgspec.DecodeError:
            LOGGER.warning("Lody metadata unavailable category=protocol")
        except OSError:
            LOGGER.warning("Lody metadata unavailable category=cli")
        return None

    def _remember(self, key: Key, value: Value | None) -> None:
        """Apply the winning result's TTL, including the shorter failure TTL."""
        is_success = value is not None and (
            self._is_success is None or self._is_success(value)
        )
        lifetime = (
            self._policy.success_seconds if is_success else self._policy.failure_seconds
        )
        remember_cache_entry(
            self._cache,
            key,
            _CacheEntry(self._clock() + lifetime, value),
            capacity=self._policy.capacity,
        )
