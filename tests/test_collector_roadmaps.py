"""Exercise the collector, conditional event reads and shared API publication."""

import asyncio
import dataclasses as dc
import functools
import time
import typing as typ
from unittest import mock

import msgspec
import pytest
from roadmap_worker_support import scripted_studio
from studio_roadmap_support import roadmap_refresher
from studio_support import stub_lody_catalogues, studio_transport

from ishiban import collector_roadmaps
from ishiban.collector_roadmaps import (
    RepositoryEvents,
    RoadmapAccess,
    RoadmapSchedule,
    collect_pass,
    roadmap_worker,
)
from ishiban.github_app_auth import InstallationInfo
from ishiban.github_app_config import GitHubAppError
from ishiban.github_app_http import GitHubRateLimitSnapshot, GitHubRESTResponse
from ishiban.protocol import ProtocolError
from ishiban.repository_access import Discovery, LinkedRepositories
from ishiban.roadmap_collection import Changes, RoadmapCollection
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.studio_config import StudioServiceConfig
from ishiban.studio_github import StudioGitHubSync
from ishiban.studio_github_binding import GitHubBinding
from ishiban.studio_lody_sync import record_sync_failure
from ishiban.studio_service import StudioService

if typ.TYPE_CHECKING:
    import pathlib

    from cmd_mox import CmdMox

_API = "https://api.github.com"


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
        documents = roadmap_refresher(worker.cache, config.exporter, workspace="ws-1")
        publisher = functools.partial(documents.collect, transport)
        await collect_pass(
            worker,
            RoadmapCollection(RepositoryEvents(transport), publisher),
            time.monotonic,
        )
        assert calls.count("/graphql") == 3, "Prewarm head, roadmap and directory."
        document = await api.get_roadmap("leynos/ishiban", refresh=False)
        assert document.document["freshness"] == "cached", "Use the shared publication."
        assert document.document["markdown"] == "- [ ] 1.2.3 Ship", "Keep source text."
        assert document.document["documents"] == [
            "docs/api.html",
            "docs/api.json",
            "docs/design.md",
        ], "Share the filtered directory with the API."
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


class _Facts(typ.TypedDict, total=False):
    """Name the evidence that a scripted discovery may override."""

    denied: frozenset[str]
    unresolved: frozenset[str]
    discovery: Discovery
    is_membership_current: bool


def _linked(*names: str, **facts: typ.Unpack[_Facts]) -> LinkedRepositories:
    """Describe one discovery pass by the names GitHub just confirmed.

    Returns
    -------
    LinkedRepositories
        An authoritative result unless ``facts`` says otherwise.
    """
    return LinkedRepositories(accessible=frozenset(names), **facts)


@pytest.mark.asyncio
async def test_one_unavailable_repository_does_not_block_the_next() -> None:
    """A denied repository is skipped and an upstream timeout is isolated."""
    linked = _linked("a/b", "a/c", denied=frozenset({"a/d"}))
    studio = scripted_studio(mock.AsyncMock(return_value=linked))
    publisher = mock.AsyncMock(side_effect=[TimeoutError(), True])
    await collect_pass(
        studio, RoadmapCollection(mock.AsyncMock(), publisher), time.monotonic
    )
    assert publisher.await_args_list == [mock.call("a/b"), mock.call("a/c")], (
        "Preserve successful siblings and never admit a denied repository."
    )


_OUTAGE = _linked(
    unresolved=frozenset({"a/b"}),
    discovery=Discovery.UNAVAILABLE,
    is_membership_current=False,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("interruption", "published"),
    [
        pytest.param(_OUTAGE, 1, id="outage"),
        pytest.param(dc.replace(_OUTAGE, unresolved=frozenset()), 1, id="cold-outage"),
        pytest.param(_linked(), 2, id="confirmed-empty"),
        pytest.param(_linked(denied=frozenset({"a/b"})), 2, id="denied"),
        pytest.param(_linked("a/z"), 3, id="unlinked-beside-a-sibling"),
    ],
)
async def test_only_a_confirmed_loss_forgets_the_validator(
    interruption: LinkedRepositories, published: int
) -> None:
    """An outage resumes from the saved validator, while relinking starts afresh."""
    present = _linked("a/b")
    answers = [present, present, interruption, present, present]
    studio = scripted_studio(mock.AsyncMock(side_effect=answers))
    feed = mock.Mock(changes=mock.AsyncMock(return_value=Changes("etag", ())))
    publisher = mock.AsyncMock(return_value=True)
    collection = RoadmapCollection(feed, publisher)
    for _ in range(5):
        await collect_pass(studio, collection, lambda: 0.0)
    assert publisher.await_count == published, "Repeat only confirmed relinking."
    validators = [call.args[1] for call in feed.changes.await_args_list]
    expected = [None, "etag", "etag"] if published == 1 else [None, None]
    assert validators == expected, "Reuse the validator across an outage."


