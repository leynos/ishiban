"""Run a push through the event adapter, verified exporter and shared cache."""

import asyncio
import functools
import pathlib
import typing as typ
from unittest import mock

import httpx2
import pytest
from pytest_bdd import given, scenarios, then, when
from simulacat.orchestration import start_sim_script, stop_sim_process
from simulated_github import simulated_transport
from studio_roadmap_support import (
    FIRST_COMMIT,
    SECOND_COMMIT,
    ScriptedExporter,
    link_repository,
)

from ishiban.github_app_auth import InstallationTokenManager
from ishiban.roadmap_collection import RoadmapCollection
from ishiban.roadmap_events import RepositoryEvents
from ishiban.roadmap_resolution import RoadmapRevision
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.studio_roadmap import Roadmaps

if typ.TYPE_CHECKING:
    import collections.abc as cabc

scenarios("features/roadmap_collection.feature")


@given("the collector has a linked repository with a roadmap")
def linked_repository(endpoint: str) -> None:
    """Confirm the initial events page contains no pushes."""
    with httpx2.Client(base_url=endpoint, trust_env=False) as client:
        response = client.get("/repos/a/b/events")
        assert response.json() == [], "Start before the first push."


@pytest.fixture
def endpoint(tmp_path: pathlib.Path) -> cabc.Iterator[str]:
    """Serve a real HTTP simulation until the scenario finishes.

    Yields
    ------
    str
        The isolated loopback URL.
    """
    script = (
        pathlib.Path(__file__).resolve().parents[1]
        / "node_modules/simulacat-core/bin/git-history.ts"
    )
    seed = {
        "repository": "a/b",
        "history": [
            {
                "oid": FIRST_COMMIT,
                "files": {"docs/roadmap.md": {"oid": "a" * 40, "text": "# Old"}},
            },
            {
                "oid": SECOND_COMMIT,
                "files": {
                    "docs/roadmap.md": {"oid": "b" * 40, "text": "# Replacement"}
                },
            },
        ],
    }
    process, port = start_sim_script(seed, tmp_path, script)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        stop_sim_process(process)


async def _first_page(endpoint: str, directory: pathlib.Path) -> dict[str, object]:
    """Open the reader only after both collector passes have finished.

    Returns
    -------
    dict
        The result seen by a separate API worker.
    """
    cache = RemoteCacheStore(pathlib.Path(directory, "cache"))
    await cache.initialize()
    await link_repository(cache)
    github = simulated_transport(endpoint)
    try:
        exporter = ScriptedExporter()
        worker = Roadmaps("w", cache, exporter)
        collection = RoadmapCollection(
            RepositoryEvents(github), functools.partial(worker.collect, github)
        )
        try:
            assert await collection.check("a/b", 0), "Publish the initial commit."
            assert await collection.check("a/b", 1), (
                "Read the initial events validator."
            )
            async with httpx2.AsyncClient(base_url=endpoint, trust_env=False) as client:
                response = await client.post("/_simulation/push")
                assert response.status_code == 204, "Publish the staged push."
            assert await collection.check("a/b", 300), "Refresh on the new event."
            assert await collection.check("a/b", 301), "Accept an unchanged feed."
        finally:
            await github.close()
        api = Roadmaps("w", cache, exporter)
        return (
            await api.refresh(
                github, "a/b", is_forced=False, revision=RoadmapRevision.HEAD
            )
        ).document
    finally:
        await cache.close()


@when("a GitHub push arrives before the first page request", target_fixture="page")
def push_and_open(endpoint: str, tmp_path: pathlib.Path) -> dict[str, object]:
    """Drive the collector then open the page.

    Returns
    -------
    dict
        First read of the linked document after the event.
    """
    with (
        mock.patch.object(
            InstallationTokenManager, "resolve_installation_id", return_value=1
        ),
        mock.patch.object(
            InstallationTokenManager, "get_token", return_value="fixture"
        ),
    ):
        return asyncio.run(_first_page(endpoint, tmp_path))


@then("the page reads the replacement roadmap without contacting GitHub")
def check_page(page: dict[str, object]) -> None:
    """Verify publication and the lack of an extra on-demand read."""
    assert page == {
        "repository": "a/b",
        "workspaceId": "w",
        "revision": "head",
        "refName": "head",
        "commitOid": SECOND_COMMIT,
        "path": "docs/roadmap.md",
        "oid": "b" * 40,
        "markdown": "# Replacement",
        "documents": None,
        "freshness": "cached",
        "export": {"format_version": 2, "phases": [], "built_by": "a" * 64},
    }, "Serve the replacement and its export from the same revision."
