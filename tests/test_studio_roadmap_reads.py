"""Check shared roadmap reuse, failure labels and injected dependencies."""

import asyncio
import contextlib
import sqlite3
import typing as typ
from unittest import mock

import pytest
import pytest_asyncio
import sqlalchemy as sa
from diagnostic_assertions import assert_warning_contract
from falcon import asgi, testing
from sqlalchemy import exc as sa_exc
from studio_support import studio_transport

from ishiban.github_app_config import GitHubRateLimitError
from ishiban.github_app_transport import GitHubAppTransport
from ishiban.roadmap_resolution import RoadmapKey, RoadmapRevision, RoadmapSource
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_repositories import read_cached_repositories
from ishiban.storage.remote_cache_roadmaps import SharedPublications
from ishiban.studio_api import mount_studio
from ishiban.studio_config import StudioServiceConfig
from ishiban.studio_responses import ReadableRepositories
from ishiban.studio_roadmap import RoadmapRead, RoadmapRefresher
from ishiban.studio_service import StudioService
from tests import studio_roadmap_support as support

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.studio_lody import StudioLodyReader

_PRIVATE = "roadmap-body-sentinel"


def _docs(
    markdown: str = "# Docs", commit: str = support.FIRST_COMMIT
) -> mock.AsyncMock:
    """Script one commit check, one roadmap download and one listing.

    Returns
    -------
    mock.AsyncMock
        A transport that can serve exactly one refresh.
    """
    return support.scripted_github(
        support.head_frame(commit),
        support.roadmap_frame(markdown),
        support.directory_frame(),
    )


@pytest_asyncio.fixture
async def store(tmp_path: pathlib.Path) -> cabc.AsyncIterator[RemoteCacheStore]:
    """Provide an initialized disposable cache.

    Yields
    ------
    RemoteCacheStore
        A cache rooted in the test directory, closed on teardown.
    """
    cache = RemoteCacheStore(tmp_path / "cache")
    await cache.initialize()
    await support.link_repository(cache)
    async with contextlib.AsyncExitStack() as stack:
        stack.push_async_callback(cache.close)
        yield cache


@pytest_asyncio.fixture
async def timed(store: RemoteCacheStore) -> tuple[RoadmapRefresher, mock.Mock]:
    """Read a roadmap at ten o'clock and lend the clock to the test.

    Returns
    -------
    tuple[RoadmapRefresher, Mock]
        A reader with one stored document, and its settable clock.
    """
    clock = mock.Mock(return_value="2026-12-15T10:00:00.0Z")
    reader = support.roadmap_refresher(store, clock=clock)
    await support.read_roadmap(reader, _docs())
    return reader, clock


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("now", "is_recent"),
    [
        ("2026-12-15T10:14:59.9Z", True),
        ("2026-12-15T10:15:00.0Z", False),
        ("2026-12-15T09:59:59.0Z", False),
    ],
    ids=["last-second", "expired", "clock-moved-back"],
)
async def test_shared_copy_expires_after_fifteen_minutes(
    timed: tuple[RoadmapRefresher, mock.Mock], now: str, *, is_recent: bool
) -> None:
    """The injected clock alone decides when a commit check is due again."""
    reader, clock = timed
    clock.return_value = now
    recent = await reader.cached.recent("a/b")
    assert (recent is not None) is is_recent, "Reuse a check for fifteen minutes."
    if recent is not None:
        assert recent.document["freshness"] == "cached", "Name the shared copy."


@pytest.mark.asyncio
async def test_a_recent_answer_writes_nothing(
    timed: tuple[RoadmapRefresher, mock.Mock], store: RemoteCacheStore
) -> None:
    """Reading the shared copy commits nothing to the cache file."""
    reader, _ = timed
    path = store.engine.url.database
    assert path is not None, "The cache is a file."
    with contextlib.closing(sqlite3.connect(path)) as witness:
        # SQLite changes this number when another connection commits.
        before = witness.execute("PRAGMA data_version").fetchone()
        with mock.patch(
            "ishiban.github_app_transport.GitHubAppTransport.execute_graphql",
            side_effect=AssertionError("A cached read contacted GitHub."),
        ) as query:
            assert await reader.cached.recent("a/b") is not None, "Answer from the cache."
            query.assert_not_called()
        after = witness.execute("PRAGMA data_version").fetchone()
        assert after == before, "A cached read must not commit."
        await support.link_repository(store, "c/d")
        changed = witness.execute("PRAGMA data_version").fetchone()
    assert changed != before, "The witness must notice a real write."


