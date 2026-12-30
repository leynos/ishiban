"""Serve the shared single-task board for browser and SDK parity tests."""

import asyncio
import contextlib
import typing as typ

import httpx2

from ishiban.api import create_app
from tests.loopback_support import served
from tests.mcp_support import client_at
from tests.storage_support import ingest_creations, opened_store

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from mcp import ClientSession


@contextlib.asynccontextmanager
async def board_clients(
    directory: pathlib.Path,
) -> cabc.AsyncIterator[tuple[ClientSession, httpx2.AsyncClient]]:
    """Share a populated loopback board between SDK and browser.

    Yields
    ------
    tuple
        Connected clients observing the same first task and fixed clock.
    """
    async with opened_store(directory, wall_clock=lambda: 10.0) as store:
        await ingest_creations(store, await store.begin_generation(), 1)
        async with (
            served(create_app(store).with_mcp()) as origin,
            client_at(origin, asyncio.Event()) as client,
            httpx2.AsyncClient(base_url=origin) as web,
        ):
            yield client, web