@pytest.mark.asyncio
async def test_discovery_separates_each_failed_upstream(
    tmp_path: pathlib.Path, cmd_mox: CmdMox
) -> None:
    """The real service reports which read failed instead of an empty list."""
    stub_lody_catalogues(cmd_mox)
    studio = StudioService(
        StudioServiceConfig(
            "ws-1", "leynos", tmp_path, transport_factory=studio_transport
        )
    )
    name = frozenset({"leynos/ishiban"})
    try:
        healthy = await studio.discover_repositories()
        assert healthy == LinkedRepositories(accessible=name), "Confirm both reads."
        await record_sync_failure(
            studio.cache, "github_repositories", "ws-1", ("deadline", None)
        )
        lody_down = await studio.discover_repositories()
        assert lody_down.accessible == name, "GitHub still confirms cached names."
        assert lody_down.discovery is Discovery.DEGRADED, "Membership is unproven."
        await record_sync_failure(
            studio.cache, "github_app_installations", "ws-1", ("http", None)
        )
        both_down = await studio.discover_repositories()
        assert both_down.unresolved == name, "Keep the name without admitting it."
        assert both_down.discovery is Discovery.UNAVAILABLE, "Collect nothing."
    finally:
        await studio.close()


@pytest.mark.asyncio
async def test_a_failed_installation_leaves_only_its_owner_unresolved(
    tmp_path: pathlib.Path,
) -> None:
    """One owner's incomplete inventory must not read as a refusal."""
    refused = mock.AsyncMock(side_effect=GitHubAppError("upstream"))
    transport = mock.AsyncMock(app_id=1, api_base_url=_API, get_rest=refused)
    transport.list_installations.return_value = (
        InstallationInfo(7, "Acme", "Organization", "selected", is_suspended=False),
    )
    cache = RemoteCacheStore(tmp_path)
    await cache.initialize()
    try:
        outcome = await StudioGitHubSync(cache, transport).sync_installations("ws-1")
    finally:
        await cache.close()
    assert outcome.unverified_owners == {"acme"}, "Name the owner that failed."


@pytest.mark.asyncio
@pytest.mark.parametrize("is_borrowed", [True, False])
async def test_service_closes_only_the_client_it_built(
    tmp_path: pathlib.Path, *, is_borrowed: bool
) -> None:
    """A borrowed client also suppresses construction of a second one."""
    client = mock.AsyncMock(app_id=1, api_base_url=_API)
    factory = mock.Mock(return_value=client)
    config = StudioServiceConfig(
        "ws",
        "slug",
        tmp_path,
        transport_factory=factory,
        borrowed_transport=client if is_borrowed else None,
    )
    cache = RemoteCacheStore(tmp_path)
    await cache.initialize()
    binding = GitHubBinding(config, cache)
    try:
        first, _ = await binding.sync()
        second, _ = await binding.sync()
        assert first is second, "Reuse one adapter."
        await binding.close()
    finally:
        await cache.close()
    assert factory.call_count == int(not is_borrowed), "Build only when none is lent."
    assert client.close.await_count == int(not is_borrowed), "The lender closes it."


@pytest.mark.asyncio
async def test_worker_owns_discovery_through_shutdown(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Startup schedules one pass and cancellation reaps its pending discovery."""
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def discover(*_: object) -> None:
        """Keep discovery in flight until the owner cancels it."""
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(collector_roadmaps, "collect_pass", discover)
    transport = mock.AsyncMock()
    access = RoadmapAccess(transport, tmp_path)
    async with roadmap_worker(access, mock.Mock(workspace_id="ws"), "slug"):
        async with asyncio.timeout(3):
            await started.wait()
    assert stopped.is_set(), "Shutdown must wait for worker cleanup."
    transport.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_caller_supplies_the_time_of_every_pass(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A test can run three passes at chosen times without waiting."""
    done = asyncio.Event()
    clock, pauses = mock.Mock(side_effect=[0.0, 899.0, 900.0]), []

    async def sleep(seconds: float) -> None:
        """Return at once, but hold the worker after its third pass."""
        pauses.append(seconds)
        if len(pauses) == 3:
            done.set()
            await asyncio.Event().wait()

    studio = scripted_studio(mock.AsyncMock(return_value=_linked("a/b")))
    collect = mock.AsyncMock(return_value=True)
    events = mock.Mock(changes=mock.AsyncMock(return_value=None))
    monkeypatch.setattr(collector_roadmaps, "StudioService", lambda _: studio)
    monkeypatch.setattr(collector_roadmaps, "RepositoryEvents", lambda _: events)
    monkeypatch.setattr(
        collector_roadmaps, "compose_roadmaps", lambda *_: mock.Mock(collect=collect)
    )
    access = RoadmapAccess(mock.AsyncMock(), tmp_path)
    schedule = RoadmapSchedule(clock, sleep, pause_seconds=7)
    async with roadmap_worker(access, mock.Mock(workspace_id="ws"), "slug", schedule):
        async with asyncio.timeout(3):
            await done.wait()
    assert pauses == [7, 7, 7], "Pause between passes for the given time."
    assert collect.await_count == 2, "Publish first, and again after 900 seconds."
    assert events.changes.await_count == 1, "Read the feed before the deadline."
