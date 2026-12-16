"""Check event acknowledgement and publication policy without infrastructure."""

import ast
import pathlib
from unittest import mock

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ishiban.roadmap_collection import RECHECK_SECONDS, Changes, RoadmapCollection
from ishiban.roadmap_resolution import (
    CachedRoadmap,
    ExportOutcome,
    ResolutionPorts,
    RoadmapKey,
    RoadmapRef,
    RoadmapSource,
)


@pytest.mark.parametrize("module", ["roadmap_collection", "roadmap_resolution"])
def test_roadmap_domain_dependencies_point_inwards(module: str) -> None:
    """Reject direct framework, storage, transport, process and clock dependencies."""
    source = pathlib.Path(__file__).parents[1] / "ishiban" / f"{module}.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    imports = {
        name.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for name in node.names
    }
    imports.update(
        node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    )
    assert imports <= {
        "typing",
        "dataclasses",
        "collections.abc",
        "ishiban.roadmap_collection",
    }, "Infrastructure belongs outside roadmap policy."


@pytest.mark.asyncio
async def test_failed_publication_preserves_the_previous_validator() -> None:
    """Retry a failed change, deduplicate redelivery and cover missed events."""
    push = Changes("two", ("123",))
    feed = mock.AsyncMock()
    feed.changes = mock.AsyncMock(
        side_effect=[Changes("one", ()), push, push, push, None]
    )
    publisher = mock.AsyncMock(side_effect=[True, False, True, True, True])
    collection = RoadmapCollection(feed, publisher)
    repo = "a/b"
    results = [await collection.check(repo, now) for now in range(6)]
    assert results == [True, True, False, True, True, True], "Retry only failed work."
    assert feed.changes.await_args_list == [
        mock.call(repo, tag) for tag in (None, "one", "one", "two", "two")
    ], "Only confirmed changes may advance the validator."
    assert publisher.await_count == 3, "Redelivery must not rebuild."
    await collection.check(repo, 3 + RECHECK_SECONDS)
    collection.retain(set())
    await collection.check(repo, 4 + RECHECK_SECONDS)
    assert publisher.await_count == 5, "Recheck after expiry and relinking."


@pytest.mark.asyncio
@given(oid=st.binary(min_size=20, max_size=20).map(bytes.hex))
async def test_resolution_pins_both_paths_to_the_checked_head(oid: str) -> None:
    """A transient renderer must leave the previous publication intact."""
    publications = mock.AsyncMock()
    publications.lookup = mock.AsyncMock(return_value=None)
    source = RoadmapSource("roadmap.md", "blob", "# Plan")
    text = mock.AsyncMock(side_effect=[None, source])
    render = mock.AsyncMock(return_value=ExportOutcome(None, is_final=False))
    ports = ResolutionPorts(
        mock.AsyncMock(return_value=RoadmapRef("head", oid)), text, publications, render
    )
    result = await ports.resolve("a/b", "binary", refresh=True)
    key = RoadmapKey("a/b", oid, "binary")
    assert text.await_args_list == [
        mock.call(key, "docs/roadmap.md"),
        mock.call(key, "roadmap.md"),
    ], "Never follow a moving ref while resolving fallback paths."
    assert result.source == source, "Retain the text for preview."
    assert not result.is_final, "A timed-out render needs another attempt."
    publications.save.assert_not_awaited()


@pytest.mark.asyncio
async def test_confirmed_absence_requires_no_source_or_export() -> None:
    """A recent negative result is distinct from a cold cache."""
    cache = mock.AsyncMock()
    cache.recent = mock.AsyncMock(
        return_value=CachedRoadmap(None, RoadmapRef("head", "a" * 40))
    )
    head = mock.AsyncMock()
    ports = ResolutionPorts(head, mock.AsyncMock(), cache, None)
    result = await ports.resolve("a/b", "binary", refresh=False)
    assert result.source is None, "A missing roadmap remains absent."
    head.assert_not_awaited()
