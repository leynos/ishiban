"""Check that ended access to a private repository leaves nothing to serve."""

import contextlib
import dataclasses as dc
import typing as typ
from unittest import mock

import pytest
import pytest_asyncio
from studio_support import cached_issue, studio_transport

from ishiban.github_app_transport import GitHubAppTransport
from ishiban.github_facts import IssueFacts
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_issue_reads import list_cached_issues
from ishiban.storage.remote_cache_lody import replace_workspace_repositories
from ishiban.storage.remote_cache_queries import upsert_issues
from ishiban.storage.remote_cache_repositories import read_cached_repositories
from ishiban.studio_github import StudioGitHubSync
from ishiban.studio_lody_decoders import CachedWorkspaceRepoLink
from ishiban.studio_lody_sync import record_sync_failure
from ishiban.studio_responses import missing_issue_response

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.github_app_http import GitHubRESTResponse
    from ishiban.storage.remote_cache import SyncWatermark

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
    assert repository.access_status == "not_installed", (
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
@pytest.mark.parametrize("is_detail", [False, True])
async def test_a_purge_after_the_write_takes_its_watermark(
    access: _Access, *, is_detail: bool
) -> None:
    """A purge after either write must remove its success marker too."""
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
        outcome = (
            await access.granted.sync_issue_detail(_REPO, 104)
            if is_detail
            else await access.granted.sync_repository_issues(_REPO)
        )
    assert not await list_cached_issues(access.cache), "Access has ended."
    key = ("github_issue_comments", f"{_REPO}#104") if is_detail else _LIST
    assert await access.cache.read_watermark(*key) is None, "Purge the marker."
    if is_detail:
        reply = missing_issue_response(outcome)
        assert reply.result == "unavailable", "A purge cannot prove absence."


@pytest.mark.asyncio
@pytest.mark.parametrize("is_purged", [False, True])
async def test_a_failure_keeps_only_an_etag_that_is_still_stored(
    access: _Access, *, is_purged: bool
) -> None:
    """A purge while a failure is recorded must not leave its ETag behind."""
    read = access.cache.read_watermark

    async def _read_then_purge(kind: str, scope: str) -> SyncWatermark | None:
        """End access and prove it again once the failure has read its row.

        Returns
        -------
        SyncWatermark | None
            The row from before the purge.
        """
        mark = await read(kind, scope)
        if is_purged and (kind, scope) == _LIST:
            await access.revoked.sync_installations(_WS)
            await access.granted.sync_installations(_WS)
        return mark

    with mock.patch.object(access.cache, "read_watermark", _read_then_purge):
        await record_sync_failure(access.cache, *_LIST, ("http", None))
    mark = await access.cache.read_watermark(*_LIST)
    assert mark is not None, "Record the failure so reads back off."
    assert mark.retry_after_at is not None, "Keep the delay before the next read."
    assert (mark.etag is None) == is_purged, "Keep the ETag only with its issues."
    outcome = await access.granted.sync_repository_issues(_REPO)
    assert outcome.freshness == ("refreshed" if is_purged else "revalidated"), (
        "Read a purged list in full, and an intact one conditionally."
    )
    assert await list_cached_issues(access.cache), "Serve the issues again."


@pytest.mark.asyncio
async def test_unknown_repository_refuses_writes(access: _Access) -> None:
    """A missing repository proves neither access nor public visibility."""
    missing = cached_issue("leynos/missing")
    before = await list_cached_issues(access.cache)
    assert not await upsert_issues(
        access.cache, [], replace_open_for=missing.repository
    ), "Do not confirm an empty listing for an unknown repository."
    assert not await upsert_issues(access.cache, [missing]), "Refuse the batch."
    assert not await save_issue_detail(access.cache, missing, []), "Refuse detail."
    assert await list_cached_issues(access.cache) == before, "Keep unrelated issues."


@pytest.mark.asyncio
@pytest.mark.parametrize("replaced", [None, "leynos/public"])
async def test_no_write_path_stores_an_unproven_private_issue(
    access: _Access, replaced: str | None
) -> None:
    """One refused repository keeps the whole batch out, whatever it replaces."""
    issue = cached_issue(_REPO)
    public = dc.replace(issue, repository="leynos/public")
    link = CachedWorkspaceRepoLink(public.repository, 2, is_private=False)
    await replace_workspace_repositories(access.cache, _WS, [_LINK, link], _NOW)
    await access.revoked.sync_installations(_WS)
    assert not await upsert_issues(
        access.cache, [public, issue], replace_open_for=replaced
    ), "Refuse a private repository without proven access."
    assert not await list_cached_issues(access.cache), "Write none of the batch."
