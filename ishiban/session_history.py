"""Read one selected session's history through its registered owner.

``SessionHistoryReader`` adds an exact board revision, two slots, one deadline
and a short cache to ``SessionReads``. Ownership and generation are part of the
cache key, so a cached conversation cannot outlive the binding that supplied
it. Every outcome is a ``ReadStatus``; the HTTP adapter chooses a status code.
"""

import asyncio
import collections
import dataclasses as dc
import time
import typing as typ

import msgspec

from ishiban.cache_entries import fresh_cache_entry, remember_cache_entry
from ishiban.domain import StorageUnavailableError
from ishiban.session_read_results import ReadResult, ReadStatus
from ishiban.task_ownership import read_permit

if typ.TYPE_CHECKING:
    from ishiban.domain import SessionProjection
    from ishiban.history_facts import SessionHistory
    from ishiban.session_reads import SessionReads
    from ishiban.session_registry import ExternalSessionRef

_CAPACITY = 8
_RETENTION_SECONDS = 15
_SLOTS = 2
DEADLINE_SECONDS = 30.0


class HistoryKey(typ.NamedTuple):
    """Fence one cached conversation by revision, owner and connection."""

    session_id: str
    revision: int
    owner: ExternalSessionRef | None = None
    generation: int | None = None


@dc.dataclass(frozen=True, slots=True)
class _Cached:
    """Keep a short-lived result bound to its key."""

    expires_at: float
    result: ReadResult[SessionHistory]


