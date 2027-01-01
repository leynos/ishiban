"""Exercise bounded, snapshot-stable pages of roadmap portfolio rankings."""

import typing as typ
from http import HTTPStatus

import pytest
from test_mcp_portfolio import _SCOPE, _publication, _service

from ishiban.mcp_contract import ToolError
from ishiban.roadmap_summary import ExternalSelector, RoadmapNode
from ishiban.studio_service import StudioResponse

if typ.TYPE_CHECKING:
    from unittest import mock

    from ishiban.mcp_contract import Frame, Tool

_UNPAGED_KEYS = (
    "workspaceId",
    "repository",
    "revision",
    "outlook",
    "coverage",
    "scores",
    "leaders",
    "unverifiedTasks",
)


def _paged_tool() -> tuple[mock.Mock, Tool]:
    """Build five scores and three unverified tasks in source order.

    Returns
    -------
    tuple
        The recording service and its bound portfolio tool.
    """
    tasks = tuple(
        RoadmapNode(
            number=f"1.1.{index}",
            external_requires=(ExternalSelector("unknown", "2.1.1"),)
            if index <= 3
            else (),
        )
        for index in range(1, 6)
    )
    publication = _publication("1", *tasks)
    return _service(current=publication)


@pytest.mark.asyncio
async def test_pages_reconstruct_unpaged_result_without_new_reads() -> None:
    """Page scores and uncertainty independently from one ranked snapshot."""
    _, unpaged_tool = _paged_tool()
    expected = await unpaged_tool.invoke(_SCOPE)
    assert set(expected) == set(_UNPAGED_KEYS), (
        "The original unpaged response keeps its exact shape."
    )

    service, tool = _paged_tool()
    first = await tool.invoke({**_SCOPE, "pageSize": 1})
    assert len(typ.cast("dict[str, object]", first["scores"])) == 1, (
        "A score page honours its own page size."
    )
    assert len(typ.cast("list[str]", first["unverifiedTasks"])) == 1, (
        "The uncertainty lane is paged separately."
    )
    assert isinstance(first["nextCursor"], str), "The first page has a successor."
    service.get_repositories.reset_mock()
    service.get_roadmap.reset_mock()

    pages = [first]
    cursor = first["nextCursor"]
    while cursor is not None:
        page = await tool.invoke({**_SCOPE, "pageSize": 1, "cursor": cursor})
        pages.append(page)
        assert len(typ.cast("dict[str, object]", page["scores"])) <= 1, (
            "Never spill scores into the following page."
        )
        assert len(typ.cast("list[str]", page["unverifiedTasks"])) <= 1, (
            "Never spill unverified tasks into the following page."
        )
        assert page["leaders"] == first["leaders"], "Every page has global leaders."
        assert page["coverage"] == first["coverage"], "Every page has coverage."
        cursor = page["nextCursor"]

    assert pages[-1]["nextCursor"] is None, "The final page ends explicitly."
    scores = {
        key: value
        for page in pages
        for key, value in typ.cast("dict[str, object]", page["scores"]).items()
    }
    assert scores == expected["scores"], "Paging preserves every score."
    assert [
        name
        for page in pages
        for name in typ.cast("list[str]", page["unverifiedTasks"])
    ] == expected["unverifiedTasks"], "Paging preserves every uncertainty marker once."
    service.get_repositories.assert_not_awaited()
    service.get_roadmap.assert_not_awaited()


@pytest.mark.asyncio
async def test_mutating_a_returned_page_does_not_change_following_pages() -> None:
    """A caller cannot alter the cached snapshot through returned JSON."""
    _, tool = _paged_tool()
    first = await tool.invoke({**_SCOPE, "pageSize": 1})
    cursor = first["nextCursor"]
    baseline = await tool.invoke({**_SCOPE, "pageSize": 1, "cursor": cursor})
    typ.cast("dict[str, object]", first["scores"]).clear()
    typ.cast("list[object]", first["leaders"]).clear()
    typ.cast("list[object]", first["unverifiedTasks"]).clear()
    again = await tool.invoke({**_SCOPE, "pageSize": 1, "cursor": cursor})
    assert again == baseline, "Return detached page values on each invocation."


@pytest.mark.asyncio
@pytest.mark.parametrize("page_size", [0, 129, True, 1.5, "1", None])
async def test_page_size_must_be_an_integer_in_range(page_size: object) -> None:
    """Reject noninteger and out-of-range bounds before any service call."""
    service, tool = _paged_tool()
    with pytest.raises(ToolError) as error:
        await tool.invoke({**_SCOPE, "pageSize": page_size})
    assert error.value.status == HTTPStatus.BAD_REQUEST, (
        "Invalid page sizes are client errors."
    )
    service.get_repositories.assert_not_awaited()
    service.get_roadmap.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("page_size", [1, 128])
