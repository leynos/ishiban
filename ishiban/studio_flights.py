"""Share one running provider sync between concurrent Studio requests."""

import asyncio
import dataclasses as dc
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.storage.remote_cache import RemoteCacheStore
    from ishiban.studio_lody import SyncOutcome


class SyncFlights:
    """Keep at most one sync per resource while any request waits for it.

    ``StudioService`` owns the only instance. A cancelled request leaves the
    sync running, so another waiter still receives its result.
    """

    def __init__(self, cache: RemoteCacheStore) -> None:
        """Bind the watermarks that date each finished sync."""
        self._cache = cache
        self._running: dict[tuple[str, str], asyncio.Task[SyncOutcome]] = {}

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
            If ``close`` stopped the sync while the request still waited.
        """
        task = self._running.get(key)
        if task is None:
            task = asyncio.create_task(self._fly(key, runner))
            self._running[key] = task
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.cancelled():
                raise
            # The cache closed under this sync. The request itself goes on.
            message = "Studio sync stopped with its cache."
            raise InterruptedError(message) from None

    async def close(self) -> None:
        """Cancel every running sync and wait until each one has stopped."""
        tasks = list(self._running.values())
        self._running.clear()
        for task in tasks:
            task.cancel()
        # A sync may have failed already. Its own waiters receive that error.
        await asyncio.gather(*tasks, return_exceptions=True)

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
