"""Run a push through the event adapter, verified exporter and shared cache."""

import asyncio
import functools
import pathlib
from unittest import mock

from pytest_bdd import given, scenarios, then, when
from studio_roadmap_support import (
    SECOND_COMMIT,
    ScriptedExporter,
    head_frame,
    read_roadmap,
    roadmap_frame,
    scripted_github,
)

from ishiban.collector_roadmaps import RepositoryEvents
from ishiban.github_app_http import GitHubRateLimitSnapshot, GitHubRESTResponse
from ishiban.roadmap_collection import RoadmapCollection
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.studio_roadmap import Roadmaps

scenarios("features/roadmap_collection.feature")


@given("the collector has a linked repository with a roadmap", target_fixture="github")
def linked_repository() -> mock.AsyncMock:
    """Provide the initial and updated heads, plus a push on the events feed.

    Returns
    -------
    AsyncMock
        Two immutable revisions for the linked repository.
    """
    github = scripted_github(
        head_frame(),
        roadmap_frame("# Old"),
        head_frame(SECOND_COMMIT),
        roadmap_frame("# Replacement"),
    )
    response = GitHubRESTResponse(
        200,
        b'[{"id":"9","repo":{"name":"a/b"},"type":"PushEvent"}]',
        "revision",
        GitHubRateLimitSnapshot(),
    )
    github.get_rest = mock.AsyncMock(return_value=response)
    return github


async def _first_page(
    github: mock.AsyncMock, directory: pathlib.Path
) -> dict[str, object]:
    """Open the reader only after both collector passes have finished.

    Returns
    -------
    dict
        The result seen by a separate API worker.
    """
    cache = RemoteCacheStore(pathlib.Path(directory, "cache"))
    await cache.initialize()
    try:
        exporter = ScriptedExporter()
        worker = Roadmaps("w", cache, exporter)
        collection = RoadmapCollection(
            RepositoryEvents(github), functools.partial(worker.collect, github)
        )
        await collection.check("a/b", 0)
        await collection.check("a/b", 300)
        github.execute_graphql.reset_mock()
        api = Roadmaps("w", cache, exporter)
        return (await read_roadmap(api, github)).document
    finally:
        await cache.close()


@when("a GitHub push arrives before the first page request", target_fixture="page")
def push_and_open(github: mock.AsyncMock, tmp_path: pathlib.Path) -> dict[str, object]:
    """Drive the collector then open the page.

    Returns
    -------
    dict
        First read of the linked document after the event.
    """
    return asyncio.run(_first_page(github, tmp_path))


@then("the page reads the replacement roadmap without contacting GitHub")
def check_page(page: dict[str, object], github: mock.AsyncMock) -> None:
    """Verify publication and the lack of an extra on-demand read."""
    github.execute_graphql.assert_not_awaited()
    assert page == {
        "repository": "a/b",
        "workspaceId": "w",
        "revision": "head",
        "refName": "head",
        "commitOid": SECOND_COMMIT,
        "path": "docs/roadmap.md",
        "oid": "abc",
        "markdown": "# Replacement",
        "freshness": "cached",
        "export": {"format_version": 2, "phases": [], "built_by": "a" * 64},
    }, "Serve the replacement and its export from the same revision."