class SessionHistoryReader:
    """Bound and cache owner-routed history independently of collector storage."""

    def __init__(self, reads: SessionReads) -> None:
        """Reserve separate slots so history cannot starve other session reads.

        For example, two slow conversations leave activity reads unaffected.
        """
        self.workspace_id = reads.queries.workspace_id
        self._queries = reads.queries
        self._reads = dc.replace(
            reads,
            semaphore=asyncio.Semaphore(_SLOTS),
            source_budgets={},
            timeout=DEADLINE_SECONDS,
        )
        self._slots = asyncio.Semaphore(_SLOTS)
        self._recent: collections.OrderedDict[HistoryKey, _Cached] = (
            collections.OrderedDict()
        )
        self._expiry_timers: dict[HistoryKey, asyncio.TimerHandle] = {}
        self._active_loads: dict[HistoryKey, object] = {}

    async def read(
        self, session_id: str, revision: int, *, refresh: bool
    ) -> ReadResult[SessionHistory]:
        """Read visible history for one exact board revision.

        One deadline covers the wait for a slot and the provider read.

        Returns
        -------
        ReadResult[SessionHistory]
            For example, a peer without a history reader is unsupported and
            never reaches the default provider.
        """
        try:
            async with asyncio.timeout(DEADLINE_SECONDS), read_permit(self._slots):
                return await self._read(session_id, revision, refresh=refresh)
        except TimeoutError:
            return ReadResult(ReadStatus.UNAVAILABLE, revision, reason="deadline")
        except StorageUnavailableError:
            return ReadResult(ReadStatus.UNAVAILABLE, revision)

    async def confirm(
        self, session_id: str, revision: int, result: ReadResult[SessionHistory]
    ) -> ReadResult[SessionHistory]:
        """Recheck the revision and connection after joining other evidence.

        Returns
        -------
        ReadResult[SessionHistory]
            The original result, or the reason it can no longer be published.
        """
        try:
            _, rejected = await self._select(session_id, revision)
            if rejected is not None:
                return rejected
            key = await self._key(session_id, revision)
        except StorageUnavailableError:
            return ReadResult(ReadStatus.UNAVAILABLE, revision)
        if key.generation != result.generation:
            return ReadResult(ReadStatus.STALE, revision, reason="generation")
        return result

    async def _select(
        self, session_id: str, revision: int
    ) -> tuple[SessionProjection | None, ReadResult[SessionHistory] | None]:
        """Require the exact current revision of a visible board member.

        Returns
        -------
        tuple
            The projection, or the outcome that rejects this selection.
        """
        projection = await self._queries.projection(session_id)
        if projection is None or projection.removed:
            return None, ReadResult(ReadStatus.MISSING, revision)
        if projection.event_revision != revision:
            return None, ReadResult(ReadStatus.STALE, revision, reason="evidence")
        return projection, None

    async def _key(self, session_id: str, revision: int) -> HistoryKey:
        """Resolve the current binding on every read, including a cached one.

        Returns
        -------
        HistoryKey
            For example, a reconnect changes the generation and misses.
        """
        owner = await self._queries.owner(session_id)
        generation = None if owner is None else await self._queries.generation(owner)
        return HistoryKey(session_id, revision, owner, generation)

    async def _read(
        self, session_id: str, revision: int, *, refresh: bool
    ) -> ReadResult[SessionHistory]:
        """Reuse only a matching binding, for example when reopening a child.

        Returns
        -------
        ReadResult[SessionHistory]
            History keyed by the public session identity.
        """
        projection, rejected = await self._select(session_id, revision)
        if projection is None:
            return rejected or ReadResult(ReadStatus.MISSING, revision)
        key = await self._key(session_id, revision)
        if refresh:
            self._recent.pop(key, None)
        cached = fresh_cache_entry(self._recent, key, now=time.monotonic())
        if cached is not None:
            return cached.result
        self._cancel_expiry(key)
        ticket = object()
        self._active_loads[key] = ticket
        try:
            result = await self._load(session_id, projection)
        finally:
            is_current_load = self._active_loads.get(key) is ticket
            if is_current_load:
                del self._active_loads[key]
        # A newer refresh of this selection owns the cache entry.
        if is_current_load and result.value is not None:
            self._remember(key, result)
        return result

    async def _load(
        self, session_id: str, projection: SessionProjection
    ) -> ReadResult[SessionHistory]:
        """Invoke the owner's reader, then require an unchanged board revision.

        Returns
        -------
        ReadResult[SessionHistory]
            For example, an observation arriving mid-read makes it stale.
        """
        result = await self._reads.lookup(
            session_id, projection, lambda ports: ports.history, show=True
        )
        if result.value is None:
            return result
        _, rejected = await self._select(session_id, projection.event_revision)
        if rejected is not None:
            return rejected
        public = msgspec.structs.replace(result.value, session_id=session_id)
        return dc.replace(result, value=public)

    def _remember(self, key: HistoryKey, result: ReadResult[SessionHistory]) -> None:
        """Keep one result until its deadline, cancelling displaced timers."""
        self._cancel_expiry(key)
        expires_at = time.monotonic() + _RETENTION_SECONDS
        remember_cache_entry(
            self._recent, key, _Cached(expires_at, result), capacity=_CAPACITY
        )
        for removed_key in tuple(self._expiry_timers):
            if removed_key not in self._recent:
                self._cancel_expiry(removed_key)
        self._expiry_timers[key] = asyncio.get_running_loop().call_later(
            _RETENTION_SECONDS, self._expire, key, expires_at
        )

    def _cancel_expiry(self, key: HistoryKey) -> None:
        """Discard an obsolete timer after refresh, expiry or LRU eviction."""
        timer = self._expiry_timers.pop(key, None)
        if timer is not None:
            timer.cancel()

    def _expire(self, key: HistoryKey, expires_at: float) -> None:
        """Drop cached prose at its deadline without capturing it in the timer."""
        self._expiry_timers.pop(key, None)
        cached = self._recent.get(key)
        if cached is None or cached.expires_at != expires_at:
            return
        remaining = expires_at - time.monotonic()
        if remaining > 0:
            self._expiry_timers[key] = asyncio.get_running_loop().call_later(
                remaining, self._expire, key, expires_at
            )
            return
        del self._recent[key]
