"""Check how Studio reads the repositories selected for an installation."""

import typing as typ

import httpx2
import pytest
from studio_support import app_transport
from test_github_pr_support import make_installation_payload

from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_lody import replace_workspace_repositories
from ishiban.storage.remote_cache_repositories import read_cached_repositories
from ishiban.studio_github import StudioGitHubSync
from ishiban.studio_github_selection import MAX_SELECTED_REPO_PAGES
from ishiban.studio_lody_decoders import CachedWorkspaceRepoLink

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

_WS = "ws-1"
_NOW = "2026-12-11T21:00:00Z"
_FULL = {"repositories": [{"full_name": f"df12/r{n}"} for n in range(100)]}
_LAST = {"repositories": [{"full_name": "df12/last"}]}


async def _access(
    tmp_path: pathlib.Path, page: cabc.Callable[[int], object]
) -> tuple[str | None, object]:
    """Reconcile one linked repository against scripted inventory pages.

    Returns
    -------
    tuple[str | None, object]
        Error category and the access recorded for ``df12/last``.
    """
    installation = make_installation_payload(
        202, "df12", account_type="Organization"
    ) | {"repository_selection": "selected"}

    def _api(request: httpx2.Request) -> httpx2.Response:
        """Serve the requested inventory page.

        Returns
        -------
        httpx2.Response
            Scripted JSON page.
        """
        return httpx2.Response(200, json=page(int(request.url.params["page"])))

    cache = RemoteCacheStore(tmp_path / "cache")
    transport = app_transport([installation], _api)
    try:
        await cache.initialize()
        link = CachedWorkspaceRepoLink("df12/last", 1, is_private=True)
        await replace_workspace_repositories(cache, _WS, [link], _NOW)
        outcome = await StudioGitHubSync(cache, transport).sync_installations(_WS)
        (row,) = await read_cached_repositories(cache, _WS)
        return outcome.error_category, row.access_status
    finally:
        await transport.close()
        await cache.close()


@pytest.mark.asyncio
async def test_finds_a_repository_on_the_last_permitted_page(
    tmp_path: pathlib.Path,
) -> None:
    """Read every page up to the bound before deciding access."""
    category, access = await _access(
        tmp_path, lambda page: _LAST if page == MAX_SELECTED_REPO_PAGES else _FULL
    )
    assert (category, access) == (None, "accessible"), "Read the final short page."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        pytest.param(_FULL, id="more-pages-than-the-bound"),
        pytest.param({}, id="no-list"),
        pytest.param({"repositories": {}}, id="list-is-an-object"),
        pytest.param([], id="envelope-is-a-list"),
        pytest.param({"repositories": ["df12/last"]}, id="entry-is-a-string"),
        pytest.param({"repositories": [{"id": 1}]}, id="entry-without-a-name"),
        pytest.param({"repositories": [{"full_name": " "}]}, id="blank-name"),
    ],
)
async def test_incomplete_inventory_never_reports_missing_access(
    tmp_path: pathlib.Path, body: object
) -> None:
    """An inventory that Studio could not finish proves nothing about access."""
    category, access = await _access(tmp_path, lambda _page: body)
    assert category is not None, "Report the incomplete read."
    assert access == "unknown", "Keep the access that was last proven."


@pytest.mark.asyncio
async def test_empty_inventory_is_complete(tmp_path: pathlib.Path) -> None:
    """An installation may select nothing, which does settle access."""
    category, access = await _access(tmp_path, lambda _page: {"repositories": []})
    assert (category, access) == (None, "not_installed"), "Accept an empty list."


@pytest.mark.asyncio
async def test_one_failed_inventory_leaves_other_installations_reconciled(
    tmp_path: pathlib.Path,
) -> None:
    """Settle each account that answered, and suspend only the suspended one."""
    installations = [
        make_installation_payload(101, "leynos"),
        make_installation_payload(202, "df12") | {"repository_selection": "selected"},
        make_installation_payload(303, "acme", suspended_at=_NOW),
    ]
    names = ("leynos/open", "df12/last", "acme/paused")
    links = [
        CachedWorkspaceRepoLink(n, i, is_private=True) for i, n in enumerate(names)
    ]
    cache = RemoteCacheStore(tmp_path / "cache")
    transport = app_transport(installations, lambda _request: httpx2.Response(500))
    try:
        await cache.initialize()
        await replace_workspace_repositories(cache, _WS, links, _NOW)
        outcome = await StudioGitHubSync(cache, transport).sync_installations(_WS)
        rows = await read_cached_repositories(cache, _WS)
    finally:
        await transport.close()
        await cache.close()
    assert outcome.error_category is not None, "Report the failed inventory."
    assert {row.repository: row.access_status for row in rows} == {
        "leynos/open": "accessible",
        "df12/last": "unknown",
        "acme/paused": "suspended",
    }, "One failure must not decide another account's access."
