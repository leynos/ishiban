"""Exercise discovery, public reads, local writes and live updates on loopback."""

import asyncio
import json
import typing as typ

import httpx2
import pytest
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client

from ishiban.api import create_app
from ishiban.api_readers import ApiReaders
from ishiban.mcp_transport import BOARD, LocalMcp
from tests.loopback_support import served
from tests.mcp_support import BlockBoardInvalidation, client_at
from tests.storage_support import ingest_creations, opened_store

if typ.TYPE_CHECKING:
    import pathlib


@pytest.mark.asyncio
async def test_mcp_live_board(tmp_path: pathlib.Path) -> None:
    """Verify browser parity, stale edits and cursor recovery after disconnect."""
    changed = asyncio.Event()
    async with opened_store(tmp_path) as store:
        await ingest_creations(store, await store.begin_generation(), 1)
        app = create_app(
            store, sources=ApiReaders(workspace_slug="workspace")
        ).with_mcp()
        async with served(app) as origin, httpx2.AsyncClient(base_url=origin) as web:
            async with client_at(origin, changed) as client:
                baseline = await _exercise(client, web, changed)
            async with client_at(origin, changed) as returning:
                cursor = {
                    "workspaceId": "w1",
                    "after": baseline["cursor"],
                    "annotationRevision": 0,
                }
                replay = await returning.call_tool("board_changes", cursor)
                assert replay.structuredContent == (
                    await web.get("/api/v1/task-annotations")
                ).json() | {"events": [], "resetRequired": False}, (
                    "Replay must include missed annotation changes."
                )
                foreign = await returning.call_tool(
                    "board_changes", {**cursor, "workspaceId": "foreign"}
                )
                assert foreign.isError, "Reject a cursor from a foreign workspace."
                ahead = await returning.call_tool(
                    "board_changes", {**cursor, "after": 9999}
                )
                assert ahead.structuredContent, (
                    "Return reset instructions for a future cursor."
                )
                assert ahead.structuredContent["resetRequired"], (
                    "A future cursor requires a fresh snapshot."
                )
            assert not app.clients, "Disconnect must release the subscription."


async def _exercise(
    client: ClientSession, web: httpx2.AsyncClient, changed: asyncio.Event
) -> dict[str, object]:
    """Compare browser and protocol snapshots before a guarded write.

    Returns
    -------
    dict
        The original baseline for reconnect.
    """
    names = {t.name for t in (await client.list_tools()).tools}
    assert {"board_snapshot", "annotation_update", "event_log"} <= names, (
        "Discovery must include reads and guarded writes."
    )
    await client.subscribe_resource(BOARD)
    baseline = (await web.get("/api/v1/snapshot")).json()
    snapshot = await client.call_tool("board_snapshot", {})
    assert snapshot.structuredContent == baseline, (
        "The tool must match the browser snapshot."
    )
    resource = (await client.read_resource(BOARD)).contents[0]
    assert isinstance(resource, types.TextResourceContents), "Serve the board as text."
    assert resource.mimeType == "application/json", (
        "Advertise the same JSON type on discovery and read."
    )
    assert json.loads(resource.text) == baseline, (
        "The resource must match the browser snapshot."
    )
    edit = {
        "workspaceId": "w1",
        "taskId": "0",
        "note": "<literal>",
        "expectedRevision": 0,
    }
    result = await client.call_tool("annotation_update", edit)
    assert not result.isError, result.content
    await asyncio.wait_for(changed.wait(), timeout=6)
    annotations = await client.call_tool("annotations_get", {})
    assert (
        annotations.structuredContent
        == (await web.get("/api/v1/task-annotations")).json()
    ), "Browser and MCP must see the same saved annotations."
    stale = await client.call_tool("annotation_update", edit)
    assert stale.isError, "Reject stale annotation revisions."
    assert stale.structuredContent, "Expose a structured conflict."
    assert stale.structuredContent["status"] == httpx2.codes.CONFLICT, (
        "A stale edit must report a conflict."
    )
    await client.unsubscribe_resource(BOARD)
    return baseline


@pytest.mark.asyncio
async def test_disconnect_without_delete(tmp_path: pathlib.Path) -> None:
    """Join the watcher when the GET stream disappears before session deletion."""
    async with opened_store(tmp_path) as store:
        app = create_app(store).with_mcp()
        async with served(app) as origin:
            async with (
                streamable_http_client(f"{origin}/mcp", terminate_on_close=False) as (
                    read,
                    write,
                    get_id,
                ),
                ClientSession(read, write) as client,
            ):
                await client.initialize()
                await client.subscribe_resource(BOARD)
                key = get_id()
                assert key, "A stateful client needs a session ID."
                watcher = app.clients[key].watcher
                assert watcher, "Subscription must start a watcher."
            await asyncio.wait({watcher}, timeout=3)
            assert watcher.cancelled(), "Disconnect must cancel the watcher."
            assert not app.active, "Release admission slots after disconnect."


