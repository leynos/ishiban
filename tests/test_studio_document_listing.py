"""Check that a failed document listing is reported and leaves the roadmap usable."""

import asyncio
import logging
import sqlite3
import typing as typ
from unittest import mock

import msgspec
import pytest
from diagnostic_assertions import assert_warning_contract
from roadmap_worker_support import storage_error
from sqlalchemy import exc as sa_exc

from ishiban import studio_roadmap
from ishiban.github_app_config import GitHubRateLimitError
from ishiban.roadmap_resolution import ListingState, RoadmapKey, RoadmapRevision
from ishiban.studio_roadmap import Roadmaps
from ishiban.studio_roadmap_github import GitHubRoadmaps, decode_documents
from tests import studio_roadmap_support as support
from tests.test_studio_roadmap import store

if typ.TYPE_CHECKING:
    from ishiban.storage.remote_cache import RemoteCacheStore

__all__ = ["store"]
_PRIVATE = "private-detail"


def _failing_listing(failure: Exception) -> mock.AsyncMock:
    """Answer a roadmap read, then fail its directory query.

    Returns
    -------
    mock.AsyncMock
        A transport for one check of a/b.
    """
    answers = [support.head_frame(), support.roadmap_frame("# Tasks"), failure]
    return mock.AsyncMock(execute_graphql=mock.AsyncMock(side_effect=answers))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "category"),
    [
        (GitHubRateLimitError(_PRIVATE), "rate_limited"),
        (TimeoutError(_PRIVATE), "deadline"),
        (ValueError(_PRIVATE), "protocol"),
        (msgspec.DecodeError(_PRIVATE), "protocol"),
        (storage_error(sqlite3.SQLITE_BUSY), "storage"),
        (OSError(_PRIVATE), "os"),
    ],
)
async def test_a_failed_listing_is_logged_and_retried(
    store: RemoteCacheStore,
    caplog: pytest.LogCaptureFixture,
    failure: Exception,
    category: str,
) -> None:
    """The roadmap survives each failure, which an operator can tell apart."""
    exporter = support.ScriptedExporter()
    reader = Roadmaps("w", store, exporter)
    failed = await support.read_roadmap(reader, _failing_listing(failure))
    assert failed.document["markdown"] == "# Tasks", "Serve the roadmap."
    assert failed.document["documents"] is None, "Distinguish failure from no files."
    message = f"Studio document listing unavailable category={category}"
    assert_warning_contract(
        caplog,
        [("ishiban.studio_roadmap", message)],
        secrets=[_PRIVATE, "private detail", "a/b"],
    )
    github = support.scripted_github(
        support.head_frame(), support.directory_frame("guide.md")
    )
    recovered = await support.read_roadmap(reader, github, refresh=True)
    assert recovered.document["documents"] == ["docs/guide.md"], "Retry the listing."
    assert exporter.exported == ["# Tasks"], "Reuse the successful export."


@pytest.mark.asyncio
async def test_a_listing_reports_a_damaged_cache(store: RemoteCacheStore) -> None:
    """The caller must learn of damage, because only it can rebuild the cache."""
    reader = Roadmaps("w", store, support.ScriptedExporter())
    damaged = _failing_listing(storage_error(sqlite3.SQLITE_CORRUPT))
    with pytest.raises(sa_exc.DatabaseError, match="private detail"):
        await support.read_roadmap(reader, damaged)


