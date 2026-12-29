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
