"""Share one running provider sync between concurrent Studio requests."""

import asyncio
import dataclasses as dc
import functools
import typing as typ

from sqlalchemy import exc as sa_exc

from ishiban.lody_usage import note_reuse
from ishiban.storage.remote_cache import is_cache_damage
from ishiban.studio_lody_sync import DEFERRED, SyncOutcome
from ishiban.studio_responses import cached_outcome

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.diagnostics import LoggerSink
    from ishiban.storage.remote_cache import RemoteCacheStore


def _observe(task: asyncio.Task[SyncOutcome]) -> None:
    """Read a sync's error, for example after its only request was cancelled.

    asyncio reports an unread error with a traceback, which bypasses Studio's
    redacted diagnostics. Waiting requests still receive the error themselves.
    """
    if not task.cancelled():
        task.exception()


def log_failed_sync(
    logger: LoggerSink, log_prefix: str, task: asyncio.Task[SyncOutcome]
) -> None:
    """Log one finished sync's failure, whether or not a request still waits.

    The caller supplies its own logger, because ADR 0011 assigns each message to
    one owner. For example, ``Studio GitHub sync unavailable category=deadline``.
    A damaged cache is reported by the read that rebuilds it. Any other error is
    ``unexpected``. Reading it here silences asyncio's own report, so without a
    record nobody would learn of it once the last request has left.
    """
    if task.cancelled():
        return
    error = task.exception()
    if error is None:
        category = task.result().error_category
    elif isinstance(error, sa_exc.SQLAlchemyError | OSError):
        category = None if is_cache_damage(error) else "storage"
    else:
        category = "unexpected"
    if category is not None:
        logger.warning(f"{log_prefix} category={category}")


# Count reuse only for the snapshots that Lody commands fill.
_LODY_REUSE = {
    "github_repositories": "studio.repositories",
    "lody_machines": "studio.catalogues",
}


@dc.dataclass(frozen=True, slots=True)
class SyncLog:
    """Bind one Studio-owned logger to its redacted failure wording."""

    logger: LoggerSink
    prefix: str


async def run_logged_sync(
    flights: SyncFlights,
    log: SyncLog,
    key: tuple[str, str],
    runner: cabc.Callable[[], cabc.Awaitable[SyncOutcome]],
) -> SyncOutcome:
    """Run one shared sync with redacted storage and completion diagnostics.

    For example, a damaged cache raises for the caller to rebuild, while an
    ordinary storage failure returns a stale result with its category.

    Returns
    -------
    SyncOutcome
        The executed or stale result.

    Raises
    ------
    SQLAlchemyError
        If the cache file is damaged.
    OSError
        For the same damage reported outside SQLAlchemy.
    """
    try:
        return await flights.run(
            key, runner, functools.partial(log_failed_sync, log.logger, log.prefix)
        )
    except InterruptedError:
        log.logger.warning(f"{log.prefix} category=storage")
    except (sa_exc.SQLAlchemyError, OSError) as error:
        if is_cache_damage(error):
            raise
    return SyncOutcome(freshness="stale", error_category="storage")


class SyncFlights:
    """Keep at most one sync per resource while any request waits for it.

    ``StudioService`` owns the only instance. A cancelled request leaves the
    sync running, so another waiter still receives its result. ``close`` also
    refuses new syncs, so none can fill a cache that is being discarded.
    """

    def __init__(self, cache: RemoteCacheStore) -> None:
        """Bind the watermarks that date each finished sync."""
        self._cache = cache
        self._running: dict[tuple[str, str], asyncio.Task[SyncOutcome]] = {}
        self._parked: dict[tuple[str, str], asyncio.Event] = {}
        self._is_open = True

    def release_when(self, key: tuple[str, str], parked: asyncio.Event) -> None:
        """Let requests leave the sync for ``key`` while ``parked`` is set.

        The sync keeps running. For example, a catalogue refresh that waits for
        its next Lody slot does not hold the page open.
        """
        self._parked[key] = parked

    async def reuse(self, key: tuple[str, str], *, force: bool) -> SyncOutcome | None:
        """Respect provider backoff even during an explicit refresh.

        Returns
        -------
        SyncOutcome or None
            Cached or stale result, or None when a read is due.
        """
        wm = await self._cache.read_watermark(*key)
        outcome = cached_outcome(wm, self._cache.clock.now_iso(), force=force)
        name = _LODY_REUSE.get(key[0])
        if name and getattr(outcome, "freshness", None) == "cached":
            note_reuse(name)
        return outcome

    async def run(
        self,
        key: tuple[str, str],
        runner: cabc.Callable[[], cabc.Awaitable[SyncOutcome]],
        on_end: cabc.Callable[[asyncio.Task[SyncOutcome]], None] = _observe,
    ) -> SyncOutcome:
        """Join the sync for a key such as ``("lody_machines", "ws-1")``.

        ``on_end`` runs once for a sync that this call starts. It must read the
        task's error, as the default does, and must not raise.

        Returns
        -------
        SyncOutcome
            The shared result with the time of the last successful read, or a
            ``deferred`` one while the sync waits for a permitted start.

        Raises
        ------
        CancelledError
            If the waiting request is cancelled.
        InterruptedError
            If ``close`` stopped the sync, or refused to start it.
        """
        # The cache closed under this sync. The request itself goes on.
        message = "Studio sync stopped with its cache."
        if not self._is_open:
            raise InterruptedError(message)
        task = self._running.get(key)
        if task is None:
            task = asyncio.create_task(self._fly(key, runner))
            task.add_done_callback(on_end)
            self._running[key] = task
        try:
            if await self._has_parked(key, task):
                return await self._deferred(key)
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.cancelled():
                raise
            raise InterruptedError(message) from None

    async def _has_parked(
        self, key: tuple[str, str], task: asyncio.Task[SyncOutcome]
    ) -> bool:
        """Wait until the sync ends or has to wait for a permitted start.

        Returns
        -------
        bool
            False once the sync has a result, even if it parked before that.
        """
        parked = self._parked.get(key)
        if parked is None:
            return False
        signal = asyncio.create_task(parked.wait())
        try:
            await asyncio.wait({task, signal}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            signal.cancel()
        return not task.done()

    async def _deferred(self, key: tuple[str, str]) -> SyncOutcome:
        """Date the last good snapshot while its replacement is unfinished.

        Returns
        -------
        SyncOutcome
            Stale evidence, with no provider failure recorded.
        """
        wm = await self._cache.read_watermark(*key)
        return SyncOutcome("stale", DEFERRED, wm.fetched_at if wm else None)

    async def close(self) -> None:
        """Refuse new syncs, then cancel each running one and wait for it."""
        self._is_open = False
        tasks = list(self._running.values())
        self._running.clear()
        for task in tasks:
            task.cancel()
        # A sync may have failed already. Its own waiters receive that error.
        await asyncio.gather(*tasks, return_exceptions=True)

    def reopen(self) -> None:
        """Admit syncs again once the replacement cache is ready."""
        self._is_open = True

    async def _fly(
        self,
        key: tuple[str, str],
        runner: cabc.Callable[[], cabc.Awaitable[SyncOutcome]],
    ) -> SyncOutcome:
        """Execute one sync and remove its key on completion.

        Returns
        -------
        SyncOutcome
            Completed sync outcome.
        """
        try:
            result = await runner()
            wm = await self._cache.read_watermark(*key)
            return dc.replace(result, synced_at=wm.fetched_at if wm else None)
        finally:
            if self._running.get(key) is asyncio.current_task():
                del self._running[key]
