"""Stop real commands as an operator does, and expect no stack trace (#184)."""

import asyncio
import signal
import subprocess  # ruff: ignore[suspicious-subprocess-import] - runs this interpreter.
import sys
import time
import typing as typ
from importlib import metadata
from unittest import mock

import pytest
from distribution_support import unused_port
from serve_process_support import end, finish, serve_command, start_collect
from test_server_shutdown import connect_stream

from ishiban.board_server import StreamEnder

if typ.TYPE_CHECKING:
    import pathlib

    from starlette.types import Message, Receive, Scope, Send

INTERRUPTED = 130
# The server must not reach its three-second limit for open responses.
PROMPT_SECONDS = 2.5
EVENTS = b"GET /api/v1/events?after=0 HTTP/1.1\r\nHost: localhost\r\n\r\n"
TRACES = (b"Traceback", b"Exception ignored")

pytestmark = pytest.mark.usefixtures("default_interrupt")


def _assert_quiet(stderr: bytes) -> None:
    """Show the whole output when it holds a stack trace."""
    assert not any(trace in stderr for trace in TRACES), stderr.decode()


async def _open_stream(
    port: int, request: bytes
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Hold one live response open.

    Returns
    -------
    tuple
        The unread events, and the connection, which the caller must close.
    """
    reader, writer = await connect_stream(port)
    writer.write(request)
    await writer.drain()
    headers = await reader.readuntil(b"\r\n\r\n")
    assert b"200 OK" in headers, headers.decode()
    assert b"text/event-stream" in headers, headers.decode()
    return reader, writer


async def _mcp_stream_request(port: int) -> bytes:
    """Open an MCP session and name its live stream.

    Returns
    -------
    bytes
        The request for that stream.
    """
    body = (
        b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":'
        b'"2025-06-18","capabilities":{},"clientInfo":{"name":"t","version":"1"}}}'
    )
    accept = b"Accept: application/json, text/event-stream\r\nHost: localhost\r\n"
    reader, writer = await connect_stream(port)
    writer.write(
        b"POST /mcp HTTP/1.1\r\nContent-Type: application/json\r\n"
        + accept
        + b"Content-Length: %d\r\n\r\n" % len(body)
        + body
    )
    headers = await reader.readuntil(b"\r\n\r\n")
    writer.close()
    session = next(
        line for line in headers.split(b"\r\n") if line.startswith(b"mcp-session-id")
    )
    return b"GET /mcp HTTP/1.1\r\n" + accept + session + b"\r\n\r\n"


async def _start_serve(
    directory: pathlib.Path,
) -> tuple[asyncio.subprocess.Process, int]:
    """Start one server on a free port.

    Returns
    -------
    tuple
        The process and its port.
    """
    port = unused_port()
    process = await asyncio.create_subprocess_exec(
        *await serve_command(directory, port),
        cwd=directory,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    return process, port


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("number", "status"),
    [(signal.SIGINT, 0), (signal.SIGTERM, -signal.SIGTERM)],
    ids=["ctrl-c", "sigterm"],
)
@pytest.mark.parametrize("surface", ["none", "events", "mcp"])
async def test_serve_stops_quietly(
    tmp_path: pathlib.Path, number: signal.Signals, status: int, surface: str
) -> None:
    """An open board or MCP client neither delays the stop nor adds a trace."""
    process, port = await _start_serve(tmp_path)
    writer = None
    try:
        if surface == "none":
            reader, writer = await connect_stream(port)
        else:
            request = EVENTS if surface == "events" else await _mcp_stream_request(port)
            reader, writer = await _open_stream(port, request)
        process.send_signal(number)
        started = time.monotonic()
        _, stderr = await finish(process, 20)
        elapsed = time.monotonic() - started
        rest = await reader.read()
    finally:
        if writer is not None:
            writer.close()
        await end(process)
    _assert_quiet(stderr)
    if surface != "none":
        assert rest.endswith(b"0\r\n\r\n"), "Finish the response, do not cut it."
    assert process.returncode == status, "Keep the documented status."
    assert elapsed < PROMPT_SECONDS, f"An open stream delayed the stop: {elapsed:.1f} s"


@pytest.mark.asyncio
async def test_a_second_interrupt_ends_serve_quietly(tmp_path: pathlib.Path) -> None:
    """The second Ctrl+C may arrive at any point of the shutdown."""
    process, port = await _start_serve(tmp_path)
    writer = None
    try:
        _, writer = await _open_stream(port, EVENTS)
        process.send_signal(signal.SIGINT)
        await asyncio.sleep(0.05)
        process.send_signal(signal.SIGINT)
        _, stderr = await finish(process, 20)
    finally:
        if writer is not None:
            writer.close()
        await end(process)
    _assert_quiet(stderr)
    assert process.returncode in {0, -signal.SIGINT}, "Stopped, or ended at once."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("number", "repeat", "statuses"),
    [
        (signal.SIGINT, False, {INTERRUPTED}),
        (signal.SIGTERM, False, {-signal.SIGTERM}),
        (signal.SIGINT, True, {INTERRUPTED, -signal.SIGINT}),
    ],
    ids=["ctrl-c", "sigterm", "ctrl-c-twice"],
)
async def test_collect_stops_quietly(
    tmp_path: pathlib.Path, number: signal.Signals, *, repeat: bool, statuses: set[int]
) -> None:
    """A second Ctrl+C cannot break into the clean-up of the first."""
    process = await start_collect(tmp_path, workspace_id="workspace")
    process.send_signal(number)
    if repeat:
        await asyncio.sleep(0.01)
        process.send_signal(number)
    _, stderr = await finish(process, 20)
    _assert_quiet(stderr)
    assert process.returncode in statuses, "Keep the documented status."


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["serve", "collect"])
async def test_an_interrupt_during_the_imports_is_quiet(
    tmp_path: pathlib.Path, command: str
) -> None:
    """Python reports each import, so the signal arrives among them."""
    process = await asyncio.create_subprocess_exec(
        *(sys.executable, "-X", "importtime", "-m", "ishiban", command),
        cwd=tmp_path,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        if process.stderr is None:
            pytest.fail("The pipe carries the import report.")
        async with asyncio.timeout(20):
            await process.stderr.readuntil(b"cyclopts")
        process.send_signal(signal.SIGINT)
        _, stderr = await finish(process, 20)
    finally:
        await end(process)
    _assert_quiet(stderr)
    assert process.returncode == -signal.SIGINT, "The signal itself ends the process."


def test_the_installed_script_handles_ctrl_c_before_the_imports() -> None:
    """The process tests start the module, and operators start the script."""
    (script,) = metadata.entry_points(group="console_scripts", name="ishiban")
    assert script.value == "ishiban.__main__:main", "Do not import the CLI first."


def test_an_unexpected_failure_keeps_its_trace() -> None:
    """Only an interrupt is quiet."""
    script = (
        "import signal\n"
        "from ishiban.command_diagnostics import run_command\n"
        "run_command(lambda: 1 / 0, signal.default_int_handler)\n"
    )
    result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed arguments, this interpreter.
        [sys.executable, "-c", script], capture_output=True, check=False, timeout=60
    )
    assert result.returncode == 1, "Report a failure."
    assert b"ZeroDivisionError" in result.stderr, "Show what went wrong."


async def _cancelled_read(*, is_stopping: bool) -> tuple[list[Message], bool]:
    """Cancel one ordinary read that has not answered yet.

    Returns
    -------
    tuple
        The messages that the client received, and whether the cancellation
        reached the server.
    """
    started, sent = asyncio.Event(), []

    async def read(_scope: Scope, _receive: Receive, _send: Send) -> None:
        """Wait for a source that never answers."""
        started.set()
        await asyncio.Event().wait()

    client = mock.AsyncMock(side_effect=sent.append)
    ender = StreamEnder(read)
    task = asyncio.ensure_future(ender({"type": "http"}, mock.AsyncMock(), client))
    await started.wait()
    if is_stopping:
        ender.stop()
        await asyncio.sleep(0)
        assert not task.done(), "An ordinary read may still finish."
    task.cancel()
    await asyncio.wait([task])
    return sent, task.cancelled()


@pytest.mark.asyncio
async def test_a_read_that_outlives_the_limit_is_told_the_server_stopped() -> None:
    """The server cancels it, and the client receives a real answer."""
    sent, is_cancelled = await _cancelled_read(is_stopping=True)
    assert [message.get("status") for message in sent] == [503, None], (
        "Tell the client that the service is unavailable."
    )
    assert not is_cancelled, "Uvicorn would log a stack trace for it."


@pytest.mark.asyncio
async def test_a_cancellation_while_running_is_not_hidden() -> None:
    """Only the server's own stop is expected."""
    sent, is_cancelled = await _cancelled_read(is_stopping=False)
    assert is_cancelled, "Pass the cancellation on."
    assert not sent, "Do not invent an answer."
