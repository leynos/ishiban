"""Read one selected session's history through its registered owner.

``SessionHistoryReader`` adds an exact board revision, two slots, one deadline
and a short ``HistoryCache`` to ``SessionReads``. Ownership and generation are
part of the cache key, so a cached conversation cannot outlive the binding that
supplied it. Every outcome is a ``ReadStatus``; the HTTP adapter chooses a
status code.
"""

import asyncio
import dataclasses as dc
import time
import typing as typ

import msgspec

from ishiban.domain import StorageUnavailableError
from ishiban.history_cache import HistoryCache, HistoryKey, TimerScheduler, call_later
from ishiban.lody_usage import note_reuse
from ishiban.session_read_results import ReadResult, ReadStatus
from ishiban.task_ownership import read_permit

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.domain import SessionProjection
    from ishiban.history_facts import SessionHistory
    from ishiban.session_reads import SessionReads

_SLOTS = 2
DEADLINE_SECONDS = 30.0


class _Miss(typ.NamedTuple):
    """Carry a checked selection that no cached reply can answer."""

    projection: SessionProjection
    key: HistoryKey


class SessionHistoryReader:
    """Bound and cache owner-routed history independently of collector storage."""

    def __init__(
        self,
        reads: SessionReads,
        *,
        clock: cabc.Callable[[], float] = time.monotonic,
        deadline_seconds: float = DEADLINE_SECONDS,
        schedule: TimerScheduler = call_later,
    ) -> None:
        """Reserve separate slots so history cannot starve other session reads.

        For example, two slow conversations leave activity reads unaffected.
        The clock decides when a cached conversation expires, the scheduler
        releases it when no read asks again, and the deadline bounds one read
        including its wait for a slot.
        """
        self.deadline_seconds = deadline_seconds
        self._events = reads.events
        self.workspace_id = reads.queries.workspace_id
        self._queries = reads.queries
        self._reads = reads.isolated(slots=_SLOTS, timeout=deadline_seconds)
        self._slots = asyncio.Semaphore(_SLOTS)
        self._cache = HistoryCache(clock=clock, schedule=schedule)
        self._active_loads: dict[HistoryKey, object] = {}

    def forget(self, session_id: str, revision: int) -> None:
        """Make the next read of this selection ask its provider again.

        A load that is already running can still answer its own caller. It can
        no longer fill the cache, so the next read cannot reuse its result.
        """
        selection = (session_id, revision)
        for key in (*self._cache.keys(), *self._active_loads):
            if (key.session_id, key.revision) == selection:
                self._cache.discard(key)
                self._active_loads.pop(key, None)

    async def read(self, session_id: str, revision: int) -> ReadResult[SessionHistory]:
        """Read visible history for one exact board revision.

        This is a cached query: it may fill the worker's short cache, but it
        writes nothing to the journal or the activity sidecar. One deadline
        covers the wait for a slot and the provider read. A cached reply needs
        no slot, so slow providers cannot delay it.

        Returns
        -------
        ReadResult[SessionHistory]
            For example, a peer without a history reader is unsupported and
            never reaches the default provider.
        """
        try:
            async with asyncio.timeout(self.deadline_seconds):
                known = await self._lookup(session_id, revision)
                if isinstance(known, ReadResult):
                    return known
                async with read_permit(self._slots):
                    return await self._read(session_id, revision)
        except TimeoutError as error:
            self._events.history_failure(self.workspace_id, session_id, error)
            return ReadResult(ReadStatus.UNAVAILABLE, revision, reason="deadline")
        except StorageUnavailableError as error:
            self._events.history_failure(self.workspace_id, session_id, error)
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
            # Owner and generation reads can yield while the journal advances.
            _, rejected = await self._select(session_id, revision)
            if rejected is not None:
                return rejected
        except StorageUnavailableError as error:
            self._events.history_failure(self.workspace_id, session_id, error)
            return ReadResult(ReadStatus.UNAVAILABLE, revision)
        if key.generation != result.generation:
            self._events.history_outcome("session_history.stale")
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
            self._events.history_outcome("session_history.stale")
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

    async def _lookup(
        self, session_id: str, revision: int
    ) -> ReadResult[SessionHistory] | _Miss:
        """Reuse only a matching binding, for example when reopening a child.

        Returns
        -------
        ReadResult[SessionHistory] | _Miss
            A cached reply or a rejection, or what a provider read needs.
        """
        projection, rejected = await self._select(session_id, revision)
        if projection is None:
            return rejected or ReadResult(ReadStatus.MISSING, revision)
        key = await self._key(session_id, revision)
        cached = self._cache.fresh(key)
        if cached is not None:
            self._events.history_outcome("session_history.cache_hit")
            note_reuse("session.history")
            return cached
        return _Miss(projection, key)

    async def _read(self, session_id: str, revision: int) -> ReadResult[SessionHistory]:
        """Ask the provider, unless the wait for a slot changed the answer.

        Another reader may have cached the conversation meanwhile, and the
        revision or the connection may have moved on.

        Returns
        -------
        ReadResult[SessionHistory]
            History keyed by the public session identity.
        """
        known = await self._lookup(session_id, revision)
        if isinstance(known, ReadResult):
            return known
        projection, key = known
        self._events.history_outcome("session_history.cache_miss")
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
            for _ in range(self._cache.remember(key, result)):
                self._events.history_outcome("session_history.cache_evicted")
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
