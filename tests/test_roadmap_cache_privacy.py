"""Purge cached private roadmaps when GitHub App access changes."""

import typing as typ

import pytest
import pytest_asyncio
import sqlalchemy as sa
from studio_support import studio_transport

from ishiban.roadmap_resolution import RoadmapKey, RoadmapSource
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_lody import replace_workspace_repositories
from ishiban.storage.remote_cache_roadmaps import SharedPublications
from ishiban.studio_github import StudioGitHubSync
from ishiban.studio_lody_decoders import CachedWorkspaceRepoLink

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

_WS = "ws-1"
_NOW = "2026-12-11T21:00:00Z"
_REPOSITORIES = ("df12/public", "df12/secret", "leynos/secret")


@pytest_asyncio.fixture
async def seeded(tmp_path: pathlib.Path) -> cabc.AsyncIterator[RemoteCacheStore]:
    """Cache one roadmap for each linked public and private repository.

    Yields
    ------
    RemoteCacheStore
        A cache bound to the first GitHub App.
    """
    cache = RemoteCacheStore(tmp_path / "cache")
    await cache.initialize()
    await cache.ensure_github_app_id(6169224)
    await replace_workspace_repositories(
        cache,
        _WS,
        [
            CachedWorkspaceRepoLink(name, index, is_private=name.endswith("secret"))
            for index, name in enumerate(_REPOSITORIES, start=1)
        ],
        _NOW,
    )
    for name in _REPOSITORIES:
        key = RoadmapKey(name, "1" * 40, "a" * 64)
        await SharedPublications(cache).save(
            key, RoadmapSource("docs/roadmap.md", "abc", f"# {name}")
        )
    yield cache
    await cache.close()


async def _cached(cache: RemoteCacheStore) -> set[str]:
    """Return the repositories that still have roadmap text.

    Returns
    -------
    set of str
        Repository names.
    """
    async with cache.engine.connect() as conn:
        rows = await conn.scalars(sa.text("SELECT repository FROM roadmap_exports"))
        return set(rows)


@pytest.mark.asyncio
async def test_app_change_purges_every_roadmap(
    seeded: RemoteCacheStore,
) -> None:
    """Another App may not have access to text that the first App read."""
    assert await seeded.ensure_github_app_id(7777777), "The App has changed."
    assert await _cached(seeded) == set(), (
        "No text may outlive the App and host that supplied it."
    )


@pytest.mark.asyncio
async def test_unchanged_app_keeps_every_roadmap(seeded: RemoteCacheStore) -> None:
    """A restart with the same App must not discard reusable exports."""
    assert not await seeded.ensure_github_app_id(6169224), "The App is unchanged."
    assert await _cached(seeded) == set(_REPOSITORIES), "Keep every export."


@pytest.mark.asyncio
async def test_revoked_access_purges_the_private_roadmap(
    seeded: RemoteCacheStore,
) -> None:
    """An owner who removes the App also withdraws its cached private text."""
    transport = studio_transport()
    try:
        await StudioGitHubSync(seeded, transport).sync_installations(_WS)
    finally:
        await transport.close()
    assert await _cached(seeded) == {"df12/public", "leynos/secret"}, (
        "Purge the uninstalled owner's private text and nothing else."
    )