@pytest.mark.asyncio
async def test_unchanged_commit_restarts_the_reuse_period(
    timed: tuple[RoadmapRefresher, mock.Mock],
) -> None:
    """A check that finds the same commit spares the next fifteen minutes."""
    reader, clock = timed
    clock.return_value = "2026-12-15T10:20:00.0Z"
    unchanged = support.scripted_github(support.head_frame())
    again = await support.read_roadmap(reader, unchanged)
    assert again.document["freshness"] == "revalidated", "Reuse the stored export."
    clock.return_value = "2026-12-15T10:30:00.0Z"
    assert await reader.cached.recent("a/b") is not None, "Count from the latest check."


@pytest_asyncio.fixture
async def stocked(
    store: RemoteCacheStore,
) -> tuple[RoadmapRefresher, support.ScriptedExporter]:
    """Store one document and lend its exporter to the test.

    Returns
    -------
    tuple[RoadmapRefresher, ScriptedExporter]
        A reader with a recent copy, and the exporter that built it.
    """
    exporter = support.ScriptedExporter()
    reader = support.roadmap_refresher(store, exporter)
    await support.read_roadmap(reader, _docs())
    return reader, exporter


@pytest.mark.asyncio
async def test_cache_query_leaves_github_exporter_and_cache_alone(
    store: RemoteCacheStore,
    stocked: tuple[RoadmapRefresher, support.ScriptedExporter],
) -> None:
    """Neither a hit nor a miss may request, export or write anything."""
    reader, exporter = stocked
    rows = sa.text("SELECT * FROM roadmap_exports")
    async with store.engine.connect() as conn:
        before = (await conn.execute(rows)).all()
    exported = list(exporter.exported)
    with (
        mock.patch.object(GitHubAppTransport, "execute_graphql") as request,
        mock.patch.object(SharedPublications, "save") as save,
        mock.patch.object(SharedPublications, "forget") as forget,
    ):
        hit = await reader.cached.recent("a/b")
        miss = await reader.cached.recent("other/name")
    assert hit is not None, "Cover a hit."
    assert miss is None, "Cover a miss."
    assert not request.called, "A query never reaches GitHub."
    assert not save.called, "A query never stores an export."
    assert not forget.called, "A query never retires a row."
    assert exporter.exported == exported, "A query never runs the exporter."
    async with store.engine.connect() as conn:
        assert (await conn.execute(rows)).all() == before, "Rows are intact."


@pytest.mark.asyncio
async def test_replaced_exporter_is_not_answered_by_the_old_copy(
    stocked: tuple[RoadmapRefresher, support.ScriptedExporter],
) -> None:
    """A new mapsplice exports again, even within the reuse period."""
    reader, exporter = stocked
    exporter.digest = "b" * 64
    assert await reader.cached.recent("a/b") is None, "The copy names another binary."
    assert await reader.cached.recent("other/name") is None, "Report a miss."


@pytest.mark.asyncio
async def test_unreadable_cache_is_reported_without_a_github_read(
    store: RemoteCacheStore, caplog: pytest.LogCaptureFixture
) -> None:
    """A storage failure is an outage, not a missing roadmap."""
    github = _docs()
    error = sa_exc.OperationalError(_PRIVATE, {}, Exception(_PRIVATE))
    with mock.patch.object(SharedPublications, "recent", side_effect=error):
        result = await support.read_roadmap(support.roadmap_refresher(store), github)
    assert result.status == "unavailable", "Keep a failure distinct from absence."
    assert not github.execute_graphql.called, "The write would fail as well."
    message = "Studio roadmap read unavailable category=storage revision=head"
    assert_warning_contract(
        caplog, [("ishiban.studio_roadmap", message)], secrets=[_PRIVATE, "a/b"]
    )


