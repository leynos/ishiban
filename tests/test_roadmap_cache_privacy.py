"""Purge cached private roadmaps when GitHub App access changes."""

import contextlib
import typing as typ
from unittest import mock

import pytest
import pytest_asyncio
import sqlalchemy as sa
from diagnostic_assertions import assert_warning_contract
from studio_support import studio_transport

from ishiban.roadmap_resolution import (
    CachedRoadmap,
    RoadmapKey,
    RoadmapRevision,
    RoadmapSource,
)
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_lody import replace_workspace_repositories
from ishiban.storage.remote_cache_privacy import RoadmapAccess
from ishiban.storage.remote_cache_roadmaps import SharedPublications
from ishiban.studio_github import StudioGitHubSync
from ishiban.studio_lody_decoders import CachedWorkspaceRepoLink
from tests import studio_roadmap_support as support

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.studio_roadmap_results import RoadmapRead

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
                key, RoadmapSource("docs/roadmap.md", "abc", f"# {name}", documents=())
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


async def _sync_access(cache: RemoteCacheStore, *, installed: bool) -> None:
    """Reconcile the private leynos repository through a real installation sync."""
    transport = studio_transport(installed=installed)
    try:
        result = await StudioGitHubSync(cache, transport).sync_installations(_WS)
        assert result.freshness == "refreshed", "The inventory must be authoritative."
    finally:
        await transport.close()


@pytest.mark.asyncio
async def test_restored_access_requires_a_fresh_roadmap(
    seeded: RemoteCacheStore,
) -> None:
    """Reinstating the App must not revive a private copy from an earlier grant."""
    name = "leynos/secret"
    reader = support.roadmap_refresher(seeded, workspace=_WS)
    github = support.scripted_github(
        support.head_frame(name=name),
        support.release_frame("v1", support.SECOND_COMMIT, name=name),
        support.roadmap_frame("# Private release", name=name),
        support.head_frame(support.SECOND_COMMIT, name=name),
        support.roadmap_frame("# New", name=name),
        support.directory_frame(repository=name),
    )
    for revision in _REVISIONS:
        await reader.refresh(github, name, is_forced=False, revision=revision)
    assert await reader.cached.recent(name, RoadmapRevision.HEAD) is not None, (
        "Warm HEAD."
    )
    # Release tags can move, so only the stored row witnesses a warm release.
    assert _rows(name) <= await _cached(seeded), "Persist both private copies."
    await _sync_access(seeded, installed=False)
    await _sync_access(seeded, installed=True)
    for revision in _REVISIONS:
        assert await reader.cached.recent(name, revision) is None, (
            "Retire the previous grant."
        )
    assert _rows(name).isdisjoint(await _cached(seeded)), "Purge both revisions."
    current = await reader.refresh(
        github, name, is_forced=False, revision=RoadmapRevision.HEAD
    )
    assert current.document["markdown"] == "# New", "Read the new grant's text."


@pytest.mark.asyncio
@pytest.mark.parametrize("revision", _REVISIONS)
@pytest.mark.parametrize("is_hit", [True, False], ids=["lookup", "download"])
async def test_read_cannot_outlive_its_access(
    seeded: RemoteCacheStore, revision: RoadmapRevision, *, is_hit: bool
) -> None:
    """Revoke and restore access after the selected text has already been read."""
    name = "leynos/secret"
    reader = support.roadmap_refresher(seeded, workspace=_WS)
    commit = support.FIRST_COMMIT if is_hit else support.SECOND_COMMIT
    github = support.scripted_github(
        support.release_frame("v1", commit, name=name)
        if revision == RoadmapRevision.RELEASE
        else support.head_frame(commit, name=name),
        support.roadmap_frame("# Old", name=name),
        support.directory_frame(repository=name),
    )
    lookup = SharedPublications.lookup

    async def interrupted(
        publications: SharedPublications, key: RoadmapKey
    ) -> CachedRoadmap | None:
        """Change access between SQLite lookup and publication.

        Returns
        -------
        CachedRoadmap or None
            The old grant's lookup result.
        """
        previous = await lookup(publications, key)
        await _sync_access(seeded, installed=False)
        await _sync_access(seeded, installed=True)
        return previous

    with mock.patch.object(SharedPublications, "lookup", interrupted):
        result = await reader.refresh(github, name, is_forced=True, revision=revision)
    assert _rows(name).isdisjoint(await _cached(seeded)), "Do not republish."
    assert await reader.cached.recent(name, revision) is None, (
        "Retire every copy from the old grant."
    )
    assert result.status == "unavailable", "Do not deliver the old response."


