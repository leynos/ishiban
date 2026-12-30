"""Check MCP parity for the bounded issue prerequisite catalogue."""

import typing as typ
from unittest import mock

import pytest
from falcon import asgi, testing

from ishiban.mcp_studio import studio_tools
from ishiban.studio_api import mount_studio
from ishiban.studio_responses import ReadableRepositories, StudioResponse
from ishiban.studio_service import StudioService, StudioServiceConfig

if typ.TYPE_CHECKING:
    import pathlib

    from ishiban.mcp_contract import Tool


def _open_pr_tool(studio: StudioService) -> Tool:
    """Find the one MCP tool under test in the Studio catalogue.

    Returns
    -------
    Tool
        The open pull-request tool.
    """
    return next(
        tool
        for tool in studio_tools(studio, None, "ws-1")
        if tool.name == "studio_open_pull_requests"
    )


@pytest.mark.asyncio
async def test_open_pr_tool_forwards_refresh_and_returns_freshness() -> None:
    """The MCP read uses Studio's same repository and refresh semantics."""
    studio = mock.Mock()
    studio.get_open_pull_requests = mock.AsyncMock(
        return_value=StudioResponse({
            "repository": "a/b",
            "pullRequests": [],
            "isTruncated": False,
        })
    )
    app = asgi.App()
    mount_studio(app, studio)
    async with testing.ASGIConductor(app) as client:
        response = await client.get("/api/v1/studio/pull-requests?repo=a/b&refresh=1")
        rejected = await client.post("/api/v1/studio/pull-requests", json={})
    assert response.status_code == 200, "The read route is available."
    assert response.json["pullRequests"] == [], "Return the scoped PR list."
    assert rejected.status_code == 405, "The catalogue has no write route."
    studio.get_open_pull_requests.assert_awaited_once_with("a/b", force_refresh=True)
    studio.get_open_pull_requests.reset_mock()
    tool = _open_pr_tool(studio)
    result = await tool.invoke({"repo": "a/b", "refresh": True})
    studio.get_open_pull_requests.assert_awaited_once_with("a/b", force_refresh=True)
    assert result["result"] == "found", "Preserve the service result."
    assert result["pullRequests"] == response.json["pullRequests"], (
        "Expose the same list as the browser."
    )
    assert result["isTruncated"] is False, "Report a complete empty list."


@pytest.mark.asyncio
async def test_open_pr_tool_refuses_unlinked_repo_before_catalogue_read(
    tmp_path: pathlib.Path,
) -> None:
    """MCP cannot reach the provider for a repository outside workspace links."""
    service = StudioService(StudioServiceConfig("ws-1", "leynos", tmp_path / "cache"))
    with (
        mock.patch.object(service, "_linked", new_callable=mock.AsyncMock) as linked,
        mock.patch.object(
            service._open_prs, "read", new_callable=mock.AsyncMock
        ) as read,
    ):
        linked.return_value = ReadableRepositories(frozenset(), None, None)
        try:
            tool = _open_pr_tool(service)
            result = await tool.invoke({"repo": "a/b", "refresh": True})
            assert result == {
                "result": "absent",
                "repository": "a/b",
                "pullRequests": [],
            }, "Do not expose unlinked repository PRs."
            read.assert_not_awaited()
        finally:
            await service.close()
