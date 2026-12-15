"""Tests for the closed set of roadmap revisions and the copy each one keeps."""

import asyncio
import itertools
import json
import pathlib
import tempfile
import typing as typ
from unittest import mock

import pytest
from falcon import asgi, testing
from hypothesis import given, settings
from hypothesis import strategies as st
from studio_support import linked_reader, studio_service

from ishiban.roadmap_resolution import (
    RoadmapKey,
    RoadmapRevision,
    RoadmapSource,
    UnknownRevisionError,
)
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_roadmaps import SharedPublications
from ishiban.studio_api import mount_studio
from ishiban.studio_roadmap_github import decode_revision
from tests import studio_roadmap_support as support

_REPOSITORIES = ("a/b", "a/c")
_CHECKED_AT = "2026-12-15T10:00:00Z"


@pytest.mark.parametrize(
    "release",
    [
        {"tagName": " ", "tagCommit": {"oid": support.FIRST_COMMIT}},
        {"tagName": "v1.0", "tagCommit": None},
        {"tagName": "v1.0", "tagCommit": {"oid": "v1.0"}},
    ],
    ids=["empty-tag", "no-commit", "malformed-commit"],
)
def test_unusable_release_is_rejected(release: dict[str, object]) -> None:
    """A release must name both a tag and a full commit."""
    repo = {"nameWithOwner": "a/b", "object": release}
    body = json.dumps({"data": {"repository": repo}}).encode()
    with pytest.raises(ValueError, match="release"):
        decode_revision(body, "a/b", RoadmapRevision.RELEASE)


def test_absent_main_is_no_revision() -> None:
    """A repository without a main branch has nothing to read there."""
    body = support.head_frame(None).body
    assert decode_revision(body, "a/b", RoadmapRevision.MAIN) is None, (
        "An absent ref is absence, not malformed evidence."
    )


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


async def _stored_text(
    root: pathlib.Path, saves: list[tuple[str, RoadmapRevision]]
) -> dict[tuple[str, RoadmapRevision], str]:
    """Save a text that names each pair, then look every pair up.

    Returns
    -------
    dict
        The text found for each repository and revision that has a row.
    """
    store = RemoteCacheStore(root)
    await store.initialize()
    found = {}
    try:
        await support.link_repository(store, *_REPOSITORIES)
        for repository, revision in saves:
            source = RoadmapSource("roadmap.md", "abc", f"{repository} {revision}")
            # One commit for every row, so that only the pair can tell them apart.
            key = RoadmapKey(repository, support.FIRST_COMMIT, "digest")
            await SharedPublications(store, _CHECKED_AT, revision).save(key, source)
        for repository, revision in itertools.product(_REPOSITORIES, RoadmapRevision):
            key = RoadmapKey(repository, support.FIRST_COMMIT, "digest")
            rows = SharedPublications(store, _CHECKED_AT, revision)
            cached = await rows.lookup(key)
            if cached is not None and cached.source is not None:
                found[repository, revision] = cached.source.markdown
    finally:
        await store.close()
    return found


@settings(max_examples=15, deadline=None)
@given(
    saves=st.lists(
        st.tuples(
            st.sampled_from(_REPOSITORIES), st.sampled_from(list(RoadmapRevision))
        ),
        max_size=8,
    )
)
def test_copies_are_keyed_by_repository_and_revision(
    saves: list[tuple[str, RoadmapRevision]],
) -> None:
    """For any order of saves, a row answers only for the pair that made it."""
    with tempfile.TemporaryDirectory() as root:
        found = asyncio.run(_stored_text(pathlib.Path(root), saves))
    assert found == {pair: " ".join(pair) for pair in saves}, "Borrow no copy."