@pytest.mark.asyncio
async def test_slow_subscription_recovers_from_saved_watermarks(
    tmp_path: pathlib.Path,
) -> None:
    """Recover a blocked invalidation with cursor replay and a fresh subscription."""
    async with opened_store(tmp_path) as store:
        await ingest_creations(store, await store.begin_generation(), 1)
        app = create_app(store).with_mcp()
        stalled = BlockBoardInvalidation(app)
        async with served(typ.cast("LocalMcp", stalled)) as origin:
            saved = await _expire_slow_subscription(app, stalled, origin)
            await _replay_and_resubscribe(origin, saved)
        assert not app.active, "The recovered subscription releases its stream."


async def _expire_slow_subscription(
    app: LocalMcp, stalled: BlockBoardInvalidation, origin: str
) -> tuple[str, int, int]:
    """Save watermarks, stall a notification, and join its timed-out watcher.

    Returns
    -------
    tuple[str, int, int]
        The workspace ID, journal cursor and annotation revision before the edit.
    """
    async with client_at(origin, asyncio.Event()) as slow:
        await slow.subscribe_resource(BOARD)
        workspace_id, cursor_after, revision = await _saved_watermarks(slow)
        first_edit = await _update_annotation(
            slow, workspace_id, revision, "saved before the slow client timed out"
        )
        assert not first_edit.isError, (
            "A blocked notification must not roll back its committed edit."
        )
        await asyncio.wait_for(stalled.entered.wait(), timeout=3)
        (slow_client,) = app.clients.values()
        watcher = slow_client.watcher
        assert watcher, "The established subscriber owns a live watcher."

        async with client_at(origin, asyncio.Event()) as independent:
            snapshot = await independent.call_tool("board_snapshot", {})
            assert snapshot.structuredContent, (
                "One blocked subscriber must not block another client."
            )

        await asyncio.wait_for(stalled.cancelled.wait(), timeout=7)
        await asyncio.wait({watcher}, timeout=2)
        assert watcher.done(), "The timed-out watcher finishes its cleanup."
        assert watcher.cancelled(), (
            "A send timeout must cancel and join the subscriber watcher."
        )
        assert not app.active, "A timed-out SSE send releases admission slots."
        return workspace_id, cursor_after, revision


async def _saved_watermarks(client: ClientSession) -> tuple[str, int, int]:
    """Read the public board's journal cursor and annotation revision.

    Returns
    -------
    tuple[str, int, int]
        The workspace ID, current journal cursor and annotation revision.
    """
    result = await client.call_tool("board_snapshot", {})
    assert result.structuredContent, "Save a board baseline before the slow write."
    snapshot = result.structuredContent
    return (
        snapshot["workspaceId"],
        snapshot["cursor"],
        snapshot["taskAnnotationRevision"],
    )


async def _replay_and_resubscribe(origin: str, saved: tuple[str, int, int]) -> None:
    """Replay the missed annotation, then receive a change after resubscribing."""
    workspace_id, cursor_after, annotation_revision = saved
    cursor = {
        "workspaceId": workspace_id,
        "after": cursor_after,
        "annotationRevision": annotation_revision,
    }
    changed = asyncio.Event()
    async with client_at(origin, changed) as returning:
        replay = await returning.call_tool("board_changes", cursor)
        assert replay.structuredContent, (
            "A reconnect can replay changes from its saved watermarks."
        )
        replayed = replay.structuredContent
        assert replayed["events"] == [], (
            "Annotation-only replay does not advance the saved journal cursor."
        )
        assert not replayed["resetRequired"], (
            "A valid saved journal cursor does not require a fresh snapshot."
        )
        assert replayed["revision"] == annotation_revision + 1, (
            "Replay reports the annotation revision missed by the slow client."
        )
        assert replayed["annotations"]["0"]["note"] == (
            "saved before the slow client timed out"
        ), "Replay returns the committed annotation value."

        await returning.subscribe_resource(BOARD)
        next_edit = await _update_annotation(
            returning,
            workspace_id,
            replayed["revision"],
            "received after resubscription",
        )
        assert not next_edit.isError, (
            "The replacement subscriber can edit at the replayed revision."
        )
        await asyncio.wait_for(changed.wait(), timeout=6)
        resource = (await returning.read_resource(BOARD)).contents[0]
        assert isinstance(resource, types.TextResourceContents), (
            "The replacement subscriber can read the board resource."
        )
        assert json.loads(resource.text)["taskAnnotations"]["0"]["note"] == (
            "received after resubscription"
        ), "A replacement subscription receives subsequent board changes."
        await returning.unsubscribe_resource(BOARD)


