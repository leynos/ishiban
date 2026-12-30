"""Protect cached graphs and agent-supplied unlocks before expensive work."""

from unittest import mock

import pytest

from ishiban import roadmap_portfolio_cached as cached
from ishiban.roadmap_portfolio_models import MAX_GRAPH_EDGES
from ishiban.roadmap_unlocks import OpenTask, rank_unlocks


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