@pytest.mark.asyncio
async def test_transient_refresh_retires_the_recent_copy(
    stocked: tuple[RoadmapRefresher, support.ScriptedExporter],
) -> None:
    """An older document must not return after a newer commit was served."""
    reader, exporter = stocked
    exporter.is_transient = True
    moved = _docs("# New", support.SECOND_COMMIT)
    newer = await support.read_roadmap(reader, moved, refresh=True)
    assert newer.document["markdown"] == "# New", "Serve the new text at once."
    assert await reader.cached.recent("a/b") is None, "Forget the superseded document."


@pytest.mark.asyncio
async def test_failed_blob_refresh_retires_the_recent_copy(
    store: RemoteCacheStore,
) -> None:
    """A timeout after a commit change cannot make the old text current again."""
    reader = Roadmaps("w", store, support.ScriptedExporter())
    await support.read_roadmap(reader, _docs())
    moved = support.head_frame(support.SECOND_COMMIT)
    replies = [moved, TimeoutError]
    github = mock.AsyncMock(execute_graphql=mock.AsyncMock(side_effect=replies))
    failed = await support.read_roadmap(reader, github, refresh=True)
    assert failed.status == "unavailable", "Report the failed download."
    retried = await support.read_roadmap(
        reader, _docs("# Updated", support.SECOND_COMMIT)
    )
    assert retried.document["markdown"] == "# Updated", "Retry the new commit."
    assert retried.document["freshness"] == "refreshed", "Replace the old copy."


@pytest.mark.asyncio
async def test_concurrent_cold_reads_share_one_refresh(
    store: RemoteCacheStore,
) -> None:
    """A second unforced read reuses the copy that the first one made."""
    reader = support.roadmap_refresher(store)
    commands = [
        reader.refresh(github, "a/b", is_forced=False) for github in (_docs(), _docs())
    ]
    first, second = await asyncio.gather(*commands)
    assert first.document["freshness"] == "refreshed", "The first read does the work."
    assert second.document["freshness"] == "cached", "The second read reuses it."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "category"),
    [
        (GitHubRateLimitError(_PRIVATE), "rate_limited"),
        (TimeoutError(_PRIVATE), "deadline"),
        (ValueError(_PRIVATE), "protocol"),
        (OSError(_PRIVATE), "os"),
        (sa_exc.OperationalError(_PRIVATE, {}, Exception(_PRIVATE)), "storage"),
    ],
)
async def test_each_failure_has_a_fixed_label(
    store: RemoteCacheStore,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    category: str,
) -> None:
    """Operators can tell the failures apart, and none discloses its detail."""
    github = mock.AsyncMock(execute_graphql=mock.AsyncMock(side_effect=error))
    result = await support.read_roadmap(support.roadmap_refresher(store), github)
    assert result.status == "unavailable", "Keep a failure distinct from absence."
    message = f"Studio roadmap read unavailable category={category} revision=head"
    assert_warning_contract(
        caplog, [("ishiban.studio_roadmap", message)], secrets=[_PRIVATE, "a/b"]
    )


@pytest.mark.asyncio
async def test_a_malformed_release_names_its_revision(
    store: RemoteCacheStore, caplog: pytest.LogCaptureFixture
) -> None:
    """A release without a tag and commit is a protocol failure, not absence."""
    result = await support.roadmap_refresher(store).refresh(
        support.scripted_github(support.head_frame(_PRIVATE)),
        "a/b",
        is_forced=False,
        revision=RoadmapRevision.RELEASE,
    )
    assert result.status == "unavailable", "Do not report a bad release as missing."
    message = "Studio roadmap read unavailable category=protocol revision=release"
    assert_warning_contract(
        caplog, [("ishiban.studio_roadmap", message)], secrets=[_PRIVATE, "a/b"]
    )


