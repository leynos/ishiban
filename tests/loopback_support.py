"""Share an ephemeral Uvicorn listener between browser and agent tests."""

import asyncio
import contextlib
import socket
import typing as typ

import uvicorn

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from falcon import asgi

    from ishiban.mcp_transport import LocalMcp


@contextlib.asynccontextmanager
async def served(
    app: LocalMcp | asgi.App, *, lifespan: typ.Literal["on", "off"] = "on"
) -> cabc.AsyncIterator[str]:
    """Run the same application as the CLI on an ephemeral local socket.

    Yields
    ------
    str
        The loopback origin until the client closes.
    """
    with socket.create_server(("127.0.0.1", 0)) as listener:
        config = uvicorn.Config(
            app, lifespan=lifespan, log_config=None, timeout_graceful_shutdown=2
        )
        server = uvicorn.Server(config)
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            server.should_exit = True
            await serving
