"""Exercise global ranking bounds separately from the page transport."""

import msgspec
import pytest

from ishiban.mcp_contract import ToolError
from ishiban.mcp_portfolio_pages import PortfolioPages
from ishiban.mcp_portfolio_policy import request_from_frame
from ishiban.mcp_portfolio_response import MAX_OUTPUT_BYTES, PortfolioResult
from ishiban.roadmap_unlocks import (
    MAX_PORTFOLIO_TASKS,
    Impact,
    portfolio_edge_limit,
)

_REQUEST = request_from_frame({"workspaceId": "ws", "repository": "team/app"})


@pytest.mark.parametrize(("tasks", "edges"), [(8192, 2048), (2048, 8192)])
def test_increased_inventory_keeps_the_original_traversal_budget(
    tasks: int, edges: int
) -> None:
    """Sparse portfolios may grow without increasing worst-case graph walks."""
    assert MAX_PORTFOLIO_TASKS == 8192, "Allow sixteen full source graphs."
    assert portfolio_edge_limit(tasks) == edges, "Preserve the graph walk budget."


def _ranking(*names: str) -> PortfolioResult:
    """Build a sparse result with one score per supplied identity.

    Returns
    -------
    PortfolioResult
        Only the response serializer sees these synthetic keys.
    """
    return PortfolioResult(
        "ws",
        "team/app",
        "head",
        "Immediate",
        1,
        [],
        {
            "scores": {name: Impact() for name in names},
            "leaders": [],
            "outlook": "Immediate",
        },
    )


@pytest.mark.asyncio
async def test_cursor_expiry_is_absolute() -> None:
    """Reading the last page does not renew the snapshot lease."""
    now = 0.0
    pages = PortfolioPages(clock=lambda: now)
    first = await pages.start(_REQUEST, 1, _ranking("a", "b"))
    cursor = first["nextCursor"]
    now = 299.9
    assert pages.resume(_REQUEST, 1, cursor)["nextCursor"] is None, (
        "A cursor is usable before expiry."
    )
    now = 300.0
    with pytest.raises(ToolError, match="expired"):
        pages.resume(_REQUEST, 1, cursor)


@pytest.mark.asyncio
async def test_only_four_multi_page_rankings_are_retained() -> None:
    """A new snapshot evicts the oldest without invalidating newer cursors."""
    pages = PortfolioPages()
    results = [await pages.start(_REQUEST, 1, _ranking("a", str(i))) for i in range(5)]
    with pytest.raises(ToolError, match="expired"):
        pages.resume(_REQUEST, 1, results[0]["nextCursor"])
    for i, first in enumerate(results[1:], start=1):
        last = pages.resume(_REQUEST, 1, first["nextCursor"])
        assert last["scores"] == {str(i): msgspec.to_builtins(Impact())}, (
            "Cursors select their own snapshot."
        )


@pytest.mark.asyncio
async def test_pages_shrink_to_fit_escaped_output() -> None:
    """A complete ranking can exceed one MiB while each page stays usable."""
    pages = PortfolioPages()
    names = ('"' * 300_000, "é" * 300_000)
    ranking = _ranking(*names)
    with pytest.raises(ToolError, match="pageSize"):
        await pages.start(_REQUEST, None, ranking)
    first = await pages.start(_REQUEST, 128, ranking)
    last = pages.resume(_REQUEST, 128, first["nextCursor"])
    for page, name in zip((first, last), names, strict=True):
        assert len(msgspec.json.encode(page)) <= MAX_OUTPUT_BYTES, "Bound every page."
        assert page["scores"] == {name: msgspec.to_builtins(Impact())}, (
            "Do not split or drop an identity."
        )
    assert last["nextCursor"] is None, "End at the final score."


@pytest.mark.asyncio
async def test_rejects_excess_snapshot_and_indivisible_results() -> None:
    """Reject before exposing any prefix of a ranking that cannot be paged."""
    pages = PortfolioPages()
    with pytest.raises(ToolError, match="page limit"):
        await pages.start(_REQUEST, 1, _ranking("a" * MAX_OUTPUT_BYTES))
    names = [str(index) + "z" * 950_000 for index in range(9)]
    with pytest.raises(ToolError, match="eight MiB"):
        await pages.start(_REQUEST, 1, _ranking(*names))
