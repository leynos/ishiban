"""Drive Studio, prompt editing and text previews through a real MCP client."""

import asyncio
import typing as typ
from unittest import mock

import msgspec
import pytest
from test_mcp_composer import _ISSUE_INPUT
from test_mcp_portfolio import _publication
from test_mcp_studio import _studio_mock

from ishiban.api import create_app
from ishiban.api_routes import AppConfig
from ishiban.roadmap_summary import RoadmapNode
from ishiban.studio_roadmap import RoadmapRead
from ishiban.studio_service import StudioResponse
from tests.loopback_support import served
from tests.mcp_support import client_at
from tests.storage_support import opened_store

if typ.TYPE_CHECKING:
    import pathlib

    from mcp import ClientSession


async def _result(
    client: ClientSession, name: str, /, **fields: object
) -> dict[str, typ.Any]:
    """Require an actual successful SDK tool response.

    Returns
    -------
    dict
        The discovered tool's structured result.
    """
    result = await client.call_tool(name, fields)
    assert not result.isError, (name, result.content)
    assert result.structuredContent, "Successful calls return structured content."
    return result.structuredContent


@pytest.mark.asyncio
async def test_studio_workflow(tmp_path: pathlib.Path) -> None:
    """Browse issue and roadmap data, save a template and render a command."""
    studio = _studio_mock()
    studio.get_repositories.return_value = StudioResponse({
        "workspaceId": "w1",
        "repositories": [{"repository": "a/b", "accessStatus": "accessible"}],
    })
    publication = _publication(
        "1", RoadmapNode(number="1.1.1"), RoadmapNode(number="1.1.2")
    )
    studio.get_roadmap.return_value = RoadmapRead(
        "found", {"export": msgspec.json.decode(msgspec.json.encode(publication))}
    )
    studio.close = mock.AsyncMock()
    config = AppConfig(
        studio_service=studio, config_directory=tmp_path, workspace_slug="workspace"
    )
    async with (
        opened_store(tmp_path) as store,
        served(create_app(store, config).with_mcp()) as origin,
        client_at(origin, asyncio.Event()) as client,
    ):
        await _result(client, "studio_repositories")
        await _result(client, "studio_issues", repo="a/b", q="Review")
        detail = await _result(client, "studio_issue_detail", repo="a/b", number=12)
        assert detail["issue"]["comments"][0]["body"] == "Review", (
            "Issue details include comments."
        )
        await _result(client, "studio_lody_catalogues")
        await _result(client, "studio_roadmap", repo="a/b", revision="main")
        await _result(client, "studio_plan", repo="a/b", plan="2.1.1")
        await _page_portfolio(client)
        issue = await _result(client, "studio.compose_issue_prompt", **_ISSUE_INPUT)
        command = await _result(
            client,
            "studio.render_lody_command",
            workspaceSlug="workspace",
            repository="leynos/ishiban",
            prompt=issue["prompt"],
        )
        assert issue["prompt"] in command["command"], (
            "The launch command carries the composed issue prompt."
        )
        await _edit_template(client)


async def _edit_template(client: ClientSession) -> None:
    """Round-trip one local template and reject a replay of the old revision."""
    bank = await _result(client, "roadmap_prompt_bank", repo="a/b")
    edit = {
        "type": "template",
        "workspaceId": "w1",
        "repo": "a/b",
        "revision": bank["revision"],
        "name": "Short",
        "source": "{{ task.number }}",
    }
    saved = await _result(client, "roadmap_prompt_save", **edit)
    stale = await client.call_tool("roadmap_prompt_save", edit)
    assert stale.isError, "Reject a save replayed with the previous bank revision."
    fields = {
        "source": saved["templates"]["Short"],
        "options": "",
        "references": None,
        "task": {
            "number": "2.1.1",
            "text": "Review",
            "block": "- [ ] 2.1.1. Review",
            "checked": False,
            "path": "docs/roadmap.md",
            "sections": [],
        },
    }
    preview = await _result(client, "roadmap_prompt_preview", repo="a/b", **fields)
    composed = await _result(
        client, "studio.compose_roadmap_prompt", repository="a/b", **fields
    )
    assert preview["prompt"] == composed["prompt"] == "2.1.1\n", (
        "MCP and composer previews use the same prompt renderer."
    )


async def _page_portfolio(client: ClientSession) -> None:
    """Follow an opaque cursor through the SDK and verify both score slices."""
    args = {"workspaceId": "w1", "repository": "a/b", "pageSize": 1}
    first = await _result(client, "roadmap_portfolio", **args)
    assert first["coverage"] == 1, "Include the selected roadmap."
    assert list(first["scores"]) == ["a/b/1.1.1"], "Start with the first task."
    second = await _result(
        client, "roadmap_portfolio", **args, cursor=first["nextCursor"]
    )
    assert list(second["scores"]) == ["a/b/1.1.2"], "Resume the same ranking."
    assert second["nextCursor"] is None, "Stop after the final task."
