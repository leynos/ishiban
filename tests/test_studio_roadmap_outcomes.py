"""Check roadmap response codes and redacted diagnostics."""

import contextlib
import logging
import typing as typ
from unittest import mock

import diagnostic_assertions
import pytest
from falcon import asgi, testing

from ishiban.roadmap_resolution import RoadmapRevision
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.studio_api import mount_studio
from ishiban.studio_roadmap import RoadmapRead
from tests import studio_roadmap_support as support

if typ.TYPE_CHECKING:
    import pathlib

_TAG = "v1.0-secret"


@pytest.mark.asyncio
@pytest.mark.parametrize("revision", list(RoadmapRevision))
async def test_each_answer_names_its_outcome_and_revision(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    revision: RoadmapRevision,
) -> None:
    """A new export, an unchanged commit and an absent revision read differently."""
    present = (
        support.release_frame(_TAG, support.FIRST_COMMIT)
        if revision is RoadmapRevision.RELEASE
        else support.head_frame()
    )
    # Only a check of the default branch lists the repository's documents.
    documents = (
        [support.directory_frame("private.md")]
        if revision is RoadmapRevision.HEAD
        else []
    )
    github = support.scripted_github(
        present,
        support.roadmap_frame("private text"),
        *documents,
        present,
        support.head_frame(None),
    )
    async with contextlib.AsyncExitStack() as stack:
        store = RemoteCacheStore(tmp_path / "cache")
        stack.push_async_callback(store.close)
        await store.initialize()
        await support.link_repository(store)
        reader = support.roadmap_refresher(store)
        with caplog.at_level(logging.DEBUG, logger="ishiban.studio_roadmap"):
            for _ in range(3):
                await reader.refresh(github, "a/b", is_forced=True, revision=revision)
            diagnostic_assertions.drain()
    messages = [r.getMessage() for r in caplog.records if r.name.endswith("_roadmap")]
    refreshed, revalidated, absent = (
        f"Studio roadmap read outcome={outcome} revision={revision}"
        for outcome in ("refreshed", "revalidated", "absent")
    )
    listed = ["Studio document listing outcome=found"] if documents else []
    assert messages == [*listed, refreshed, revalidated, absent], (
        "Name outcomes and the revision only, never a repository, tag or document."
    )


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
