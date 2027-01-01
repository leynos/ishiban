"""Serve the board, and end its open streams when the server stops.

Uvicorn waits for open responses before it stops. A live-update stream never
finishes by itself, so Uvicorn would wait for its limit, cancel the request and
log a stack trace. :class:`StreamEnder` finishes those responses at once. It
works on ASGI messages, so it covers the board's events and MCP alike.

Use :func:`run` for the one local worker. It is not a general server wrapper.
"""

import asyncio
import dataclasses as dc
import sys
import typing as typ

import uvicorn

if typ.TYPE_CHECKING:
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Uvicorn's own status for a server that never started.
STARTUP_FAILURE = 3


class ServerOptions(typ.TypedDict):
    """Name the settings that ``ishiban serve`` chooses."""

    host: str
    port: int
    workers: int
    timeout_graceful_shutdown: int


@dc.dataclass(slots=True, eq=False)
class _Response:
    """Follow one response through its ASGI messages."""

    task: asyncio.Task[object]
    send: Send
    is_started: bool = False
    is_stream: bool = False
    is_complete: bool = False

    async def forward(self, message: Message) -> None:
        """Note how far the response is, then pass the message on."""
        if message["type"] == "http.response.start":
            self.is_started = True
            self.is_stream = any(
                name.lower() == b"content-type"
                and value.startswith(b"text/event-stream")
                for name, value in message["headers"]
            )
        elif not message.get("more_body", False):
            self.is_complete = True
        await self.send(message)

    async def finish(self) -> None:
        """Complete a response that the application left open."""
        if not self.is_started:
            await self.send({
                "type": "http.response.start",
                "status": 503,
                "headers": [(b"content-length", b"0")],
            })
        if not self.is_complete:
            await self.send({"type": "http.response.body", "body": b""})


class StreamEnder:
    """Finish open event streams once the server starts to stop."""

    def __init__(self, app: ASGIApp) -> None:
        """Wrap the whole application."""
        self.app = app
        self.is_stopping = False
        self._open: set[_Response] = set()

    def stop(self) -> None:
        """End each open stream. Ordinary reads may still finish."""
        self.is_stopping = True
        for response in self._open:
            if response.is_stream:
                response.task.cancel()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Serve one request, and close it normally if the server ends it.

        Raises
        ------
        asyncio.CancelledError
            If anything cancels the request while the server is running.
        """
        task = asyncio.current_task()
        if scope["type"] != "http" or task is None:
            await self.app(scope, receive, send)
            return
        response = _Response(task, send)
        self._open.add(response)
        try:
            await self.app(scope, receive, response.forward)
        except asyncio.CancelledError:
            if not self.is_stopping:
                raise
            task.uncancel()
            await response.finish()
        finally:
            self._open.discard(response)


class _BoardServer(uvicorn.Server):
    """Tell open streams to end before waiting for them."""

    async def main_loop(self) -> None:
        """Serve until a signal, then end the streams before Uvicorn waits."""
        await super().main_loop()
        if isinstance(self.config.app, StreamEnder):
            self.config.app.stop()


def run(app: ASGIApp, **options: typ.Unpack[ServerOptions]) -> None:
    """Serve ``app`` until a signal stops it.

    For example, a call with ``timeout_graceful_shutdown=3`` ends open streams
    at once and gives an ordinary read three seconds to finish.

    Raises
    ------
    KeyboardInterrupt
        If Ctrl+C arrives before the server is ready.
    """
    server = _BoardServer(uvicorn.Config(StreamEnder(app), **options))
    try:
        server.run()
    except KeyboardInterrupt:
        if not server.started:
            raise
    if not server.started:
        sys.exit(STARTUP_FAILURE)
