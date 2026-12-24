"""Check worker-local roadmap reuse, failure labels and injected dependencies."""

import asyncio
import contextlib
import functools
import itertools
import logging
import typing as typ
from unittest import mock

import pytest
import pytest_asyncio
from diagnostic_assertions import assert_warning_contract
from falcon import asgi, testing
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import exc as sa_exc
from studio_support import linked_reader, studio_service, studio_transport

from ishiban.github_app_config import GitHubRateLimitError
from ishiban.roadmap_resolution import (
    Resolution,
    RoadmapRef,
    RoadmapRevision,
    RoadmapSource,
    UnknownRevisionError,
)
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
    message = f"Studio roadmap read unavailable category={category} revision=head"
    assert_warning_contract(
        caplog, [("ishiban.studio_roadmap", message)], secrets=[_PRIVATE, "a/b"]
    )


@pytest.mark.asyncio
async def test_a_malformed_release_names_its_revision(
    store: RemoteCacheStore, caplog: pytest.LogCaptureFixture
) -> None:
    """A release without a tag and commit is a protocol failure, not absence."""
    result = await Roadmaps("w", store, support.ScriptedExporter()).refresh(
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
@pytest.mark.parametrize("revision", list(RoadmapRevision))
async def test_absence_names_its_revision(
    store: RemoteCacheStore,
    caplog: pytest.LogCaptureFixture,
    revision: RoadmapRevision,
) -> None:
    """The debug record separates an absent release from an absent branch."""
    reader = Roadmaps("w", store, support.ScriptedExporter())
    with caplog.at_level(logging.DEBUG, logger="ishiban.studio_roadmap"):
        await reader.refresh(
            support.scripted_github(support.head_frame(None)),
            "a/b",
            is_forced=False,
            revision=revision,
        )
    messages = [r.getMessage() for r in caplog.records if r.name.endswith("_roadmap")]
    assert messages == [f"Studio roadmap read outcome=absent revision={revision}"], (
        "Name the revision and nothing else, such as the repository."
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


@pytest.mark.asyncio
async def test_service_refuses_an_unknown_revision(tmp_path: pathlib.Path) -> None:
    """A value outside the closed set must not select a GitHub query."""
    service = studio_service(tmp_path / "cache", linked_reader("leynos/ishiban"))
    revision = typ.cast("RoadmapRevision", "nightly")
    try:
        with (
            mock.patch.object(service, "_read_roadmap") as read,
            pytest.raises(UnknownRevisionError),
        ):
            await service.get_roadmap(
                "leynos/ishiban", refresh=False, revision=revision
            )
    finally:
        await service.close()
    assert not read.called, "Refuse before the access check and any GitHub call."


@pytest.mark.asyncio
@pytest.mark.parametrize("revision", ["nightly", "HEAD", "refs/heads/main"])
async def test_route_rejects_an_unknown_revision(revision: str) -> None:
    """Only the three revision names reach the service."""
    service = mock.Mock(get_roadmap=mock.AsyncMock())
    app = asgi.App()
    mount_studio(app, service)
    async with testing.ASGIConductor(app) as client:
        response = await client.get(
            "/api/v1/studio/roadmap", params={"repo": "a/b", "revision": revision}
        )
    assert response.status_code == 400, "An unknown revision is a bad request."
    assert response.json["description"] == "Unknown roadmap revision.", (
        "Name the rejected parameter without echoing it."
    )
    assert not service.get_roadmap.called, "The service must not be asked."


@settings(max_examples=25, deadline=None)
@given(
    reads=st.lists(
        st.tuples(
            st.sampled_from(["a/b", "a/c"]), st.sampled_from(list(RoadmapRevision))
        ),
        max_size=8,
    )
)
def test_copies_are_keyed_by_repository_and_revision(
    reads: list[tuple[str, RoadmapRevision]],
) -> None:
    """For any order of reads, a copy answers only for the pair that made it."""
    reader = Roadmaps("w", mock.Mock(), support.ScriptedExporter())

    def resolved(revision: RoadmapRevision, repository: str) -> Resolution:
        """Name the pair in the text, so that a borrowed copy is visible.

        Returns
        -------
        Resolution
            A reusable result that needs no adapter.
        """
        source = RoadmapSource("roadmap.md", "abc", f"{repository} {revision}")
        ref = RoadmapRef(revision, support.FIRST_COMMIT)
        return Resolution(source, "refreshed", ref=ref)

    def ports(_transport: object, revision: RoadmapRevision) -> mock.Mock:
        """Bind the scripted resolution as the reader binds GitHub.

        Returns
        -------
        mock.Mock
            Ports whose refresh answers for this revision only.
        """
        answer = functools.partial(resolved, revision)
        return mock.Mock(refresh=mock.AsyncMock(side_effect=answer))

    async def run() -> None:
        """Refresh each pair in turn."""
        for repository, revision in reads:
            await reader.refresh(
                mock.Mock(), repository, revision=revision, is_forced=True
            )

    with mock.patch.object(reader, "_ports", ports):
        asyncio.run(run())
    for pair in itertools.product(["a/b", "a/c"], RoadmapRevision):
        copy = reader.recent(*pair)
        assert (copy is not None) == (pair in reads), "Keep one copy for each pair."
        if copy is not None:
            assert copy.document["markdown"] == " ".join(pair), "Borrow no copy."
