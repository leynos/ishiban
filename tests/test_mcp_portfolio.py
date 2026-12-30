"""Check evidence-derived roadmap portfolio tools against the GIST rules."""

import asyncio
import typing as typ
from http import HTTPStatus
from unittest import mock

import msgspec
import pytest
from hypothesis import given
from hypothesis import strategies as st
from test_mcp_studio import _expect_tool_error, _studio_mock

from ishiban.mcp_portfolio import portfolio_tool
from ishiban.mcp_portfolio_response import (
    PortfolioResult,
    encoded_result_size,
    result_frame,
)
from ishiban.roadmap_picker import picker_fields
from ishiban.roadmap_portfolio import (
    export_is_bounded,
    graph_from_publication,
    open_range,
)
from ishiban.roadmap_portfolio_models import MAX_GRAPH_TASKS
from ishiban.roadmap_resolution import RoadmapRevision
from ishiban.roadmap_summary import ExternalSelector, Publication, RoadmapNode
from ishiban.roadmap_unlocks import OpenTask, rank_unlocks
from ishiban.studio_roadmap import RoadmapRead
from ishiban.studio_service import StudioResponse, StudioService

if typ.TYPE_CHECKING:
    from ishiban.mcp_contract import Tool

_SCOPE: dict[str, object] = {"workspaceId": "ws-1", "repository": "acme/app"}


def _publication(phase: str, *tasks: RoadmapNode) -> Publication:
    """Build a numbered phase with one step.

    Returns
    -------
    Publication
        A source for both the picker and explicit revision reads.
    """
    step = RoadmapNode(number=f"{phase}.1", tasks=tasks)
    return Publication((RoadmapNode(number=phase, steps=(step,)),))


_LIBRARY = _publication("2", RoadmapNode(number="2.1.1"))
_APP = _publication(
    "1",
    RoadmapNode(number="1.1.1", external_requires=(ExternalSelector("lib", "2.1.1"),)),
    RoadmapNode(number="1.1.2", requires=("1.1.1",)),
)


def _service(
    *libraries: str, release: Publication = _LIBRARY, access: str = "accessible"
) -> tuple[mock.Mock, Tool]:
    """Use production picker payloads for cached default branches.

    Returns
    -------
    tuple
        The recording service and its bound operation.
    """
    rows = [
        {
            "repository": name,
            "accessStatus": "accessible",
            **picker_fields(_LIBRARY, None),
        }
        for name in libraries
    ]
    rows.append({"repository": "acme/app", "accessStatus": access})
    service = _studio_mock()
    service.get_repositories.return_value = StudioResponse({
        "workspaceId": "ws-1",
        "repositories": rows,
    })
    service.get_roadmap.side_effect = [
        RoadmapRead(
            "found", {"export": msgspec.json.decode(msgspec.json.encode(publication))}
        )
        for publication in (_APP, release)
    ]
    return service, portfolio_tool(typ.cast("StudioService", service))