async def test_page_size_accepts_both_edges(page_size: int) -> None:
    """Both documented inclusive page-size limits remain usable."""
    _, tool = _paged_tool()
    result = await tool.invoke({**_SCOPE, "pageSize": page_size})
    assert len(typ.cast("dict[str, object]", result["scores"])) <= page_size, (
        "The selected page limit applies to scores."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"workspaceId": "other"},
        {"repository": "acme/other"},
        {"revision": "main"},
        {"outlook": "Ambitious"},
        {"pageSize": 2},
        {"pageSize": None},
    ],
)
async def test_cursor_is_bound_to_original_selection(change: Frame) -> None:
    """A cursor cannot be replayed under a changed request or page size."""
    service, tool = _paged_tool()
    first = await tool.invoke({**_SCOPE, "pageSize": 1})
    service.get_repositories.reset_mock()
    service.get_roadmap.reset_mock()
    with pytest.raises(ToolError):
        await tool.invoke({
            **_SCOPE,
            "pageSize": 1,
            "cursor": first["nextCursor"],
            **change,
        })
    service.get_repositories.assert_not_awaited()
    service.get_roadmap.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("cursor", ["0" * 32, "garbage", "", True, 1, None])
async def test_invalid_cursor_never_triggers_fresh_reads(cursor: object) -> None:
    """Malformed and unknown cursors fail closed without a provider call."""
    service, tool = _paged_tool()
    with pytest.raises(ToolError):
        await tool.invoke({**_SCOPE, "pageSize": 1, "cursor": cursor})
    service.get_repositories.assert_not_awaited()
    service.get_roadmap.assert_not_awaited()


def _cached_rows(repo_count: int, tasks_per_repo: int) -> list[Frame]:
    """Create sparse linked graphs at the per-repository task bound.

    Returns
    -------
    list
        Accessible repository rows with independent task identities.
    """
    return [
        {
            "repository": f"acme/library-{repo}",
            "accessStatus": "accessible",
            "roadmapGraph": {
                "groups": {},
                "tasks": [
                    {
                        "number": f"1.1.{task}",
                        "state": "open",
                        "requires": [],
                        "external_requires": [],
                    }
                    for task in range(1, tasks_per_repo + 1)
                ],
            },
        }
        for repo in range(repo_count)
    ]


def _large_tool(
    repo_count: int, tasks_per_repo: int, *, selected_count: int = 1
) -> tuple[mock.Mock, Tool]:
    """Bind many cached repositories to one small selected publication.

    Returns
    -------
    tuple
        A recording service and its portfolio tool.
    """
    selected = _publication(
        "1", *(RoadmapNode(number=f"1.1.{i}") for i in range(1, selected_count + 1))
    )
    service, tool = _service(current=selected)
    service.get_repositories.return_value = StudioResponse({
        "workspaceId": "ws-1",
        "repositories": [
            {"repository": "acme/app", "accessStatus": "accessible"},
            *_cached_rows(repo_count, tasks_per_repo),
        ],
    })
    return service, tool


@pytest.mark.asyncio
async def test_sparse_portfolio_beyond_old_task_limit_pages_from_cache() -> None:
    """More than 2,048 linked tasks fit when their sparse scores are paged."""
    service, tool = _large_tool(5, 512)
    result = await tool.invoke({**_SCOPE, "pageSize": 128})
    assert result["coverage"] == 6, "Count selected and five cached sources."
    assert len(typ.cast("dict[str, object]", result["scores"])) == 128, (
        "Return only the requested score page."
    )
    assert result["nextCursor"] is not None, "The remaining scores stay cached."
    service.get_roadmap.assert_awaited_once()


@pytest.mark.asyncio
async def test_portfolio_above_new_task_bound_is_refused() -> None:
    """The 8,192-task ceiling still limits aggregate linked evidence."""
    _, tool = _large_tool(16, 512)
    with pytest.raises(ToolError) as error:
        await tool.invoke({**_SCOPE, "pageSize": 128})
    assert error.value.status == HTTPStatus.REQUEST_ENTITY_TOO_LARGE, (
        "The selected task makes 8,193 tasks and must be refused."
    )


@pytest.mark.asyncio
async def test_exact_inventory_ceiling_returns_every_score() -> None:
    """Walk all sixteen full graphs at the inclusive inventory boundary."""
    service, tool = _large_tool(15, 512, selected_count=512)
    args: Frame = {**_SCOPE, "pageSize": 128}
    identities: set[str] = set()
    for _ in range(64):
        page = await tool.invoke(args)
        identities.update(typ.cast("dict[str, object]", page["scores"]))
        if page["nextCursor"] is None:
            break
        args["cursor"] = page["nextCursor"]
    assert len(identities) == 8192, "Every task at the limit has a distinct score."
    assert page["nextCursor"] is None, "Finish on the 64th full page."
    service.get_repositories.assert_awaited_once()
    service.get_roadmap.assert_awaited_once()