@pytest.mark.asyncio
async def test_service_uses_the_configured_exporter(tmp_path: pathlib.Path) -> None:
    """A caller can replace mapsplice without a binary on the path."""
    lody = mock.AsyncMock()
    lody.sync_workspace_repositories.return_value = mock.Mock(
        freshness="cached", error_category=None, synced_at=None
    )
    exporter = support.ScriptedExporter()
    service = StudioService(
        StudioServiceConfig(
            workspace_id="ws-1",
            workspace_slug="leynos",
            cache_directory=tmp_path / "cache",
            transport_factory=studio_transport,
            lody_reader=typ.cast("StudioLodyReader", lody),
            exporter=exporter,
        )
    )
    await service.initialize()
    try:
        with mock.patch.object(
            service,
            "_linked",
            mock.AsyncMock(
                return_value=ReadableRepositories(
                    frozenset({"leynos/ishiban"}), None, None
                )
            ),
        ):
            await service._github.sync()
            await support.link_repository(service.cache, "leynos/ishiban")
            result = await service.get_roadmap("leynos/ishiban", refresh=False)
            again = await service.get_roadmap("leynos/ishiban", refresh=False)
            foreign = await service.get_roadmap("leynos/other", refresh=False)
    finally:
        await service.close()
    assert result.status == "found", "The linked roadmap must be served."
    assert exporter.exported == ["- [ ] 1.2.3 Ship"], "Use the injected exporter once."
    assert again.document["freshness"] == "cached", "Reuse the shared copy."
    assert foreign.status == "unlinked", "Refuse a repository outside the workspace."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("result", "status"),
    [
        (RoadmapRead("found", {"markdown": "# Docs"}), 200),
        (RoadmapRead("missing"), 404),
        (RoadmapRead("unlinked"), 404),
        (RoadmapRead("unavailable"), 503),
    ],
)
async def test_route_maps_each_outcome(result: RoadmapRead, status: int) -> None:
    """An outage is retryable, and an unlinked repository looks absent."""
    app = asgi.App()
    mount_studio(app, mock.Mock(get_roadmap=mock.AsyncMock(return_value=result)))
    async with testing.ASGIConductor(app) as client:
        response = await client.get("/api/v1/studio/roadmap?repo=a/b")
    assert (response.status_code, response.json) == (status, result.document), (
        "Return the document with the status for its outcome."
    )
    assert response.headers["cache-control"] == "no-store", "Never cache a roadmap."


@pytest.mark.asyncio
async def test_slow_refresh_cannot_roll_back_a_newer_publication(
    store: RemoteCacheStore, caplog: pytest.LogCaptureFixture
) -> None:
    """A collector read begun first may finish after a manual refresh."""
    slow = SharedPublications(store, "2026-12-15T10:00:00Z")
    fast = SharedPublications(store, "2026-12-15T10:01:00Z")
    key = RoadmapKey("a/b", support.SECOND_COMMIT, "digest")
    source = RoadmapSource("roadmap.md", "blob", "# New")
    await fast.save(key, source)
    await slow.save(RoadmapKey("a/b", support.FIRST_COMMIT, "digest"), None)
    await slow.forget("a/b")
    current = await fast.lookup(key)
    assert current is not None, (
        "Preserve the newer publication across competing writes."
    )
    assert current.source == source, "Late negative results must not erase newer text."
    assert_warning_contract(caplog, [])


@pytest.mark.parametrize("has_copy", [False, True], ids=["empty", "stored"])
@pytest.mark.asyncio
async def test_retired_roadmap_refuses_an_older_check(
    store: RemoteCacheStore, *, has_copy: bool
) -> None:
    """A slow check may finish after a newer one has retired the document."""
    slow = SharedPublications(store, "2026-12-15T10:00:00Z")
    fast = SharedPublications(store, "2026-12-15T10:01:00Z")
    key = RoadmapKey("a/b", support.FIRST_COMMIT, "digest")
    source = RoadmapSource("roadmap.md", "blob", "# Old")
    # The picker describes only roadmaps that the App can read.
    await support.grant_access(store)
    if has_copy:
        await slow.save(key, source)
    await fast.forget("a/b")
    assert not await slow.save(key, source), "Refuse the superseded document."
    assert await fast.lookup(key) is None, "Keep nothing to answer a read."
    assert await fast.recent("a/b", "digest", 900) is None, "Require a new check."
    (row,) = await read_cached_repositories(store, "w")
    assert row.roadmap_fallback is None, "Claim nothing about a retired roadmap."
    later = SharedPublications(store, "2026-12-15T10:02:00Z")
    assert await later.save(key, source), "Accept the next check."
    (row,) = await read_cached_repositories(store, "w")
    assert row.roadmap_fallback == "Markdown only", "Describe the new document."