async def _update_annotation(
    client: ClientSession, workspace_id: str, revision: int, note: str
) -> types.CallToolResult:
    """Save one task note against the caller's observed annotation revision.

    Returns
    -------
    types.CallToolResult
        The server's success or conflict result for the guarded edit.
    """
    return await client.call_tool(
        "annotation_update",
        {
            "workspaceId": workspace_id,
            "taskId": "0",
            "note": note,
            "expectedRevision": revision,
        },
    )


@pytest.mark.asyncio
async def test_write_contention(tmp_path: pathlib.Path) -> None:
    """Allow only one of two editors to write at the same observed revision."""
    async with opened_store(tmp_path) as store:
        await ingest_creations(store, await store.begin_generation(), 1)
        async with (
            served(create_app(store).with_mcp()) as origin,
            client_at(origin, asyncio.Event()) as first,
            client_at(origin, asyncio.Event()) as second,
        ):
            args = {"workspaceId": "w1", "taskId": "0", "expectedRevision": 0}
            results = await asyncio.gather(
                first.call_tool("annotation_update", {**args, "status": "blocked"}),
                second.call_tool("annotation_update", {**args, "note": "second"}),
            )
            assert sum(result.isError for result in results) == 1, (
                "Exactly one competing edit must be rejected."
            )
            assert await store.annotations.current_revision() == 1, (
                "Only one edit may advance the revision."
            )


@pytest.mark.asyncio
async def test_endpoint_guards(tmp_path: pathlib.Path) -> None:
    """Reject browser requests and hosts outside the loopback allowlist."""
    async with (
        opened_store(tmp_path) as store,
        served(create_app(store).with_mcp()) as origin,
        httpx2.AsyncClient(base_url=origin) as web,
    ):
        browser = await web.post(
            "/mcp", headers={"Origin": "https://example.org"}, json={}
        )
        assert browser.status_code == httpx2.codes.FORBIDDEN, "Reject browser origins."
        foreign = await web.post("/mcp", headers={"Host": "example.org"}, json={})
        assert foreign.status_code == httpx2.codes.MISDIRECTED_REQUEST, (
            "Reject unexpected hosts."
        )
        assert (await web.get("/health")).is_success, (
            "Keep the browser health endpoint available."
        )


@pytest.mark.asyncio
async def test_slow_client_is_bounded(tmp_path: pathlib.Path) -> None:
    """Bound stalled delivery while allowing another client to read the board."""
    async with opened_store(tmp_path) as store:
        app = create_app(store).with_mcp()
        stalled = asyncio.Event()

        async def slow_send(_message: object) -> None:
            """Simulate a blocked ASGI output socket."""
            stalled.set()
            await asyncio.Event().wait()

        incoming = asyncio.Queue()
        incoming.put_nowait({"type": "http.request", "body": b"", "more_body": False})

        async def receive() -> dict[str, object]:
            """Wait for a request that a rejected session never needs.

            Returns
            -------
            dict
                The end of the input stream.
            """
            return await incoming.get()

        scope = {
            "type": "http",
            "path": "/mcp",
            "method": "GET",
            "client": ("127.0.0.1", 1),
            "headers": [
                (b"host", b"localhost"),
                (b"accept", b"text/event-stream"),
                (b"mcp-session-id", b"missing"),
            ],
        }
        async with served(app) as origin:
            async with httpx2.AsyncClient(base_url=origin) as web:
                assert (await web.get("/health")).is_success, (
                    "Slow readers must leave the browser responsive."
                )
            blocked = asyncio.create_task(app(scope, receive, slow_send))
            try:
                await asyncio.wait_for(stalled.wait(), timeout=2)
                async with client_at(origin, asyncio.Event()) as client:
                    assert not (await client.call_tool("board_snapshot", {})).isError, (
                        "Another session must still read the board."
                    )
                with pytest.raises(TimeoutError):
                    await blocked
            finally:
                blocked.cancel()
                await asyncio.gather(blocked, return_exceptions=True)
            assert not app.active, "Timed-out sends must release their slots."
