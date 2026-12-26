"""Purge cached private roadmaps when GitHub App access changes."""

import typing as typ

import pytest
import pytest_asyncio
import sqlalchemy as sa
from diagnostic_assertions import assert_warning_contract
from studio_support import studio_transport

from ishiban.roadmap_resolution import RoadmapKey, RoadmapRevision, RoadmapSource
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_lody import replace_workspace_repositories
from ishiban.storage.remote_cache_roadmaps import SharedPublications
from ishiban.studio_github import StudioGitHubSync
from ishiban.studio_lody_decoders import CachedWorkspaceRepoLink

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

_WS = "ws-1"
_API = "https://api.github.com"
_NOW = "2026-12-11T21:00:00Z"
_REPOSITORIES = ("df12/public", "df12/secret", "leynos/secret")
_REVISIONS = (RoadmapRevision.HEAD, RoadmapRevision.RELEASE)


def _rows(*repositories: str) -> set[str]:
    """Name the stored rows for both revisions, for example ``a/b@release``.

    Returns
    -------
    set of str
        Two row names for each repository.
    """
    return {name + suffix for name in repositories for suffix in ("", "@release")}


@pytest_asyncio.fixture
async def seeded(tmp_path: pathlib.Path) -> cabc.AsyncIterator[RemoteCacheStore]:
    """Cache two revisions of each linked public and private roadmap.

    Yields
    ------
    RemoteCacheStore
        A cache bound to the first GitHub App.
    """
    cache = RemoteCacheStore(tmp_path / "cache")
    await cache.initialize()
    await cache.ensure_github_app_id(6169224, _API)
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
        for revision in _REVISIONS:
            await SharedPublications(cache, _NOW, revision).save(
                key, RoadmapSource("docs/roadmap.md", "abc", f"# {name}")
            )
    yield cache
    await cache.close()


async def _cached(cache: RemoteCacheStore) -> set[str]:
    """Return the rows that still have roadmap text.

    Returns
    -------
    set of str
        Repository names, with a suffix for a revision.
    """
    async with cache.engine.connect() as conn:
        rows = await conn.scalars(sa.text("SELECT repository FROM roadmap_exports"))
        return set(rows)


@pytest.mark.asyncio
async def test_app_change_purges_every_roadmap(
    seeded: RemoteCacheStore, caplog: pytest.LogCaptureFixture
) -> None:
    """Another App may not have access to text that the first App read."""
    assert await seeded.ensure_github_app_id(7777777, _API), "The App has changed."
    assert await _cached(seeded) == set(), (
        "No text may outlive the App and host that supplied it."
    )
    message = "Remote cache purged reason=identity rows=6"
    assert_warning_contract(
        caplog, [("ishiban.storage.remote_cache", message)], secrets=_REPOSITORIES
    )


@pytest.mark.asyncio
async def test_unchanged_app_keeps_every_roadmap(seeded: RemoteCacheStore) -> None:
    """A restart with the same App must not discard reusable exports."""
    assert not await seeded.ensure_github_app_id(6169224, _API), "The App is unchanged."
    assert await _cached(seeded) == _rows(*_REPOSITORIES), "Keep every export."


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
    assert await _cached(seeded) == _rows("df12/public", "leynos/secret"), (
        "Purge the uninstalled owner's private text and nothing else."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["not_installed", "suspended"])
async def test_text_read_before_a_revocation_is_not_restored(
    seeded: RemoteCacheStore, caplog: pytest.LogCaptureFixture, status: str
) -> None:
    """A read that outlasts its access must not undo the purge."""
    async with seeded.engine.begin() as conn:
        await conn.execute(sa.text("DELETE FROM roadmap_exports"))
        await conn.execute(
            sa.text(
                "UPDATE github_repositories SET access_status = :status "
                "WHERE repository = 'df12/secret'"
            ),
            {"status": status},
        )
    source = RoadmapSource("docs/roadmap.md", "abc", "# Late")
    saved = {
        (name, revision): await SharedPublications(seeded, _NOW, revision).save(
            RoadmapKey(name, "1" * 40, "a" * 64), source
        )
        for name in ("df12/secret", "leynos/secret", "never/linked")
        for revision in _REVISIONS
    }
    assert {name for (name, _), is_saved in saved.items() if is_saved} == {
        "leynos/secret"
    }, "Report whether each repository was still readable."
    assert await _cached(seeded) == _rows("leynos/secret"), "Store only readable text."
    refused = (
        "ishiban.storage.remote_cache_roadmaps",
        "Roadmap export not saved reason=access",
    )
    assert_warning_contract(
        caplog, [refused] * 4, secrets=[*_REPOSITORIES, "never/linked", "# Late"]
    )
