"""Exercise the collector, conditional event reads and shared API publication."""

import asyncio
import functools
import typing as typ
from unittest import mock

import msgspec
import pytest
from studio_support import stub_lody_catalogues, studio_transport

from ishiban import collector_roadmaps
from ishiban.collector_roadmaps import (
    RepositoryEvents,
    collect_pass,
    roadmap_worker,
)
from ishiban.github_app_http import GitHubRateLimitSnapshot, GitHubRESTResponse
from ishiban.protocol import ProtocolError
from ishiban.roadmap_collection import Changes, RoadmapCollection
from ishiban.studio_config import StudioServiceConfig
from ishiban.studio_roadmap import Roadmaps
from ishiban.studio_service import StudioService

if typ.TYPE_CHECKING:
    import pathlib

    from cmd_mox import CmdMox


@pytest.mark.asyncio
async def test_collector_warms_a_separate_api_before_the_first_read(
    tmp_path: pathlib.Path, cmd_mox: CmdMox
) -> None:
    """Two real cache connections share a verified publication before a page GET."""
    stub_lody_catalogues(cmd_mox)
    cmd_mox.stub("mapsplice").returns(stdout='{"format_version":2,"phases":[]}')
    config = StudioServiceConfig(
        "ws-1", "leynos", tmp_path, transport_factory=studio_transport
    )
    worker = StudioService(config)
    api = StudioService(config)
    calls: list[str] = []
    transport = studio_transport(calls=calls)
    try:
        documents = Roadmaps("ws-1", worker.cache, config.exporter)
        publisher = functools.partial(documents.collect, transport)
        await collect_pass(
            worker, RoadmapCollection(RepositoryEvents(transport), publisher)
        )
        assert calls.count("/graphql") == 2, "Prewarm without an API request."
        document = await api.get_roadmap("leynos/ishiban", refresh=False)
        assert document.document["freshness"] == "cached", "Use the shared publication."
        assert document.document["markdown"] == "- [ ] 1.2.3 Ship", "Keep source text."
        denied = await api.get_roadmap("other/team", refresh=False)
        assert denied.status == "unlinked", "The shared cache cannot grant access."
    finally:
        await api.close()
        await worker.close()
        await transport.close()


def _response(repository: str) -> GitHubRESTResponse:
    """Build one push and an unrelated event for the requested repository.

    Returns
    -------
    GitHubRESTResponse
        A page with a reusable validator.
    """
    events = [
        {"id": str(index), "type": kind, "repo": {"name": repository}}
        for index, kind in enumerate(("IssuesEvent", "PushEvent"))
    ]
    return GitHubRESTResponse(
        200, msgspec.json.encode(events), "etag", GitHubRateLimitSnapshot()
    )


@pytest.mark.asyncio
async def test_repository_feed_filters_and_checks_identity() -> None:
    """A conditional read must ignore unrelated changes and reject foreign rows."""
    transport = mock.AsyncMock()
    transport.get_rest = mock.AsyncMock(
        side_effect=[
            _response("A/B"),
            GitHubRESTResponse(304, b"", None, GitHubRateLimitSnapshot()),
            _response("a/c"),
        ]
    )
    feed = RepositoryEvents(transport)
    assert await feed.changes("a/b", None) == Changes("etag", ("1",)), (
        "Only pushes matter."
    )
    assert await feed.changes("a/b", "etag") is None, "Respect a 304 response."
    transport.get_rest.assert_awaited_with("a", "/repos/a/b/events", etag="etag")
    with pytest.raises(ProtocolError, match="identity"):
        await feed.changes("a/b", "etag")


@pytest.mark.asyncio
async def test_one_unavailable_repository_does_not_block_the_next() -> None:
    """A denied repository is skipped and an upstream timeout is isolated."""
    discover = mock.AsyncMock(
        return_value=mock.Mock(
            status_code=200,
            payload={
                "repositories": [
                    {"repository": "a/b", "accessStatus": "accessible"},
                    {"repository": "a/c", "accessStatus": "accessible"},
                    {"repository": "a/d", "accessStatus": "not_installed"},
                ]
            },
        )
    )
    studio = mock.Mock(get_repositories=discover)
    publisher = mock.AsyncMock(side_effect=[TimeoutError(), True])
    await collect_pass(studio, RoadmapCollection(mock.AsyncMock(), publisher))
    assert publisher.await_args_list == [mock.call("a/b"), mock.call("a/c")], (
        "Preserve successful siblings and never admit a denied repository."
    )


@pytest.mark.asyncio
async def test_worker_owns_discovery_through_shutdown(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Startup schedules one pass and cancellation reaps its pending discovery."""
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def discover(_studio: StudioService, _collection: RoadmapCollection) -> None:
        """Keep discovery in flight until the owner cancels it."""
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(collector_roadmaps, "collect_pass", discover)
    config = StudioServiceConfig("ws", "slug", tmp_path)
    async with roadmap_worker(config, None):
        await asyncio.sleep(0)
        assert not started.is_set(), "No GitHub means no background discovery."
    async with roadmap_worker(config, mock.AsyncMock()):
        async with asyncio.timeout(3):
            await started.wait()
    assert stopped.is_set(), "Shutdown must wait for worker cleanup."
