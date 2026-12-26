"""Check that Studio stores only the issues that it asked GitHub for."""

import contextlib
import typing as typ

import pytest
import pytest_asyncio
from studio_support import altered_issue_transport, studio_transport

from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_lody import replace_workspace_repositories
from ishiban.storage.remote_cache_queries import list_cached_issues
from ishiban.studio_github import StudioGitHubSync
from ishiban.studio_github_detail import read_cached_issue_detail
from ishiban.studio_lody_decoders import CachedWorkspaceRepoLink

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

_WS = "ws-1"
_REPO = "leynos/ishiban"
_NOW = "2026-12-11T21:00:00Z"


@pytest_asyncio.fixture
async def cache(tmp_path: pathlib.Path) -> cabc.AsyncIterator[RemoteCacheStore]:
    """Fill a cache with issue 104 and its detail.

    Yields
    ------
    RemoteCacheStore
        Open cache of one linked public repository.
    """
    async with contextlib.AsyncExitStack() as stack:
        store = RemoteCacheStore(tmp_path / "cache")
        stack.push_async_callback(store.close)
        await store.initialize()
        link = CachedWorkspaceRepoLink(_REPO, 1, is_private=False)
        await replace_workspace_repositories(store, _WS, [link], _NOW)
        transport = studio_transport()
        stack.push_async_callback(transport.close)
        sync = StudioGitHubSync(store, transport)
        await sync.sync_installations(_WS)
        await sync.sync_repository_issues(_REPO)
        await sync.sync_issue_detail(_REPO, 104)
        yield store


@contextlib.asynccontextmanager
async def _altered_sync(
    cache: RemoteCacheStore, changes: dict[str, object]
) -> cabc.AsyncIterator[StudioGitHubSync]:
    """Sync the cache with a GitHub that answers with one altered issue.

    Yields
    ------
    StudioGitHubSync
        Sync whose client closes afterwards.
    """
    transport = altered_issue_transport(changes)
    try:
        yield StudioGitHubSync(cache, transport)
    finally:
        await transport.close()


@pytest.mark.asyncio
async def test_a_detail_of_another_issue_is_refused(cache: RemoteCacheStore) -> None:
    """An answer about issue 105 must not be stored for a request for 104."""
    before = await read_cached_issue_detail(cache, _REPO, 104)
    assert before is not None, "Start with a cached detail."
    async with _altered_sync(cache, {"number": 105, "title": "Other"}) as sync:
        outcome = await sync.sync_issue_detail(_REPO, 104)
    assert (outcome.freshness, outcome.error_category) == ("stale", "protocol"), (
        "Report the refused answer."
    )
    assert await read_cached_issue_detail(cache, _REPO, 104) == before, (
        "Keep the detail that was already cached."
    )
    assert await read_cached_issue_detail(cache, _REPO, 105) is None, (
        "Store nothing for the issue that nobody asked for."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("number", [0, -1, "104", None])
async def test_a_list_with_an_unidentified_issue_is_refused(
    cache: RemoteCacheStore, number: object
) -> None:
    """One issue without a positive number must not replace the cached list."""
    before = await list_cached_issues(cache)
    assert before, "Start with cached issues."
    async with _altered_sync(cache, {"number": number, "title": "Other"}) as sync:
        outcome = await sync.sync_repository_issues(_REPO)
    assert (outcome.freshness, outcome.error_category) == ("stale", "protocol"), (
        "Report the refused list."
    )
    assert await list_cached_issues(cache) == before, "Keep the cached issues."
