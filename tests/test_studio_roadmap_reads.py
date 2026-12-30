"""Check worker-local roadmap reuse, failure labels and injected dependencies."""

import asyncio
import contextlib
import typing as typ
from unittest import mock

import pytest
import pytest_asyncio
from diagnostic_assertions import assert_warning_contract
from falcon import asgi, testing
from sqlalchemy import exc as sa_exc
from studio_support import studio_transport

from ishiban.github_app_config import GitHubRateLimitError
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.studio_api import mount_studio
from ishiban.studio_config import StudioServiceConfig
from ishiban.studio_responses import LinkedRepositories
from ishiban.studio_roadmap import RoadmapRead, Roadmaps
from ishiban.studio_service import StudioService
from tests import studio_roadmap_support as support

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.github_app_transport import GitHubAppTransport
    from ishiban.studio_lody import StudioLodyReader

_PRIVATE = "roadmap-body-sentinel"


def _docs() -> mock.AsyncMock:
    """Script one commit check and one roadmap download.

    Returns
    -------
    mock.AsyncMock
        A transport that can serve exactly one refresh.
    """
    return support.scripted_github(
        support.head_frame(), support.roadmap_frame("# Docs")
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


@pytest.mark.asyncio
async def test_recent_copy_expires_after_fifteen_minutes(
    store: RemoteCacheStore,
) -> None:
    """The injected clock alone decides when a commit check is due again."""
    clock = mock.Mock(return_value=100.0)
    reader = Roadmaps("w", store, support.ScriptedExporter(), clock=clock)
    await support.read_roadmap(
        reader,
        _docs(),
    )
    clock.return_value += 899
    recent = reader.recent("a/b")
    assert recent is not None, "A copy must last for its whole lifetime."
    assert recent.document["freshness"] == "cached", "Name the worker-local copy."
    clock.return_value += 1
    assert reader.recent("a/b") is None, "A copy must expire at fifteen minutes."


@pytest.mark.asyncio
async def test_recent_read_has_no_effects(store: RemoteCacheStore) -> None:
    """The query touches neither GitHub, SQLite nor the exporter."""
    exporter = support.ScriptedExporter()
    reader = Roadmaps("w", store, exporter)
    github = _docs()
    await support.read_roadmap(reader, github)
    github.execute_graphql.reset_mock()
    # A closed store raises on any access.
    await store.close()
    with mock.patch.object(exporter, "identity", side_effect=AssertionError):
        assert reader.recent("a/b") is not None, "Answer from worker memory."
        assert reader.recent("other/name") is None, "Report a miss without a read."
    assert not github.execute_graphql.called, "A query must not call GitHub."


@pytest.mark.asyncio
async def test_worker_keeps_the_twelve_latest_documents(
    store: RemoteCacheStore,
) -> None:
    """A long-running worker must not hold every roadmap that it ever served."""
    reader = Roadmaps("w", store, support.ScriptedExporter())
    names = [f"a/r{index}" for index in range(13)]
    await support.link_repository(store, *names)
    for name in names:
        github = support.scripted_github(
            support.head_frame(name=name), support.roadmap_frame("# Docs", name=name)
        )
        await reader.refresh(
            typ.cast("GitHubAppTransport", github), name, is_forced=False
        )
    kept = [name for name in names if reader.recent(name) is not None]
    assert kept == names[1:], "Drop only the least recently refreshed document."


@pytest.mark.asyncio
async def test_transient_refresh_retires_the_recent_copy(
    store: RemoteCacheStore,
) -> None:
    """An older document must not return after a newer commit was served."""
    exporter = support.ScriptedExporter()
    reader = Roadmaps("w", store, exporter)
    await support.read_roadmap(
        reader,
        support.scripted_github(support.head_frame(), support.roadmap_frame("# Old")),
    )
    exporter.is_transient = True
    moved = support.scripted_github(
        support.head_frame(support.SECOND_COMMIT), support.roadmap_frame("# New")
    )
    newer = await support.read_roadmap(reader, moved, refresh=True)
    assert newer.document["markdown"] == "# New", "Serve the new text at once."
    assert reader.recent("a/b") is None, "Forget the superseded document."


@pytest.mark.asyncio
async def test_failed_blob_refresh_retires_the_recent_copy(
    store: RemoteCacheStore,
) -> None:
    """A timeout after a commit change cannot make the old text current again."""
    reader = Roadmaps("w", store, support.ScriptedExporter())
    await support.read_roadmap(reader, _docs())
    moved = support.head_frame(support.SECOND_COMMIT)
    replies = [moved, TimeoutError, moved, support.roadmap_frame("# Updated")]
    github = mock.AsyncMock(execute_graphql=mock.AsyncMock(side_effect=replies))
    failed = await support.read_roadmap(reader, github, refresh=True)
    assert failed.status == "unavailable", "Report the failed download."
    retried = await support.read_roadmap(reader, github)
    assert retried.document["markdown"] == "# Updated", "Retry the new commit."
    assert retried.document["freshness"] == "refreshed", "Replace the old copy."


@pytest.mark.asyncio
async def test_concurrent_cold_reads_share_one_refresh(
    store: RemoteCacheStore,
) -> None:
    """A second unforced read reuses the copy that the first one made."""
    reader = Roadmaps("w", store, support.ScriptedExporter())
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
    result = await support.read_roadmap(
        Roadmaps("w", store, support.ScriptedExporter()), github
    )
    assert result.status == "unavailable", "Keep a failure distinct from absence."
    message = f"Studio roadmap read unavailable category={category}"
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
                return_value=LinkedRepositories(
                    frozenset({"leynos/ishiban"}), None, None
                )
            ),
        ):
            await service._get_github_sync()
            await support.link_repository(service.cache, "leynos/ishiban")
            result = await service.get_roadmap("leynos/ishiban", refresh=False)
            again = await service.get_roadmap("leynos/ishiban", refresh=False)
            foreign = await service.get_roadmap("leynos/other", refresh=False)
    finally:
        await service.close()
    assert result.status == "found", "The linked roadmap must be served."
    assert exporter.exported == ["- [ ] 1.2.3 Ship"], "Use the injected exporter once."
    assert again.document["freshness"] == "cached", "Reuse the worker-local copy."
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
