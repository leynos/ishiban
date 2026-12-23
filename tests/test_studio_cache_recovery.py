"""Prove that Studio's cache reports and recovers from writes it could not keep."""

import contextlib
import typing as typ
from unittest import mock

import httpx2
import pytest
from studio_support import app_transport, studio_transport
from test_github_pr_support import make_installation_payload

from ishiban.storage import remote_cache_lody
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_lody import (
    read_cached_lody_catalogues,
    replace_workspace_repositories,
)
from ishiban.storage.remote_cache_queries import list_cached_issues
from ishiban.studio_github import StudioGitHubSync
from ishiban.studio_lody import StudioLodyReader
from ishiban.studio_lody_decoders import (
    CachedAgentRoleRow,
    CachedMcpServerRow,
    CachedProjectRow,
    CachedWorkspaceRepoLink,
    LodyCatalogueBatch,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

_WS = "ws-1"
_REPO = "leynos/ishiban"
_NOW = "2026-12-11T21:00:00Z"
_LIST = "github_issues_list"


@contextlib.asynccontextmanager
async def _private_sync(
    tmp_path: pathlib.Path,
) -> cabc.AsyncIterator[tuple[RemoteCacheStore, StudioGitHubSync]]:
    """Link one private repository whose access is not yet known.

    Yields
    ------
    tuple[RemoteCacheStore, StudioGitHubSync]
        Open cache and its GitHub adapter.
    """
    cache = RemoteCacheStore(tmp_path / "cache")
    await cache.initialize()
    transport = studio_transport()
    try:
        await replace_workspace_repositories(
            cache, _WS, [CachedWorkspaceRepoLink(_REPO, 1, is_private=True)], _NOW
        )
        yield cache, StudioGitHubSync(cache, transport)
    finally:
        await transport.close()
        await cache.close()


@pytest.mark.asyncio
async def test_refused_issue_write_is_not_a_successful_sync(
    tmp_path: pathlib.Path,
) -> None:
    """Unknown private access keeps the issues out and leaves no ETag to match."""
    async with _private_sync(tmp_path) as (cache, sync):
        refused = await sync.sync_repository_issues(_REPO)
        assert (refused.freshness, refused.error_category) == (
            "stale",
            "not_installed",
        ), "A refused write must not report fresh data."
        mark = await cache.read_watermark(_LIST, _REPO)
        assert mark is not None, "Record the refusal so reads back off."
        assert (mark.last_status, mark.etag) == ("error", None), (
            "A stored ETag would turn the next read into an empty 304."
        )
        assert not await list_cached_issues(cache, repository=_REPO), (
            "Private issues stay out until access is proven."
        )
        await sync.sync_installations(_WS)
        recovered = await sync.sync_repository_issues(_REPO)
        assert recovered.freshness == "refreshed", "Fetch once access is proven."
        assert await list_cached_issues(cache, repository=_REPO), "Fill the cache."


@pytest.mark.asyncio
async def test_revoked_access_forgets_revalidation_state(
    tmp_path: pathlib.Path,
) -> None:
    """Returning access refetches issues instead of trusting the purged ETag."""
    async with _private_sync(tmp_path) as (cache, sync):
        await sync.sync_installations(_WS)
        await sync.sync_repository_issues(_REPO)
        await sync.sync_issue_detail(_REPO, 104)
        revoked = studio_transport(installed=False)
        try:
            await StudioGitHubSync(cache, revoked).sync_installations(_WS)
        finally:
            await revoked.close()
        assert not await list_cached_issues(cache, repository=_REPO), "Purge issues."
        for kind, key in (
            (_LIST, _REPO),
            ("github_issue_comments", f"{_REPO}#104"),
        ):
            assert await cache.read_watermark(kind, key) is None, (
                f"Purge the {kind} watermark with its rows."
            )
        await sync.sync_installations(_WS)
        restored = await sync.sync_repository_issues(_REPO)
        assert restored.freshness == "refreshed", "A purged list cannot revalidate."
        assert await list_cached_issues(cache, repository=_REPO), "Restore issues."


@pytest.mark.asyncio
async def test_deleted_issue_leaves_the_cache(tmp_path: pathlib.Path) -> None:
    """Once GitHub reports the issue missing, stop offering the cached copy."""
    body = {
        "data": {"repository": {"issue": None}},
        "errors": [{"type": "NOT_FOUND", "path": ["repository", "issue"]}],
    }
    async with _private_sync(tmp_path) as (cache, sync):
        await sync.sync_installations(_WS)
        await sync.sync_issue_detail(_REPO, 104)
        assert await list_cached_issues(cache, repository=_REPO), "Start warm."
        later = app_transport(
            [make_installation_payload(101, "leynos")],
            lambda _request: httpx2.Response(200, json=body),
        )
        try:
            outcome = await StudioGitHubSync(cache, later).sync_issue_detail(_REPO, 104)
        finally:
            await later.close()
        assert (outcome.freshness, outcome.error_category) == ("refreshed", None), (
            "A definite answer is not a failed read."
        )
        assert not await list_cached_issues(cache, repository=_REPO), "Forget it."


def _batch(**rows: tuple[object, ...]) -> LodyCatalogueBatch:
    """Build a batch holding only the named catalogues.

    Returns
    -------
    LodyCatalogueBatch
        Catalogue batch with every other member empty.
    """
    empty = dict.fromkeys(
        ("machines", "agent_configs", "agent_roles", "projects", "mcp_servers"), ()
    )
    return LodyCatalogueBatch(**typ.cast("dict[str, typ.Any]", empty | rows))


_SERVER = CachedMcpServerRow("s1", "docs", {})


@pytest.mark.asyncio
@pytest.mark.parametrize("catalogue", ["agent_roles", "projects", "mcp_servers"])
async def test_oversized_catalogue_keeps_warm_rows_and_backs_off(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, catalogue: str
) -> None:
    """Report an oversized snapshot instead of storing part of it as complete."""
    row = {
        "agent_roles": CachedAgentRoleRow(
            "r1", "reviewer", "", None, 0, None, "workspace", 0, {}, {}
        ),
        "projects": CachedProjectRow("p1", "app", "local", None, None, None),
        "mcp_servers": _SERVER,
    }[catalogue]
    monkeypatch.setattr(remote_cache_lody, "MAX_LODY_CATALOGUE_ROWS", 1)
    batches = (_batch(mcp_servers=(_SERVER,)), _batch(**{catalogue: (row, row)}))
    reader = StudioLodyReader()
    read = mock.AsyncMock(side_effect=batches)
    monkeypatch.setattr(reader, "_read_dispatch_batch", read)
    cache = RemoteCacheStore(tmp_path / "cache")
    await cache.initialize()
    try:
        await reader.sync_dispatch_catalogues(cache, _WS, "leynos")
        outcome = await reader.sync_dispatch_catalogues(cache, _WS, "leynos")
        assert (outcome.freshness, outcome.error_category) == ("stale", "protocol"), (
            "Report the limit through the redacted failure path."
        )
        warm = await read_cached_lody_catalogues(cache, _WS)
        assert [item["name"] for item in warm["mcpServers"]] == ["docs"], (
            "Keep the last complete snapshot."
        )
    finally:
        await cache.close()


@pytest.mark.asyncio
async def test_oversized_repository_links_back_off(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Too many linked repositories record a failure rather than escaping."""
    links = tuple(
        CachedWorkspaceRepoLink(f"leynos/r{n}", n, is_private=False) for n in range(2)
    )
    monkeypatch.setattr(remote_cache_lody, "MAX_WORKSPACE_REPOSITORIES", 1)
    reader = StudioLodyReader()
    monkeypatch.setattr(reader, "list_repositories", mock.AsyncMock(return_value=links))
    cache = RemoteCacheStore(tmp_path / "cache")
    await cache.initialize()
    try:
        outcome = await reader.sync_workspace_repositories(cache, _WS, "leynos")
        assert outcome.error_category == "protocol", "Classify the limit violation."
    finally:
        await cache.close()
