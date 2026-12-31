"""Prove that Studio's cache reports and recovers from writes it could not keep."""

import asyncio
import contextlib
import logging
import typing as typ
from unittest import mock

import httpx2
import pytest
from diagnostic_assertions import assert_warning_contract
from studio_support import app_transport, studio_transport
from test_github_pr_support import make_installation_payload

from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_issue_reads import list_cached_issues
from ishiban.storage.remote_cache_lody import (
    MAX_LODY_CATALOGUE_ROWS,
    MAX_WORKSPACE_REPOSITORIES,
    read_cached_lody_catalogues,
    replace_workspace_repositories,
)
from ishiban.storage.remote_cache_repositories import read_cached_repositories
from ishiban.studio_github import StudioGitHubSync
from ishiban.studio_lody import StudioLodyReader
from ishiban.studio_lody_decoders import (
    CachedAgentConfigRow,
    CachedAgentRoleRow,
    CachedMachineRow,
    CachedMcpServerRow,
    CachedProjectRow,
    CachedWorkspaceRepoLink,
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
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Returning access refetches issues instead of trusting the purged ETag."""
    async with _private_sync(tmp_path) as (cache, sync):
        await sync.sync_installations(_WS)
        await sync.sync_repository_issues(_REPO)
        await sync.sync_issue_detail(_REPO, 104)
        count = len(await list_cached_issues(cache, repository=_REPO))
        caplog.set_level(logging.WARNING, logger="ishiban.studio_github")
        revoked = studio_transport(installed=False)
        try:
            for _ in range(2):
                await StudioGitHubSync(cache, revoked).sync_installations(_WS)
        finally:
            await revoked.close()
        # The second sync finds nothing left to delete, so it reports nothing.
        purged = f"Remote cache purged reason=access_revoked rows={count}"
        assert_warning_contract(
            caplog, [("ishiban.studio_github", purged)], secrets=(_REPO,)
        )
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
async def test_eviction_reports_how_many_issues_left(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A cache that is too small must say so, without naming a repository."""
    caplog.set_level(logging.WARNING, logger="ishiban.storage.remote_cache")
    async with _private_sync(tmp_path) as (cache, sync):
        await sync.sync_installations(_WS)
        await sync.sync_repository_issues(_REPO)
        assert not caplog.messages, "Report nothing while every issue fits."
        count = len(await list_cached_issues(cache, repository=_REPO))
        small = RemoteCacheStore(tmp_path / "cache", max_cached_issues=0)
        await small.initialize()
        try:
            assert await small.prune_lru_issues() == count, "Evict every issue."
        finally:
            await small.close()
    evicted = f"Remote cache purged reason=eviction rows={count}"
    assert_warning_contract(
        caplog, [("ishiban.storage.remote_cache", evicted)], secrets=(_REPO,)
    )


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


_RESOURCES = {
    "machines": "machine",
    "agent_configs": "agent-config",
    "agent_roles": "agent-role",
    "projects": "project",
    "mcp_servers": "mcp",
}
_ROWS: dict[str, tuple[str, cabc.Callable[[int], object]]] = {
    "machines": (
        "machines",
        lambda n: CachedMachineRow(
            f"m{n}",
            "box",
            "online",
            can_use=True,
            availability={},
            capabilities={},
            quota=[],
        ),
    ),
    "agent_configs": (
        "agentConfigs",
        lambda n: CachedAgentConfigRow(
            f"c{n}", "cx", None, "codex", "acp", {}, {}, None
        ),
    ),
    "agent_roles": (
        "agentRoles",
        lambda n: CachedAgentRoleRow(
            f"r{n}", "reviewer", "", None, 0, None, "workspace", 0, {}, {}
        ),
    ),
    "projects": (
        "projects",
        lambda n: CachedProjectRow(f"p{n}", "app", "local", None, None, None),
    ),
    "mcp_servers": ("mcpServers", lambda n: CachedMcpServerRow(f"s{n}", "docs", {})),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("catalogue", list(_ROWS))
async def test_catalogue_limit_keeps_the_last_complete_snapshot(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, catalogue: str
) -> None:
    """Store a full catalogue whole, and refuse one more row outright."""
    key, build = _ROWS[catalogue]
    rows = tuple(build(n) for n in range(MAX_LODY_CATALOGUE_ROWS + 1))
    offered = {_RESOURCES[catalogue]: rows[:-1]}
    reader = StudioLodyReader()

    async def read(resource: str, *_binding: object) -> tuple[object, ...]:
        """Answer each catalogue from memory instead of running Lody.

        Returns
        -------
        tuple[object, ...]
            The offered rows, or none for another resource.
        """
        return await asyncio.sleep(0, result=offered.get(resource, ()))

    monkeypatch.setattr(reader, "_read_catalogue", read)
    cache = RemoteCacheStore(tmp_path / "cache")
    await cache.initialize()
    try:
        whole = await reader.sync_dispatch_catalogues(cache, _WS, "leynos")
        assert whole.freshness == "refreshed", "Accept a catalogue at the limit."
        offered[_RESOURCES[catalogue]] = rows
        over = await reader.sync_dispatch_catalogues(cache, _WS, "leynos")
        assert (over.freshness, over.error_category) == ("stale", "protocol"), (
            "Report the limit through the redacted failure path."
        )
        warm = await read_cached_lody_catalogues(cache, _WS)
        assert len(warm[key]) == MAX_LODY_CATALOGUE_ROWS, (
            "Keep every row of the last complete snapshot."
        )
    finally:
        await cache.close()


@pytest.mark.asyncio
async def test_repository_link_limit_keeps_the_last_complete_list(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Too many linked repositories record a failure rather than escaping."""
    links = tuple(
        CachedWorkspaceRepoLink(f"leynos/r{n}", n, is_private=False)
        for n in range(MAX_WORKSPACE_REPOSITORIES + 1)
    )
    reader = StudioLodyReader()
    read = mock.AsyncMock(side_effect=(links[:-1], links))
    monkeypatch.setattr(reader, "list_repositories", read)
    cache = RemoteCacheStore(tmp_path / "cache")
    await cache.initialize()
    try:
        whole = await reader.sync_workspace_repositories(cache, _WS, "leynos")
        assert whole.freshness == "refreshed", "Accept a list at the limit."
        over = await reader.sync_workspace_repositories(cache, _WS, "leynos")
        assert over.error_category == "protocol", "Classify the limit violation."
        kept = await read_cached_repositories(cache, _WS)
        assert len(kept) == MAX_WORKSPACE_REPOSITORIES, "Keep the last full list."
    finally:
        await cache.close()
