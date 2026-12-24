"""Check event acknowledgement and the policy modules' imports."""

import ast
import pathlib
from unittest import mock

import pytest

from ishiban.roadmap_collection import RECHECK_SECONDS, Changes, RoadmapCollection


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
        "enum",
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
    collection.retire(lambda name: name == repo)
    await collection.check(repo, 4 + RECHECK_SECONDS)
    assert publisher.await_count == 5, "Recheck after expiry and relinking."
