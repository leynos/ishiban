"""Exercise the shared writer lock from independent user interfaces."""

import asyncio
import contextlib
import pathlib  # ruff: ignore[typing-only-standard-library-import] - pytest-bdd resolves step annotations at runtime.
import typing as typ
from unittest import mock

import httpx2
from pytest_bdd import given, scenarios, then, when

from ishiban.task_annotations_app import TaskAnnotationCoordinator
from tests.mcp_board_support import board_clients

if typ.TYPE_CHECKING:
    import collections.abc as cabc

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


class _WriterRace:
    """Hold the HTTP writer inside its real lock until MCP attempts entry."""

    def __init__(self) -> None:
        """Capture the original coordinator method before instrumenting it."""
        self.operator_entered = asyncio.Event()
        self.agent_waiting = asyncio.Event()
        self.original = TaskAnnotationCoordinator.commit_scope

    @contextlib.asynccontextmanager
    async def scope(
        self, coordinator: TaskAnnotationCoordinator
    ) -> cabc.AsyncIterator[None]:
        """Interleave the second writer immediately before lock acquisition.

        Yields
        ------
        None
            A real production writer scope.
        """
        if self.operator_entered.is_set():
            self.agent_waiting.set()
        async with self.original(coordinator):
            self.operator_entered.set()
            await self.agent_waiting.wait()
            yield


async def _compete(directory: pathlib.Path, task: str) -> tuple[object, object]:
    """Use the browser route between two real SDK operations.

    Returns
    -------
    tuple
        The result and final note.
    """
    async with board_clients(directory) as (client, web):
        before = (await client.call_tool("board_snapshot", {})).structuredContent
        assert before, "Require a baseline before editing."
        path = "/api/v1/task-annotations"
        race = _WriterRace()
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            with mock.patch.object(
                TaskAnnotationCoordinator,
                "commit_scope",
                autospec=True,
                side_effect=race.scope,
            ):
                save = group.create_task(
                    web.put(path, json={"taskId": task, "note": "operator edit"})
                )
                await race.operator_entered.wait()
                result = await client.call_tool(
                    "annotation_update",
                    {
                        "workspaceId": before["workspaceId"],
                        "taskId": task,
                        "expectedRevision": before["taskAnnotationRevision"],
                        "status": "blocked",
                    },
                )
        save.result().raise_for_status()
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
