"""Check public board reads, command scope and portfolio decisions."""

import asyncio
import typing as typ

import httpx2
import pytest

from ishiban.api import create_app
from ishiban.mcp_commands import command_arguments
from ishiban.mcp_contract import ToolError
from tests.loopback_support import served
from tests.mcp_support import client_at
from tests.storage_support import ingest_creations, opened_store

if typ.TYPE_CHECKING:
    import pathlib

    from mcp import ClientSession


@pytest.mark.asyncio
async def test_public_reads(tmp_path: pathlib.Path) -> None:
    """Exercise all local board projections without issuing remote reads."""
    async with opened_store(tmp_path, wall_clock=lambda: 10.0) as store:
        await ingest_creations(store, await store.begin_generation(), 1)
        async with (
            served(create_app(store).with_mcp()) as origin,
            client_at(origin, asyncio.Event()) as client,
            httpx2.AsyncClient(base_url=origin) as web,
        ):
            for name, path, args in [
                ("dashboard_export", "/.json", {}),
                (
                    "session_detail",
                    "/api/v1/session-detail?sessionId=0",
                    {"sessionId": "0"},
                ),
                ("health", "/ready", {"ready": True}),
                ("annotations_get", "/api/v1/task-annotations", {}),
            ]:
                result = await client.call_tool(name, args)
                assert result.structuredContent == (await web.get(path)).json(), (
                    result.content
                )
            search = await client.call_tool("session_search", {"q": "EXAMPLE"})
            assert search.structuredContent, "Search returns its structured result."
            assert search.structuredContent["total"] == 1, (
                "The matching session appears once."
            )
            log = await client.call_tool("event_log", {})
            response = await web.get("/api/v1/event-log")
            if response.is_success:
                assert log.structuredContent == response.json(), (
                    "MCP and HTTP expose the same event-log payload."
                )
            else:
                assert log.isError, (
                    "Propagate an unavailable event log as a tool error."
                )
            await _display_choices(client, origin)


async def _display_choices(client: ClientSession, origin: str) -> None:
    """Keep display choices private to each connected client."""
    wanted = {"density": "roomy", "presentation": "matrix"}
    saved = await client.call_tool("interface_update", wanted)
    assert saved.structuredContent == wanted, "Return the accepted display choices."
    async with client_at(origin, asyncio.Event()) as other:
        other_choices = (await other.call_tool("interface_get", {})).structuredContent
        assert other_choices != wanted, (
            "A second client keeps its independent display choices."
        )
    assert (await client.call_tool("interface_get", {})).structuredContent == wanted, (
        "The updating client sees its own display choices."
    )


@pytest.mark.parametrize(
    ("outlook", "score"), [("Immediate", 1), ("Ambitious", 2), ("Ikarean", 2.5)]
)
@pytest.mark.asyncio
async def test_rank_unlocks(tmp_path: pathlib.Path, outlook: str, score: float) -> None:
    """Missing evidence and cycles earn nothing, and shared work earns half."""
    graph = {
        "a": [],
        "b": ["a"],
        "c": ["b"],
        "other": [],
        "join": ["b", "other"],
        "cycle": ["cycle", "a"],
        "unknown": ["missing", "a"],
    }
    rows = [
        {"id": key, "waiting": value, "isUnverified": False}
        for key, value in graph.items()
    ]
    async with (
        opened_store(tmp_path) as store,
        served(create_app(store).with_mcp()) as origin,
        client_at(origin, asyncio.Event()) as client,
    ):
        result = await client.call_tool(
            "roadmap_unlocks", {"tasks": rows, "outlook": outlook}
        )
        assert result.structuredContent, "The unlock calculator returns a result."
        a_score = result.structuredContent["scores"]["a"]
        assert a_score["score"] == score, "Apply the selected outlook multiplier."
        assert a_score["immediate"] == ["b"], "Include direct successors."
        assert a_score["later"] == ["c"], "Include transitive successors."
        assert a_score["shared"] == [{"id": "join", "credit": 0.5}], (
            "Credit shared descendants by half."
        )


def test_command_parent_scope() -> None:
    """Only a currently eligible root can supply the upstream command operand."""
    args: dict[str, object] = {
        "workspaceSlug": "local",
        "repository": "Team/Example",
        "parentSessionId": "public",
    }
    route = {"kind": "lody-native", "workspace": "w1", "externalId": "upstream"}
    row = {
        "sessionId": "public",
        "providerInstance": "lody-default",
        "navigation": route,
        "repoFullName": "team/example",
    }
    board: dict[str, object] = {
        "workspaceId": "w1",
        "workspaceSlug": "local",
        "sessions": [row],
    }
    assert command_arguments(args, board)["parentExternalId"] == "upstream", (
        "Resolve the selected public parent to its trusted upstream ID."
    )
    for change in [
        {"archived": True},
        {"parentSessionId": "x"},
        {"isPrimarySource": False},
        {"providerInstance": "peer"},
        {"navigation": {**route, "workspace": "other"}},
    ]:
        with pytest.raises(ToolError):
            command_arguments(args, {**board, "sessions": [{**row, **change}]})