@pytest.mark.asyncio
async def test_a_listing_without_an_answer_ends_at_its_deadline(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """GitHub cannot hold up a roadmap by leaving its listing open."""

    async def _wait(_key: RoadmapKey) -> tuple[str, ...]:
        """Outlast any deadline.

        Returns
        -------
        tuple
            Nothing, because the listing never completes.
        """
        pending: asyncio.Future[tuple[str, ...]] = asyncio.Future()
        return await pending

    github = mock.Mock(documents=_wait)
    key = RoadmapKey("a/b", support.FIRST_COMMIT, None)
    result = await studio_roadmap.list_documents(github, key, deadline_seconds=0)
    assert result is ListingState.FAILED, "Give up."
    message = "Studio document listing unavailable category=deadline"
    assert_warning_contract(caplog, [("ishiban.studio_roadmap", message)])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("names", "outcome"), [(("guide.md",), "found"), ((), "absent")]
)
async def test_a_successful_listing_is_not_a_warning(
    store: RemoteCacheStore,
    caplog: pytest.LogCaptureFixture,
    names: tuple[str, ...],
    outcome: str,
) -> None:
    """A repository without documents is a normal result."""
    caplog.set_level(logging.DEBUG, "ishiban.studio_roadmap")
    github = support.scripted_github(
        support.head_frame(),
        support.roadmap_frame("# Tasks"),
        support.directory_frame(*names),
    )
    await support.read_roadmap(Roadmaps("w", store, support.ScriptedExporter()), github)
    assert f"Studio document listing outcome={outcome}" in caplog.messages, (
        "Leave a record of the listing."
    )
    assert all(record.levelno < logging.WARNING for record in caplog.records), (
        "Report no failure."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("revision", [RoadmapRevision.MAIN, RoadmapRevision.RELEASE])
async def test_other_revisions_list_no_documents(
    store: RemoteCacheStore, revision: RoadmapRevision
) -> None:
    """Only the default branch supplies a draft, so only it spends this quota."""
    commit = support.FIRST_COMMIT
    head = (
        support.head_frame(commit)
        if revision is RoadmapRevision.MAIN
        else support.release_frame("v1.0", commit)
    )
    github = support.scripted_github(head, support.roadmap_frame("# Tasks"))
    result = await Roadmaps("w", store, support.ScriptedExporter()).refresh(
        github, "a/b", is_forced=False, revision=revision
    )
    assert "documents" not in result.document, (
        "An unattempted listing is not a failure."
    )
    assert support.requested_expressions(github) == [f"{commit}:docs/roadmap.md"], (
        "Read only the roadmap."
    )


@pytest.mark.asyncio
async def test_missing_directory_is_a_successful_listing(
    store: RemoteCacheStore, caplog: pytest.LogCaptureFixture
) -> None:
    """A missing docs directory warrants neither a warning nor a retry."""
    missing = support.roadmap_frame(None)
    assert not decode_documents(missing.body, "a/b"), "No directory means no files."
    github = GitHubRoadmaps(support.scripted_github(missing), store)
    key = RoadmapKey("a/b", support.FIRST_COMMIT, None)
    assert await studio_roadmap.list_documents(github, key, deadline_seconds=5) == (), (
        "No retry needed."
    )
    assert_warning_contract(caplog, [])


@pytest.mark.parametrize("mode", [0o100644, 0o100755], ids=["regular", "executable"])
def test_only_regular_files_are_listed(mode: int) -> None:
    """The executable bit is immaterial, but links and trees stay excluded."""
    frame = support.directory_frame("guide.md")
    payload = msgspec.json.decode(frame.body)
    payload["data"]["repository"]["object"]["entries"][-1]["mode"] = mode
    assert decode_documents(msgspec.json.encode(payload), "a/b") == ("guide.md",), (
        "Keep the file and reject both decoys."
    )


@pytest.mark.asyncio
async def test_recent_does_not_discover_documents(store: RemoteCacheStore) -> None:
    """Reading a cached listing cannot initiate another directory query."""
    reader = Roadmaps("w", store, support.ScriptedExporter())
    github = support.scripted_github(
        support.head_frame(),
        support.roadmap_frame("# Tasks"),
        support.directory_frame("guide.md"),
    )
    await support.read_roadmap(reader, github)
    with mock.patch.object(studio_roadmap, "list_documents") as discover:
        cached = await reader.recent("a/b", RoadmapRevision.HEAD)
    discover.assert_not_called()
    assert cached is not None, "Exercise a cache hit."
    assert cached.document["documents"] == ["docs/guide.md"], "Reuse the listing."
