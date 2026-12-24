"""Share one running provider sync between concurrent Studio requests."""

import asyncio
import dataclasses as dc
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.storage.remote_cache import RemoteCacheStore
    from ishiban.studio_lody import SyncOutcome


def _observe(task: asyncio.Task[SyncOutcome]) -> None:
    """Read a sync's error, for example after its only request was cancelled.

    asyncio reports an unread error with a traceback, which bypasses Studio's
    redacted diagnostics. Waiting requests still receive the error themselves.
    """
    if not task.cancelled():
        task.exception()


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
        self._is_open = True

    async def run(
        self,
        key: tuple[str, str],
        runner: cabc.Callable[[], cabc.Awaitable[SyncOutcome]],
    ) -> SyncOutcome:
        """Join the sync for a key such as ``("lody_machines", "ws-1")``.

        Returns
        -------
        SyncOutcome
            The shared result with the time of the last successful read.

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
            task.add_done_callback(_observe)
            self._running[key] = task
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.cancelled():
                raise
            raise InterruptedError(message) from None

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