@pytest.mark.asyncio
async def test_linked_evidence() -> None:
    """Use the selected document and cached default graph for readiness."""
    service, tool = _service("acme/lib")
    result = await tool.invoke(_SCOPE)
    scores = typ.cast("dict[str, dict[str, object]]", result["scores"])
    assert tool.name == "roadmap_portfolio", "Expose the stable portfolio tool name."
    assert scores["acme/lib/2.1.1"]["immediate"] == ["acme/app/1.1.1"], (
        "The upstream task unlocks the directly dependent task."
    )
    assert scores["acme/lib/2.1.1"]["later"] == ["acme/app/1.1.2"], (
        "Local requirements propagate through the cached graph."
    )
    assert result["unverifiedTasks"] == [], "Known evidence stays verified."
    service.get_repositories.assert_awaited_once_with()
    expected_reads = [
        mock.call("acme/app", refresh=False, revision=RoadmapRevision.HEAD),
        mock.call("acme/lib", refresh=False, revision=RoadmapRevision.MAIN),
    ]
    assert service.get_roadmap.await_args_list == expected_reads, (
        "Read the selected head and upstream main without forced refresh."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("libraries", [(), ("acme/lib", "other/lib")])
async def test_unresolved_binding(libraries: tuple[str, ...]) -> None:
    """Never guess a dependency when its name cannot bind uniquely."""
    service, tool = _service(*libraries)
    result = await tool.invoke(_SCOPE)
    assert "acme/app/1.1.1" in typ.cast("list[str]", result["unverifiedTasks"]), (
        "Missing and ambiguous evidence marks the consumer unverified."
    )
    assert service.get_roadmap.await_count == 1, "Avoid guessing the upstream."


@pytest.mark.asyncio
@pytest.mark.parametrize("done", [True, False])
async def test_release_pin(*, done: bool) -> None:
    """An immutable release can establish completion only for closed tasks."""
    task = RoadmapNode(number="2.1.1", state="done" if done else "open")
    service, tool = _service("acme/lib", release=_publication("2", task))
    result = await tool.invoke({**_SCOPE, "upstreamRevisions": {"acme/lib": "release"}})
    expected = [] if done else ["acme/app/1.1.1"]
    assert result["unverifiedTasks"] == expected, "Respect release completion."
    service.get_roadmap.assert_awaited_with(
        "acme/lib", refresh=False, revision=RoadmapRevision.RELEASE
    )


@pytest.mark.asyncio
async def test_scope() -> None:
    """Reject foreign workspaces and inaccessible repositories before reads."""
    service, tool = _service(access="not_installed")
    await _expect_tool_error(
        tool,
        {**_SCOPE, "workspaceId": "other"},
        HTTPStatus.CONFLICT,
        "Workspace selection changed.",
    )
    await _expect_tool_error(
        tool,
        _SCOPE,
        HTTPStatus.NOT_FOUND,
        "Repository is not available in this workspace.",
    )
    service.get_roadmap.assert_not_awaited()


def test_external_source_ranges_preserve_open_details_in_source_order() -> None:
    """Resolve inclusive ranges through numbered details without guessing order."""
    publication = Publication(
        phases=(
            RoadmapNode(
                number="2",
                steps=(
                    RoadmapNode(
                        number="2.1",
                        tasks=(
                            RoadmapNode(
                                number="2.1.1",
                                details=(
                                    RoadmapNode(number="2.1.1.1"),
                                    RoadmapNode(number="2.1.1.2"),
                                ),
                            ),
                            RoadmapNode(number="2.1.2"),
                        ),
                    ),
                ),
            ),
        )
    )
    graph = graph_from_publication(publication)

    assert graph is not None, "The structured source has unique numbered anchors."
    assert open_range(graph, "2.1.1.1", "2.1.2") == (
        "2.1.1.1",
        "2.1.1.2",
        "2.1.2",
    ), "Include open details and tasks in their source order."


def test_bound_graph_work_independently_of_prose() -> None:
    """Ignore long task prose while rejecting excessive graph cardinality."""
    task = {"number": "1.1.1", "entries": ["Evidence " * 100]}
    tasks = [task]
    payload = {"phases": [{"steps": [{"tasks": tasks}]}]}
    assert export_is_bounded(payload), "Prose is outside the dependency graph."
    tasks.extend([task] * MAX_GRAPH_TASKS)
    assert not export_is_bounded(payload), "Reject too many tasks before scoring."


@pytest.mark.asyncio
async def test_failed_upstream_joins_siblings() -> None:
    """A failed upstream read cannot leave another project running."""
    selectors = tuple(ExternalSelector(name, "2.1.1") for name in ("lib", "extra"))
    app = _publication("1", RoadmapNode(number="1.1.1", external_requires=selectors))
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def read(name: str, **_options: object) -> RoadmapRead:
        """Block one sibling until the other fails.

        Returns
        -------
        RoadmapRead
            A structured document for the selected repository.

        Raises
        ------
        RuntimeError
            For the failing upstream.
        """
        if name == "acme/app":
            return RoadmapRead(
                "found", {"export": msgspec.json.decode(msgspec.json.encode(app))}
            )
        if name == "acme/lib":
            await started.wait()
            raise RuntimeError
        started.set()
        try:
            await asyncio.sleep(5)
        finally:
            stopped.set()
        return RoadmapRead("missing")

    service, tool = _service("acme/lib", "acme/extra")
    service.get_roadmap.side_effect = read
    async with asyncio.timeout(2):
        with pytest.raises((ExceptionGroup, RuntimeError)):
            await tool.invoke(_SCOPE)
    assert stopped.is_set(), "Join all started reads before propagating failure."


@given(st.lists(st.text(max_size=32), max_size=12, unique=True))
def test_score_size_includes_escaping(names: list[str]) -> None:
    """Count encoded bytes correctly for empty, escaped and multibyte labels."""
    tasks = [
        OpenTask(
            name,
            frozenset(names[:1]) if index else frozenset(),
            unverified=index % 3 == 2,
        )
        for index, name in enumerate(names)
    ]
    result = PortfolioResult(
        "ws", "a/b", "main", "Immediate", 1, tasks, rank_unlocks(tasks, "Immediate")
    )
    size = len(msgspec.json.encode(result_frame(result)))
    assert encoded_result_size(result) == size, "Measure the actual JSON payload."


def _group_tool(parent_count: int, consumer_count: int) -> Tool:
    """Build a tool whose displayed step waits on every task of the first.

    Returns
    -------
    Tool
        A bound portfolio operation with one selector per consumer.
    """
    parents = tuple(RoadmapNode(number=f"2.0.{i}") for i in range(1, parent_count + 1))
    consumers = tuple(
        RoadmapNode(number=f"2.1.{i}", requires=("2.0",))
        for i in range(1, consumer_count + 1)
    )
    steps = (
        RoadmapNode(number="2.0", tasks=parents),
        RoadmapNode(number="2.1", tasks=consumers),
    )
    publication = Publication((RoadmapNode(number="2", steps=steps),))
    service, tool = _service()
    service.get_roadmap.side_effect = [
        RoadmapRead(
            "found", {"export": msgspec.json.decode(msgspec.json.encode(publication))}
        )
    ]
    return tool


@pytest.mark.asyncio
async def test_excess_expansion_stops_before_scoring() -> None:
    """With 512 tasks, 65,536 expanded edges double the traversal budget."""
    await _expect_tool_error(
        _group_tool(256, 256),
        _SCOPE,
        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
        "Too many roadmap dependency edges.",
    )


@pytest.mark.asyncio
async def test_expanded_group_matches_browser() -> None:
    """Mirror the viewer's Ikarean ranking for 65 selectors and 8,320 edges."""
    tool = _group_tool(128, 65)
    result = await tool.invoke({**_SCOPE, "outlook": "Ikarean"})
    expected = {
        "immediate": [],
        "later": [],
        "shared": [
            {"id": f"acme/app/2.1.{i}", "credit": 0.5**127} for i in range(1, 66)
        ],
        "score": 65 * 0.5**127,
    }
    assert result["scores"] == dict.fromkeys(
        (f"acme/app/2.0.{i}" for i in range(1, 129)), expected
    ), "Every parent shares all consumers with the other 127 parents."
    assert result["leaders"] == [
        {"id": f"acme/app/2.0.{suffix}", **expected}
        for suffix in (1, 10, 100, 101, 102)
    ], "The browser breaks equal scores by qualified name."


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (
            ["bar", "Zoo", "cat", "Foo", "Alpha", "bee"],
            ["Alpha", "Foo", "Zoo", "bar", "bee"],
        ),
        (["\U00010000", "\ue000"], ["\ue000", "\U00010000"]),
    ],
    ids=["mixed-case-cutoff", "supplementary"],
)
def test_leader_ties_match_browser_code_point_order(
    names: list[str], expected: list[str]
) -> None:
    """Mirror the browser's five-place cutoff and Unicode ordering."""
    tasks: list[OpenTask] = []
    for name in names:
        root = f"acme/{name}/1.1.1"
        tasks.extend([
            OpenTask(root, frozenset(), unverified=False),
            OpenTask(f"acme/{name}/1.1.2", frozenset({root}), unverified=False),
        ])
    leaders = rank_unlocks(tasks, "Immediate")["leaders"]
    assert [(name, impact.score) for name, impact in leaders] == [
        (f"acme/{name}/1.1.1", 1) for name in expected
    ], "Use case-sensitive Unicode code point order before taking five leaders."
