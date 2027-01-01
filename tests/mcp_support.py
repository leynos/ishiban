"""Connect an initialized SDK client with a board notification callback."""

import asyncio
import contextlib
import typing as typ

import pytest
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client

from ishiban.mcp_transport import BOARD

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from starlette.types import ASGIApp, Message, Receive, Scope, Send


class BlockBoardInvalidation:
    """Hold one board invalidation send until the transport deadline fires."""

    def __init__(self, app: ASGIApp) -> None:
        """Retain an application and expose send-entry and cancellation events."""
        self.app = app
        self.entered = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.blocked = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Block a resource notification on its GET stream and pass other sends."""

        async def guarded_send(message: Message) -> None:
            body = message.get("body", b"")
            is_board_notification = (
                scope["type"] == "http"
                and scope["path"] == "/mcp"
                and scope["method"] == "GET"
                and b"notifications/resources/updated" in body
                and not self.blocked
            )
            if is_board_notification:
                self.blocked = True
                self.entered.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    self.cancelled.set()
                    raise
            await send(message)

        await self.app(scope, receive, guarded_send)


@contextlib.asynccontextmanager
async def client_at(
    origin: str, changed: asyncio.Event
) -> cabc.AsyncIterator[ClientSession]:
    """Connect the SDK using actual Streamable HTTP and GET SSE.

    Yields
    ------
    ClientSession
        An initialized client that observes board invalidations.
    """

    async def record(message: object) -> None:
        """Signal only protocol-native resource notifications for this board."""
        if not isinstance(message, types.ServerNotification):
            return
        if (
            isinstance(message.root, types.ResourceUpdatedNotification)
            and message.root.params.uri == BOARD
        ):
            changed.set()
            await asyncio.sleep(0)

    async with (
        streamable_http_client(f"{origin}/mcp") as (read, write, _),
        ClientSession(read, write, message_handler=record) as client,
    ):
        hello = await client.initialize()
        if (
            not hello.capabilities.resources
            or not hello.capabilities.resources.subscribe
        ):
            pytest.fail("Server did not advertise resource subscriptions.")
        yield client
