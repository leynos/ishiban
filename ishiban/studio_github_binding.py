"""Bind Studio reads to an owned or a borrowed GitHub installation client.

The API builds a client on first use and closes it. The collector lends the
client that already serves its pull-request lookups, so closing the binding
must leave that client open for its owner.
"""

import asyncio
import typing as typ

from ishiban.github_app_config import GitHubAppError
from ishiban.studio_github import StudioGitHubSync

if typ.TYPE_CHECKING:
    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.storage.remote_cache import RemoteCacheStore
    from ishiban.studio_config import StudioServiceConfig


class GitHubBinding:
    """Serialize the first binding and close only a client created here."""

    def __init__(self, config: StudioServiceConfig, cache: RemoteCacheStore) -> None:
        """Retain construction choices without opening a client.

        For example, a missing GitHub App stays harmless until a read.
        """
        self._config = config
        self._cache = cache
        self._lock = asyncio.Lock()
        self._sync: StudioGitHubSync | None = None
        self.transport: GitHubAppTransport | None = None

    async def sync(self) -> tuple[StudioGitHubSync | None, str | None]:
        """Return the shared adapter, binding the cache to its App identity.

        Returns
        -------
        tuple[StudioGitHubSync or None, str or None]
            Active adapter, or ``(None, category)`` when configuration fails.
        """
        async with self._lock:
            if self._sync is not None:
                return self._sync, None
            try:
                transport = (
                    self._config.borrowed_transport or self._config.build_transport()
                )
            except GitHubAppError as error:
                return None, error.category
            try:
                await self._identify(transport)
            except BaseException:
                await self._release(transport)
                raise
            self.transport = transport
            self._sync = StudioGitHubSync(self._cache, transport)
            return self._sync, None

    async def bind_cache(self) -> None:
        """Bind a cache that opened after the client, for example a rebuilt one."""
        if self.transport is not None:
            await self._identify(self.transport)

    async def close(self) -> None:
        """Forget the client, for example before the cache database closes."""
        transport, self.transport, self._sync = self.transport, None, None
        if transport is not None:
            await self._release(transport)

    async def _identify(self, transport: GitHubAppTransport) -> None:
        """Bind the open cache to the App and host that fill it."""
        await self._cache.ensure_github_app_id(transport.app_id, transport.api_base_url)

    async def _release(self, transport: GitHubAppTransport) -> None:
        """Leave a borrowed client open for the collector that lent it."""
        if transport is not self._config.borrowed_transport:
            await transport.close()
