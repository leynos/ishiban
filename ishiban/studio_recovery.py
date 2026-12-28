"""Rebuild Studio's cache when a read finds that its file is damaged."""

import functools
import typing as typ

from sqlalchemy.exc import DatabaseError

from ishiban.storage.remote_cache import is_cache_damage

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncEngine

    from ishiban.storage.remote_cache import RemoteCacheStore


class CacheOwner(typ.Protocol):
    """A service whose reads share one disposable cache."""

    cache: RemoteCacheStore

    async def initialize(self) -> None:
        """Open the cache, creating it when there is none."""

    async def rebuild_cache(self, damaged: AsyncEngine) -> None:
        """Replace the cache unless another read already replaced ``damaged``."""


def recovers_cache[Owner: CacheOwner, **P, T](
    read: cabc.Callable[typ.Concatenate[Owner, P], cabc.Awaitable[T]],
) -> cabc.Callable[typ.Concatenate[Owner, P], cabc.Coroutine[object, object, T]]:
    """Retry a read once on a new cache, for example after a malformed page.

    Locks and other passing storage errors reach the caller with the cache
    intact. Apply it to each public read, not to the helpers that they share.

    Returns
    -------
    collections.abc.Callable
        The read, which also opens the cache before its first use.
    """

    @functools.wraps(read)
    async def _read(owner: Owner, /, *args: P.args, **kwargs: P.kwargs) -> T:
        """Read, and read again only after replacing a damaged cache.

        Returns
        -------
        T
            Result of the wrapped read.

        Raises
        ------
        DatabaseError
            For any storage failure other than a damaged file.
        RuntimeError
            For a failure that no concurrent rebuild explains.
        """
        await owner.initialize()
        engine = owner.cache.engine
        try:
            result = await read(owner, *args, **kwargs)
        except (DatabaseError, RuntimeError) as error:
            if owner.cache.is_open_on(engine) and not is_cache_damage(error):
                raise
        else:
            if owner.cache.is_open_on(engine):
                return result
        # The file was damaged, or another read replaced it during this one.
        await owner.rebuild_cache(engine)
        return await read(owner, *args, **kwargs)

    return _read
