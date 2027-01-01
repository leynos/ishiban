"""Check roadmap reads: partial GitHub responses and commit-keyed export reuse."""

import contextlib
import typing as typ
from unittest import mock

import pytest
import pytest_asyncio
from sqlalchemy import exc as sa_exc

from ishiban.roadmap_resolution import RoadmapRevision
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_lody import replace_workspace_repositories
from ishiban.studio_lody_decoders import CachedWorkspaceRepoLink
from tests.studio_roadmap_support import (
    FIRST_COMMIT,
    SECOND_COMMIT,
    ScriptedExporter,
    directory_frame,
    head_frame,
    link_repository,
    read_roadmap,
    release_frame,
    requested_expressions,
    roadmap_frame,
    roadmap_refresher,
    scripted_github,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from ishiban.studio_roadmap import RoadmapRefresher

_API = "https://api.github.com"


@pytest_asyncio.fixture
async def store(tmp_path: Path) -> cabc.AsyncIterator[RemoteCacheStore]:
    """Provide an initialized disposable cache shared by restarted readers.

    Yields
    ------
    RemoteCacheStore
        A cache rooted in the test directory, closed on teardown.
    """
    cache = RemoteCacheStore(tmp_path)
    async with contextlib.AsyncExitStack() as stack:
        stack.push_async_callback(cache.close)
        await cache.initialize()
        await link_repository(cache)
        yield cache


@pytest.fixture
def roadmap_reader(store: RemoteCacheStore) -> RoadmapRefresher:
    """Provide a worker-local roadmap reader for independent source cases.

    Returns
    -------
    RoadmapRefresher
        A reader over the empty cache with a scripted exporter.
    """
    return roadmap_refresher(store)


@pytest.mark.asyncio
async def test_retry_directory_without_rebuilding_export(
    store: RemoteCacheStore,
) -> None:
    """A malformed listing leaves the roadmap usable and retries on refresh."""
    exporter = ScriptedExporter()
    reader = roadmap_refresher(store, exporter)
    github = scripted_github(
        head_frame(),
        roadmap_frame("# Tasks"),
        head_frame(),
        head_frame(),
        directory_frame("guide.md"),
    )
    first = await read_roadmap(reader, github)
    assert first.document["documents"] is None, "Distinguish failure from no files."
    assert first.document["markdown"] == "# Tasks", "The roadmap remains readable."
    recovered = await read_roadmap(reader, github, refresh=True)
    assert recovered.document["documents"] == ["docs/guide.md"], "Retry the tree."
    assert exporter.exported == ["# Tasks"], "Reuse the successful export."


@pytest.mark.asyncio
async def test_root_roadmap_fallback_and_explicit_refresh(
    roadmap_reader: RoadmapRefresher,
) -> None:
    """A root roadmap is used after docs is absent and refresh checks the commit."""
    github = scripted_github(
        head_frame(),
        roadmap_frame(None),
        roadmap_frame("# Root"),
        directory_frame(),
        head_frame(SECOND_COMMIT),
        roadmap_frame("# Updated docs"),
        directory_frame(),
    )
    first = await read_roadmap(roadmap_reader, github)
    cached = await read_roadmap(roadmap_reader, github)
    refreshed = await read_roadmap(roadmap_reader, github, refresh=True)
    assert first.status == cached.status == refreshed.status == "found", (
        "Valid fallback and refresh results must be successful."
    )
    assert (first.document["path"], first.document["markdown"]) == (
        "roadmap.md",
        "# Root",
    ), "The root file must be selected when docs is absent."
    assert cached.document["freshness"] == "cached", (
        "The second read must reuse the document."
    )
    assert refreshed.document["markdown"] == "# Updated docs", (
        "Refresh must read the text at the new commit."
    )
    assert github.execute_graphql.call_count == 7, (
        "Only the explicit refresh makes further calls."
    )


@pytest.mark.asyncio
async def test_missing_and_unavailable_roadmaps_have_distinct_status(
    roadmap_reader: RoadmapRefresher,
) -> None:
    """Absent paths return 404 while a failed GitHub read returns 503."""
    missing = scripted_github(head_frame(), roadmap_frame(None), roadmap_frame(None))
    unavailable = mock.AsyncMock(
        execute_graphql=mock.AsyncMock(side_effect=TimeoutError("GitHub timed out"))
    )
    absent = await read_roadmap(roadmap_reader, missing)
    failed = await read_roadmap(roadmap_reader, unavailable, refresh=True)
    assert absent.status == "missing", "A repository with no roadmap has no document."
    assert failed.status == "unavailable", (
        "A transport failure must remain distinguishable."
    )
    assert absent.document == failed.document == {}, (
        "Neither failure may carry stale roadmap text."
    )


@pytest.mark.asyncio
async def test_empty_repository_is_missing(roadmap_reader: RoadmapRefresher) -> None:
    """A repository with no commits answers 404 without requesting text."""
    github = scripted_github(head_frame(None))
    response = await read_roadmap(roadmap_reader, github)
    assert response.status == "missing", "An empty repository has no roadmap."
    assert github.execute_graphql.call_count == 1, "No blob may be requested."


@pytest.mark.asyncio
async def test_unchanged_commit_and_binary_reuse_export_after_restart(
    store: RemoteCacheStore,
) -> None:
    """A new worker checks only the commit when nothing has changed."""
    exporter = ScriptedExporter()
    first = scripted_github(head_frame(), roadmap_frame("# Docs"), directory_frame())
    await read_roadmap(roadmap_refresher(store, exporter), first)
    second = scripted_github(head_frame())
    reused = await read_roadmap(
        roadmap_refresher(store, exporter), second, refresh=True
    )
    assert reused.status == "found", "A stored export must be served."
    assert reused.document["freshness"] == "revalidated", (
        "A commit check that finds no change revalidates the stored export."
    )
    assert reused.document["markdown"] == "# Docs", "The stored text is served."
    assert second.execute_graphql.call_count == 1, "Only the commit is checked."
    assert exporter.exported == ["# Docs"], "The roadmap is exported once."


@pytest.mark.asyncio
async def test_new_commit_fetches_text_at_that_commit(store: RemoteCacheStore) -> None:
    """A moved default branch rebuilds from the commit that was checked."""
    exporter = ScriptedExporter()
    reader = roadmap_refresher(store, exporter)
    github = scripted_github(
        head_frame(FIRST_COMMIT),
        roadmap_frame("# One"),
        directory_frame("a.md"),
        head_frame(SECOND_COMMIT),
        roadmap_frame("# Two"),
        directory_frame("b.html"),
    )
    await read_roadmap(reader, github)
    moved = await read_roadmap(reader, github, refresh=True)
    assert moved.document["freshness"] == "refreshed", "A new commit is rebuilt."
    assert requested_expressions(github) == [
        f"{commit}:{path}"
        for commit in (FIRST_COMMIT, SECOND_COMMIT)
        for path in ("docs/roadmap.md", "docs")
    ], "Text must come from the commit named in the cache key."
    assert exporter.exported == ["# One", "# Two"], "Each commit is exported."


@pytest.mark.asyncio
async def test_new_binary_reexports_the_same_commit(store: RemoteCacheStore) -> None:
    """Replacing mapsplice invalidates exports made by the old binary."""
    exporter = ScriptedExporter("a" * 64)
    reader = roadmap_refresher(store, exporter)
    github = scripted_github(
        head_frame(),
        roadmap_frame("# Docs"),
        directory_frame(),
        head_frame(),
        roadmap_frame("# Docs"),
        directory_frame(),
    )
    await read_roadmap(reader, github)
    exporter.digest = "b" * 64
    rebuilt = await read_roadmap(reader, github, refresh=True)
    export = typ.cast("dict[str, object]", rebuilt.document["export"])
    assert export["built_by"] == "b" * 64, "The new binary's export is served."
    assert len(exporter.exported) == 2, "The same commit is exported again."


@pytest.mark.asyncio
async def test_transient_export_failure_is_not_stored(store: RemoteCacheStore) -> None:
    """A timed-out export is retried by the next read with the same key."""
    exporter = ScriptedExporter()
    exporter.is_transient = True
    reader = roadmap_refresher(store, exporter)
    github = scripted_github(
        head_frame(),
        roadmap_frame("# Docs"),
        directory_frame(),
        head_frame(),
        roadmap_frame("# Docs"),
        directory_frame(),
    )
    failed = await read_roadmap(reader, github)
    exporter.is_transient = False
    retried = await read_roadmap(reader, github, refresh=False)
    assert failed.document["export"] is None, "The Markdown fallback is still served."
    assert retried.document["freshness"] == "refreshed", "The export is retried."
    assert retried.document["export"] is not None, "The retry stores the export."


@pytest.mark.asyncio
async def test_storage_failure_returns_503(store: RemoteCacheStore) -> None:
    """A SQLAlchemy error from the roadmap cache returns HTTP 503."""
    reader = roadmap_refresher(store)
    github = scripted_github(head_frame(), roadmap_frame("# Docs"))
    with mock.patch(
        "ishiban.storage.remote_cache_roadmaps.SharedPublications.lookup",
        side_effect=sa_exc.OperationalError("SELECT 1", {}, Exception("disk I/O")),
    ):
        response = await read_roadmap(reader, github)
    assert response.status == "unavailable", (
        "Storage failures must degrade to 503 rather than an unhandled 500."
    )


@pytest.mark.asyncio
async def test_missing_roadmap_is_remembered_for_the_commit(
    store: RemoteCacheStore,
) -> None:
    """A commit without a roadmap is not searched again by a later read."""
    reader = roadmap_refresher(store)
    github = scripted_github(
        head_frame(), roadmap_frame(None), roadmap_frame(None), head_frame()
    )
    first = await read_roadmap(reader, github)
    second = await read_roadmap(reader, github)
    assert first.status == second.status == "missing", "Both reads are missing."
    assert github.execute_graphql.call_count == 3, (
        "The second read reuses the recently confirmed absence."
    )


@pytest.mark.asyncio
async def test_revision_caches_and_pinned_sources(
    roadmap_reader: RoadmapRefresher,
) -> None:
    """A release and main can point at different commits in the same repository."""
    github = scripted_github(
        head_frame(),
        roadmap_frame("main"),
        release_frame("v1.0", SECOND_COMMIT),
        roadmap_frame("stable"),
    )
    main = await roadmap_reader.refresh(
        github, "a/b", is_forced=False, revision=RoadmapRevision.MAIN
    )
    tagged = await roadmap_reader.refresh(
        github, "a/b", is_forced=False, revision=RoadmapRevision.RELEASE
    )
    await roadmap_reader.collect(
        scripted_github(
            head_frame(SECOND_COMMIT), roadmap_frame("default"), directory_frame()
        ),
        "a/b",
    )
    again = await roadmap_reader.refresh(
        github, "a/b", is_forced=False, revision=RoadmapRevision.MAIN
    )
    assert main.document["commitOid"] == FIRST_COMMIT, "Main must identify its commit."
    assert tagged.document["refName"] == "v1.0", "Show the resolved release tag."
    assert tagged.document["markdown"] == "stable", "Use the release roadmap."
    assert again.document["markdown"] == "main", "The release must not replace main."
    assert requested_expressions(github) == [
        f"{FIRST_COMMIT}:docs/roadmap.md",
        f"{SECOND_COMMIT}:docs/roadmap.md",
    ], "Both blob reads must use immutable commits."
    queries = [call.args[1] for call in github.execute_graphql.call_args_list]
    assert 'object(expression:"refs/heads/main")' in queries[0], (
        "The main revision must resolve that branch, not the default one."
    )
    assert "object:latestRelease" in queries[2], (
        "The release revision must resolve GitHub's latest release."
    )


@pytest.mark.asyncio
async def test_absent_release_after_a_head_read_is_missing(
    roadmap_reader: RoadmapRefresher,
) -> None:
    """The copy read from HEAD must not answer for a release that does not exist."""
    github = scripted_github(
        head_frame(), roadmap_frame("main"), directory_frame(), head_frame(None)
    )
    await read_roadmap(roadmap_reader, github)
    missing = await roadmap_reader.refresh(
        github, "a/b", is_forced=False, revision=RoadmapRevision.RELEASE
    )
    assert missing.status == "missing", (
        "A release cannot fall back to the default branch."
    )


@pytest.mark.asyncio
async def test_collector_replaces_a_warm_api_document(store: RemoteCacheStore) -> None:
    """An API instance must observe a second writer without a network lookup."""
    exporter = ScriptedExporter()
    worker = roadmap_refresher(store, exporter)
    api = roadmap_refresher(store, exporter)
    github = scripted_github(
        head_frame(),
        roadmap_frame("# One"),
        directory_frame("a.md"),
        head_frame(SECOND_COMMIT),
        roadmap_frame("# Two"),
        directory_frame("b.html"),
    )
    await read_roadmap(worker, github, refresh=True)
    first = await read_roadmap(api, github)
    assert first.document["markdown"] == "# One", "Use the prewarmed row."
    await read_roadmap(worker, github, refresh=True)
    second = await read_roadmap(api, github)
    assert first.document["documents"] == ["docs/a.md"], "Use the original files."
    assert second.document["documents"] == ["docs/b.html"], "Refresh the listing."
    assert second.document["markdown"] == "# Two", "Read through the shared cache."
    assert github.execute_graphql.call_count == 6, "Only the collector contacts GitHub."


@pytest.mark.asyncio
async def test_changing_app_discards_warm_roadmaps(store: RemoteCacheStore) -> None:
    """A new installation must fetch its own copy even inside the reuse window."""
    await store.ensure_github_app_id(1, _API)
    await replace_workspace_repositories(
        store,
        "w",
        [CachedWorkspaceRepoLink("a/b", 1, is_private=True)],
        "2026-12-15T10:00:00Z",
    )
    worker = roadmap_refresher(store)
    github = scripted_github(
        head_frame(),
        roadmap_frame("# Private"),
        directory_frame(),
        head_frame(),
        roadmap_frame(None),
        roadmap_frame(None),
    )
    await read_roadmap(worker, github)
    await store.ensure_github_app_id(2, _API)
    result = await read_roadmap(worker, github)
    assert result.status == "missing", (
        "The replacement app must not reuse private text."
    )


@pytest.mark.asyncio
async def test_empty_head_retires_prior_publication(store: RemoteCacheStore) -> None:
    """An empty repository cannot leave its previous Markdown on the page."""
    reader = roadmap_refresher(store)
    github = scripted_github(
        head_frame(),
        roadmap_frame("# Previous"),
        directory_frame(),
        head_frame(None),
        head_frame(None),
    )
    await read_roadmap(reader, github)
    await read_roadmap(reader, github, refresh=True)
    page = await read_roadmap(reader, github)
    assert page.status == "missing", "Retire the shared copy on a verified empty head."
