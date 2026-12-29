"""Recover malformed cached roadmap document listings without hiding exports."""

import contextlib
import json
import sqlite3
import typing as typ
from unittest import mock

import pytest
import sqlalchemy as sa

from ishiban import roadmap_resolution as resolution
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_roadmaps import SharedPublications
from tests import studio_roadmap_support as support

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.studio_roadmap import RoadmapRead, RoadmapRefresher


_CHECKED_AT = "2026-12-29T12:00:00Z"
_KEY = resolution.RoadmapKey("a/b", support.FIRST_COMMIT, "a" * 64)


@contextlib.asynccontextmanager
async def _malformed_cache(
    directory: pathlib.Path,
) -> cabc.AsyncIterator[
    tuple[RemoteCacheStore, RoadmapRefresher, support.ScriptedExporter]
]:
    """Build a cached roadmap and corrupt its optional listing JSON.

    Yields
    ------
    tuple
        Cache, reader and exporter for the malformed row.
    """
    cache = RemoteCacheStore(directory / "cache")
    await cache.initialize()
    exporter = support.ScriptedExporter()
    reader = support.roadmap_refresher(cache, exporter)
    try:
        await support.link_repository(cache)
        initial = await support.read_roadmap(
            reader,
            support.scripted_github(
                support.head_frame(),
                support.roadmap_frame("# Cached roadmap"),
                support.directory_frame("guide.md"),
            ),
        )
        assert initial.document["documents"] == ["docs/guide.md"], "Seed a listing."
        async with cache.engine.begin() as connection:
            await connection.execute(
                sa.text(
                    "UPDATE roadmap_exports SET documents_json=:documents "
                    "WHERE repository='a/b'"
                ),
                {"documents": '["private-guide"'},
            )
        yield cache, reader, exporter
    finally:
        await cache.close()


async def _observe_malformed_cache(
    cache: RemoteCacheStore, reader: RoadmapRefresher
) -> tuple[
    resolution.CachedRoadmap | None, resolution.CachedRoadmap | None, RoadmapRead, bool
]:
    """Read the damaged hit and an absent key while a witness tracks writes.

    Returns
    -------
    tuple
        Hit, miss, browser result and whether both queries left the file unchanged.
    """
    database = cache.engine.url.database
    assert database is not None, "The cache uses a persistent SQLite file."
    with contextlib.closing(sqlite3.connect(database)) as witness:
        before = witness.execute("PRAGMA data_version").fetchone()
        hit = await SharedPublications(cache, _CHECKED_AT).lookup(_KEY)
        miss = await SharedPublications(cache, _CHECKED_AT).lookup(
            resolution.RoadmapKey("a/b", "b" * 40, _KEY.exporter_sha256)
        )
        recent = await reader.cached.recent("a/b", resolution.RoadmapRevision.HEAD)
        after = witness.execute("PRAGMA data_version").fetchone()
    assert recent is not None, "Return a roadmap result for the valid cache row."
    return hit, miss, recent, before == after


@pytest.mark.asyncio
async def test_malformed_listing_stays_readable_without_query_writes(
    tmp_path: pathlib.Path,
) -> None:
    """An undecodable listing is retryable while the roadmap remains a cache hit."""
    async with _malformed_cache(tmp_path) as (cache, reader, _):
        hit, miss, recent, stayed_read_only = await _observe_malformed_cache(
            cache, reader
        )
    assert hit is not None, "Keep the cached roadmap hit."
    assert hit.source is not None, "Keep the roadmap source."
    assert hit.source.documents is resolution.ListingState.NOT_LISTED, (
        "Retry bad listings."
    )
    assert miss is None, "A missing cache key remains a miss."
    assert recent.status == "found", "Serve the valid roadmap text."
    assert recent.document["markdown"] == "# Cached roadmap", "Keep its export."
    assert recent.document["documents"] is None, "Do not claim a listing succeeded."
    assert stayed_read_only, "A query must not repair or rewrite the cache."


@pytest.mark.asyncio
async def test_malformed_listing_is_retried_and_saved_on_refresh(
    tmp_path: pathlib.Path,
) -> None:
    """Re-list the same commit and replace only its malformed document listing."""
    async with _malformed_cache(tmp_path) as (cache, reader, exporter):
        retry = support.scripted_github(
            support.head_frame(), support.directory_frame("recovered.json")
        )
        refreshed = await support.read_roadmap(reader, retry, refresh=True)
        async with cache.engine.connect() as connection:
            documents = await connection.scalar(
                sa.text(
                    "SELECT documents_json FROM roadmap_exports WHERE repository='a/b'"
                )
            )
    assert refreshed.document["documents"] == ["docs/recovered.json"], (
        "Refresh the listing for the same cached commit."
    )
    assert support.requested_expressions(retry) == [f"{support.FIRST_COMMIT}:docs"], (
        "Reuse roadmap text and export while retrying only discovery."
    )
    assert exporter.exported == ["# Cached roadmap"], "Do not rerun mapsplice."
    assert isinstance(documents, str), "Store a serialized recovered listing."
    assert json.loads(documents) == ["recovered.json"], "Store the recovered listing."


@pytest.mark.asyncio
async def test_a_saved_empty_listing_stays_distinct_from_not_listed(
    tmp_path: pathlib.Path,
) -> None:
    """A confirmed empty tuple remains listed and does not trigger discovery."""
    cache = RemoteCacheStore(tmp_path / "cache")
    await cache.initialize()
    try:
        await support.link_repository(cache)
        publications = SharedPublications(cache, _CHECKED_AT)
        source = resolution.RoadmapSource(
            "docs/roadmap.md", "blob", "# Empty docs", documents=()
        )
        assert await publications.save(_KEY, source), "Store the completed listing."
        cached = await publications.lookup(_KEY)
        reader = support.roadmap_refresher(cache)
        github = support.scripted_github(support.head_frame())
        with mock.patch("ishiban.studio_config.list_documents") as discover:
            refreshed = await support.read_roadmap(reader, github, refresh=True)
        discover.assert_not_called()
    finally:
        await cache.close()
    assert cached is not None, "Keep the stored roadmap hit."
    assert cached.source is not None, "Keep the stored source."
    assert cached.source.documents == (), "Preserve a successful empty listing."
    assert refreshed.document["documents"] == [], "Return the confirmed empty list."
    assert support.requested_expressions(github) == [], (
        "Do not fetch the directory again."
    )
