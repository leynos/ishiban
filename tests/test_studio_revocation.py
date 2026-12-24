"""Check that ended access to a private repository leaves nothing to serve."""

import contextlib
import typing as typ
from unittest import mock

import pytest
import pytest_asyncio
from studio_support import studio_transport

from ishiban.github_app_transport import GitHubAppTransport
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_lody import replace_workspace_repositories
from ishiban.storage.remote_cache_queries import list_cached_issues
from ishiban.studio_github import StudioGitHubSync
from ishiban.studio_github_readers import read_cached_repositories
from ishiban.studio_lody_decoders import CachedWorkspaceRepoLink

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.github_app_http import GitHubRESTResponse

_WS = "ws-1"
_REPO = "leynos/ishiban"
_NOW = "2026-12-11T21:00:00Z"
_LIST = ("github_issues_list", _REPO)
_LINK = CachedWorkspaceRepoLink(_REPO, 1, is_private=True)


class _Access(typ.NamedTuple):
    """One cache as the App sees it before and after losing its installation."""

    cache: RemoteCacheStore
    granted: StudioGitHubSync
    revoked: StudioGitHubSync


@pytest_asyncio.fixture
async def access(tmp_path: pathlib.Path) -> cabc.AsyncIterator[_Access]:
    """Fill the cache from one linked private repository.

    Yields
    ------
    _Access
        The open cache, with a sync for each state of the installation.
    """
    async with contextlib.AsyncExitStack() as stack:
        cache = RemoteCacheStore(tmp_path / "cache")
        stack.push_async_callback(cache.close)
        await cache.initialize()
        syncs = []
        for is_installed in (True, False):
            transport = studio_transport(installed=is_installed)
            stack.push_async_callback(transport.close)
            syncs.append(StudioGitHubSync(cache, transport))
        await replace_workspace_repositories(cache, _WS, [_LINK], _NOW)
        await syncs[0].sync_installations(_WS)
        await syncs[0].sync_repository_issues(_REPO)
        assert await list_cached_issues(cache), "Start with private issues."
        yield _Access(cache, *syncs)


@pytest.mark.asyncio
async def test_revocation_reaches_an_unlinked_repository(access: _Access) -> None:
    """Relinking must not restore text that outlived its access."""
    await replace_workspace_repositories(access.cache, _WS, [], _NOW)
    await access.revoked.sync_installations(_WS)
    assert not await list_cached_issues(access.cache), "Purge without a link."
    await replace_workspace_repositories(access.cache, _WS, [_LINK], _NOW)
    (repository,) = await read_cached_repositories(access.cache, _WS)
    assert repository["accessStatus"] == "not_installed", (
        "Do not remember access that ended while the repository was unlinked."
    )


def _after_probe(
    then: cabc.Callable[[], cabc.Awaitable[object]],
) -> contextlib.AbstractContextManager[object]:
    """Run ``then`` between GitHub's answer to a list probe and its use.

    Returns
    -------
    contextlib.AbstractContextManager
        Patch that delays every list probe.
    """
    probe = GitHubAppTransport.get_rest

    async def _delayed(
        transport: GitHubAppTransport, owner: str, path: str, *, etag: str | None = None
    ) -> GitHubRESTResponse:
        """Answer the probe after the other sync has finished.

        Returns
        -------
        GitHubRESTResponse
            GitHub's answer from before that sync.
        """
        response = await probe(transport, owner, path, etag=etag)
        if "/issues" in path:
            await then()
        return response

    return mock.patch.object(GitHubAppTransport, "get_rest", _delayed)


@pytest.mark.asyncio
async def test_a_late_304_cannot_revalidate_purged_issues(access: _Access) -> None:
    """A purge during the probe turns its 304 into a refusal."""
    with _after_probe(lambda: access.revoked.sync_installations(_WS)):
        outcome = await access.granted.sync_repository_issues(_REPO)
    assert (outcome.freshness, outcome.error_category) == ("stale", "not_installed"), (
        "Purged issues are not revalidated."
    )
    mark = await access.cache.read_watermark(*_LIST)
    assert mark is not None, "Record the refusal so reads back off."
    assert mark.etag is None, "The old ETag would make each later read an empty 304."


@pytest.mark.asyncio
async def test_a_late_304_refetches_once_access_returns(access: _Access) -> None:
    """Access that ended and returned during the probe leaves an empty list."""

    async def _flicker() -> None:
        """End the App's access, then prove it again."""
        await access.revoked.sync_installations(_WS)
        await access.granted.sync_installations(_WS)

    with _after_probe(_flicker):
        outcome = await access.granted.sync_repository_issues(_REPO)
    assert outcome.freshness == "refreshed", "A 304 says nothing about purged rows."
    assert await list_cached_issues(access.cache), "Fetch the purged issues again."


@pytest.mark.asyncio
async def test_a_purge_after_the_write_takes_its_watermark(access: _Access) -> None:
    """Issues and their ETag are stored together, so neither outlives the other."""
    await access.revoked.sync_installations(_WS)
    await access.granted.sync_installations(_WS)
    upkeep = access.cache.prune_lru_issues

    async def _purge() -> int:
        """End access as soon as the issues are stored.

        Returns
        -------
        int
            Evicted rows.
        """
        await access.revoked.sync_installations(_WS)
        return await upkeep()

    with mock.patch.object(access.cache, "prune_lru_issues", _purge):
        await access.granted.sync_repository_issues(_REPO)
    assert not await list_cached_issues(access.cache), "Access has ended."
    assert await access.cache.read_watermark(*_LIST) is None, (
        "An ETag without its issues would make each later read an empty 304."
    )
