"""Check that partial GitHub responses cannot become task prompts."""

import json
import typing as typ
from unittest import mock

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ishiban.github_app_http import GitHubRateLimitSnapshot
from ishiban.github_app_transport import GitHubGraphQLResponse
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.studio_roadmap import Roadmaps, decode_roadmap

if typ.TYPE_CHECKING:
    from pathlib import Path

    from cmd_mox import CmdMox

    from ishiban.github_app_transport import GitHubAppTransport


def roadmap_frame(markdown: str | None) -> GitHubGraphQLResponse:
    """Return a complete roadmap or absent object for a GitHub path.

    Returns
    -------
    GitHubGraphQLResponse
        One repository object with a present or absent text blob.
    """
    blob = None
    if markdown is not None:
        blob = {
            "oid": "abc",
            "text": markdown,
            "byteSize": len(markdown.encode()),
            "isTruncated": False,
        }
    body = json.dumps({
        "data": {"repository": {"nameWithOwner": "a/b", "object": blob}}
    }).encode()
    return GitHubGraphQLResponse(body, GitHubRateLimitSnapshot())


@pytest.fixture
def roadmap_reader(tmp_path: Path) -> Roadmaps:
    """Provide a worker-local roadmap reader for independent source cases.

    Returns
    -------
    Roadmaps
        An empty cache rooted in the test directory.
    """
    return Roadmaps("w", RemoteCacheStore(tmp_path))


@pytest.mark.parametrize(
    ("name", "size", "truncated"),
    [("other/name", 2, False), ("a/b", 1, False), ("a/b", 2, True)],
)
def test_invalid_blob(name: str, size: int, *, truncated: bool) -> None:
    """Reject foreign, incomplete or truncated UTF-8 text."""
    blob = {"oid": "abc", "text": "é", "byteSize": size, "isTruncated": truncated}
    repo = {"nameWithOwner": name, "object": blob}
    body = json.dumps({"data": {"repository": repo}}).encode()
    with pytest.raises(ValueError, match="roadmap"):
        decode_roadmap(body, "a/b")


@given(extra=st.integers(min_value=1, max_value=16))
def test_oversized_complete_blob_is_rejected(extra: int) -> None:
    """A complete GitHub blob still cannot exceed the roadmap read bound."""
    markdown = "x" * (1024 * 1024 + extra)
    repo = {
        "nameWithOwner": "a/b",
        "object": {
            "oid": "abc",
            "text": markdown,
            "byteSize": len(markdown),
            "isTruncated": False,
        },
    }
    body = json.dumps({"data": {"repository": repo}}).encode()
    with pytest.raises(ValueError, match="Incomplete roadmap"):
        decode_roadmap(body, "a/b")


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", ['{"format_version":1,"phases":[]}', "invalid"])
async def test_export_fallback(tmp_path: Path, cmd_mox: CmdMox, payload: str) -> None:
    """An incompatible exporter leaves neither a canonical view nor a source file."""
    cmd_mox.stub("mapsplice").returns(stdout=payload)
    reader = Roadmaps("w1", RemoteCacheStore(tmp_path))
    assert await reader.export_markdown("# Example") is None, "Fall back to Markdown."
    assert not list((tmp_path / "tmp").iterdir()), "Remove the temporary source."


@pytest.mark.asyncio
async def test_root_roadmap_fallback_and_explicit_refresh(
    roadmap_reader: Roadmaps, cmd_mox: CmdMox
) -> None:
    """A root roadmap is used after docs is absent and refresh bypasses reuse."""
    cmd_mox.stub("mapsplice").returns(stdout="invalid").times(2)
    transport = mock.AsyncMock(
        execute_graphql=mock.AsyncMock(
            side_effect=[
                roadmap_frame(None),
                roadmap_frame("# Root"),
                roadmap_frame("# Updated docs"),
            ]
        )
    )
    github = typ.cast("GitHubAppTransport", transport)
    first = await roadmap_reader.read(github, "a/b", refresh=False)
    cached = await roadmap_reader.read(github, "a/b", refresh=False)
    refreshed = await roadmap_reader.read(github, "a/b", refresh=True)
    assert first.status_code == cached.status_code == refreshed.status_code == 200, (
        "Valid fallback and refresh results must be successful."
    )
    assert (first.payload["path"], first.payload["markdown"]) == (
        "roadmap.md",
        "# Root",
    ), "The root file must be selected when docs is absent."
    assert cached.payload["freshness"] == "cached", (
        "The second read must reuse the document."
    )
    assert refreshed.payload["markdown"] == "# Updated docs", (
        "Refresh must bypass the cache."
    )
    assert transport.execute_graphql.call_count == 3, (
        "Only the explicit refresh makes another call."
    )


@pytest.mark.asyncio
async def test_missing_and_unavailable_roadmaps_have_distinct_status(
    roadmap_reader: Roadmaps,
) -> None:
    """Absent paths return 404 while a failed GitHub read returns 503."""
    missing = mock.AsyncMock(
        execute_graphql=mock.AsyncMock(
            side_effect=[roadmap_frame(None), roadmap_frame(None)]
        )
    )
    unavailable = mock.AsyncMock(
        execute_graphql=mock.AsyncMock(side_effect=TimeoutError("GitHub timed out"))
    )
    absent = await roadmap_reader.read(
        typ.cast("GitHubAppTransport", missing), "a/b", refresh=False
    )
    failed = await roadmap_reader.read(
        typ.cast("GitHubAppTransport", unavailable), "a/b", refresh=False
    )
    assert absent.status_code == 404, "A repository with no roadmap has no document."
    assert failed.status_code == 503, "A transport failure must remain distinguishable."
    assert absent.payload == failed.payload == {}, (
        "Neither failure may carry stale roadmap text."
    )
