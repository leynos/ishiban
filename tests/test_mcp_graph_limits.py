"""Protect cached graphs and agent-supplied unlocks before expensive work."""

import typing as typ
from http import HTTPStatus
from unittest import mock

import pytest

from ishiban import roadmap_portfolio_cached as cached
from ishiban.roadmap_portfolio_models import MAX_GRAPH_EDGES
from ishiban.roadmap_unlocks import OpenTask, rank_unlocks
from tests.mcp_board_support import board_clients

if typ.TYPE_CHECKING:
    import pathlib


@pytest.mark.parametrize("field", ["requires", "external_requires"])
def test_reject_oversized_cache_before_decoding(field: str) -> None:
    """The last row exceeds the shared budget by just one selector."""
    first = {"number": "1", "state": "open", "requires": ["2"], "external_requires": []}
    second = {**first, "number": "2", "requires": [], field: ["1"] * MAX_GRAPH_EDGES}
    with mock.patch.object(
        cached, "_payload_task", wraps=cached._payload_task
    ) as parse:
        assert (
            cached.graph_from_payload({"tasks": [first, second], "groups": {}}) is None
        ), "Reject the complete oversized graph."
        parse.assert_not_called()


def test_limit_edges_across_unlock_tasks() -> None:
    """Many individually small waiting sets share one work budget."""
    waiting = frozenset(str(index) for index in range(256))
    tasks = [
        OpenTask(str(index), waiting, unverified=False)
        for index in range(MAX_GRAPH_EDGES // 256)
    ]
    assert not rank_unlocks(tasks, "Immediate")["leaders"], "Allow exactly the limit."
    tasks.append(OpenTask("extra", frozenset({"1"}), unverified=False))
    with pytest.raises(ValueError, match="edge"):
        rank_unlocks(tasks, "Immediate")


def test_cache_accepts_exact_edge_limit() -> None:
    """Spread a full graph across bounded rows without duplicate edges."""
    anchors = [str(i) for i in range(256)]
    tasks = [
        {
            "number": str(i + 256),
            "state": "open",
            "requires": anchors,
            "external_requires": [],
        }
        for i in range(MAX_GRAPH_EDGES // len(anchors))
    ]
    graph = cached.graph_from_payload({"tasks": tasks, "groups": {}})
    assert graph is not None, "Only graphs above the inclusive limit are refused."


@pytest.mark.asyncio
async def test_sdk_receives_edge_limit(tmp_path: pathlib.Path) -> None:
    """Expose the shared ranking error as a safe structured tool failure."""
    parents = [str(i) for i in range(256)]
    tasks = [
        {"id": str(i + 256), "waiting": parents, "isUnverified": False}
        for i in range(MAX_GRAPH_EDGES // len(parents))
    ]
    tasks.append({"id": "extra", "waiting": ["1"], "isUnverified": False})
    async with board_clients(tmp_path) as (client, _):
        result = await client.call_tool("roadmap_unlocks", {"tasks": tasks})
    assert result.isError, "Refuse the first excess edge."
    assert result.structuredContent == {
        "status": HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
        "message": "Too many roadmap dependency edges.",
    }, "Report the ranking limit without internals."
