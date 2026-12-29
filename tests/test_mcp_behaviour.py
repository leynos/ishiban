"""Exercise the shared writer lock from independent user interfaces."""

import asyncio
import pathlib  # ruff: ignore[typing-only-standard-library-import] - pytest-bdd resolves step annotations at runtime.

import httpx2
from pytest_bdd import given, scenarios, then, when

from ishiban.api import create_app
from tests.loopback_support import served
from tests.mcp_support import client_at
from tests.storage_support import ingest_creations, opened_store

scenarios("features/mcp.feature")


@given("the agent reads a task on the local board", target_fixture="task")
def selected_task() -> str:
    """Select the public identity assigned by the ingestion fixture.

    Returns
    -------
    str
        The first observed identity.
    """
    return "0"


@when(
    "the operator changes its note before the agent submits a status",
    target_fixture="outcome",
)
def edit_from_both_clients(tmp_path: pathlib.Path, task: str) -> tuple[object, object]:
    """Run both requests in the same worker.

    Returns
    -------
    tuple
        The conflict and persisted annotation.
    """
    return asyncio.run(_compete(tmp_path, task))


async def _compete(directory: pathlib.Path, task: str) -> tuple[object, object]:
    """Use the browser route between two real SDK operations.

    Returns
    -------
    tuple
        The result and final note.
    """
    async with opened_store(directory) as store:
        await ingest_creations(store, await store.begin_generation(), 1)
        async with (
            served(create_app(store).with_mcp()) as origin,
            client_at(origin, asyncio.Event()) as client,
            httpx2.AsyncClient(base_url=origin) as web,
        ):
            before = (await client.call_tool("board_snapshot", {})).structuredContent
            assert before, "Require a baseline before editing."
            path = "/api/v1/task-annotations"
            saved = await web.put(path, json={"taskId": task, "note": "operator edit"})
            saved.raise_for_status()
            result = await client.call_tool(
                "annotation_update",
                {
                    "workspaceId": before["workspaceId"],
                    "taskId": task,
                    "expectedRevision": before["taskAnnotationRevision"],
                    "status": "blocked",
                },
            )
            assert result.structuredContent, "Return the current conflict status."
            return result.structuredContent["status"], (await web.get(path)).json()[
                "annotations"
            ][task]["note"]


@then("the agent sees a conflict and the operator's note survives")
def check_conflict(outcome: tuple[object, object]) -> None:
    """Check the durable outcome through the public API."""
    assert outcome == (httpx2.codes.CONFLICT, "operator edit"), (
        "A stale agent edit must preserve the operator note."
    )