@pytest.mark.asyncio
async def test_purge_excludes_reads_during_the_transaction(
    seeded: RemoteCacheStore,
) -> None:
    """A lookup begun before commit could still see the previous snapshot."""
    reader = support.roadmap_refresher(seeded, workspace=_WS)
    github = support.scripted_github(support.head_frame(name="leynos/secret"))
    async with contextlib.AsyncExitStack() as stack:
        seeded.roadmap_access.purging(stack, "leynos/secret")
        result = await reader.refresh(
            github, "leynos/secret", is_forced=False, revision=RoadmapRevision.HEAD
        )
    assert result.status == "unavailable", "Reject a read across the purge."
    github.execute_graphql.assert_not_called()
    retried = await reader.refresh(
        github, "leynos/secret", is_forced=False, revision=RoadmapRevision.HEAD
    )
    assert retried.status == "found", "A rolled-back purge permits a fresh read."


def test_retire_only_clears_the_target_repository() -> None:
    """A private revocation leaves unrelated reads in service."""
    access = RoadmapAccess()
    private = access.begin_roadmap_read("df12/secret")
    public = access.begin_roadmap_read("df12/public")
    access.retire("df12/secret")
    assert private.is_revoked, "Revoke the private read immediately."
    assert not public.is_revoked, "Keep unrelated reads."
    access.retire()
    assert public.is_revoked, "An App change clears every repository."


@pytest.mark.asyncio
async def test_read_during_disposal_cannot_restore_the_old_snapshot(
    seeded: RemoteCacheStore,
) -> None:
    """A read can resume after access checks while the old engine is closing."""
    name = "leynos/secret"
    reader = support.roadmap_refresher(seeded, workspace=_WS)
    github = support.scripted_github(support.head_frame(name=name))
    close = seeded.close
    replies: list[RoadmapRead] = []

    async def interrupted_close() -> None:
        """Run the pending request before disposal returns control to discard."""
        replies.append(
            await reader.refresh(
                github, name, is_forced=False, revision=RoadmapRevision.HEAD
            )
        )
        await close()

    with mock.patch.object(seeded, "close", interrupted_close):
        await seeded.discard()
    await seeded.initialize()
    assert replies[0].status == "unavailable", "Do not expose the old snapshot."
    assert await reader.cached.recent(name, RoadmapRevision.HEAD) is None, (
        "Recovery must not reuse the old text."
    )
    await support.link_repository(seeded, name)
    fresh = support.scripted_github(
        support.head_frame(support.SECOND_COMMIT, name=name),
        support.roadmap_frame("# New", name=name),
        support.directory_frame(repository=name),
    )
    result = await reader.refresh(
        fresh, name, is_forced=False, revision=RoadmapRevision.HEAD
    )
    assert result.document["markdown"] == "# New", "Read from the rebuilt cache."


@pytest.mark.asyncio
async def test_reset_retires_an_inflight_lookup(seeded: RemoteCacheStore) -> None:
    """A lookup that already read the row cannot publish after replacement."""
    name = "leynos/secret"
    reader = support.roadmap_refresher(seeded, workspace=_WS)
    github = support.scripted_github(support.head_frame(name=name))
    lookup = SharedPublications.lookup

    async def reset_after_lookup(
        publications: SharedPublications, key: RoadmapKey
    ) -> CachedRoadmap | None:
        """Replace the engine before handing the lookup result to the worker.

        Returns
        -------
        CachedRoadmap or None
            The snapshot held by the interrupted read.
        """
        previous = await lookup(publications, key)
        await seeded.discard()
        await seeded.initialize()
        return previous

    with mock.patch.object(SharedPublications, "lookup", reset_after_lookup):
        result = await reader.refresh(
            github, name, is_forced=False, revision=RoadmapRevision.HEAD
        )
    assert result.status == "unavailable", "An older engine cannot supply a reply."
    assert await reader.cached.recent(name, RoadmapRevision.HEAD) is None, (
        "Do not retain the discarded snapshot."
    )


@pytest.mark.asyncio
async def test_cache_limits_distinct_exports(seeded: RemoteCacheStore) -> None:
    """Protect the newest write even when timestamps tie."""
    publications = SharedPublications(seeded, _NOW)
    names = [f"df12/repo-{index}" for index in range(65)]
    await replace_workspace_repositories(
        seeded,
        _WS,
        [
            CachedWorkspaceRepoLink(name, index, is_private=False)
            for index, name in enumerate(names, start=10)
        ],
        _NOW,
    )
    for name in names:
        key = RoadmapKey(name, "1" * 40, "a" * 64)
        assert await publications.save(key, None), "Store the confirmed absence."
    cached = await _cached(seeded)
    assert len(cached) == 64, "Cap the shared cache across repositories."
    assert cached == set(names[1:]), "Use insertion order to break timestamp ties."
