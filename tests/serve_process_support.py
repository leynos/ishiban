"""Start and finish real Ishiban processes from source in a test."""

import asyncio
import contextlib
import os
import sys
import typing as typ

import msgspec
import pytest
from cli_state_support import catalogue_payload

from ishiban.cli import database_url
from ishiban.storage import Store
from ishiban.workspace_state import WorkspaceConfig

if typ.TYPE_CHECKING:
    import pathlib


async def serve_command(directory: pathlib.Path, port: int) -> list[str]:
    """Create the state and assets that ``ishiban serve`` requires.

    For example, ``await serve_command(tmp_path, 8765)`` returns arguments for
    ``asyncio.create_subprocess_exec``.

    Returns
    -------
    list of str
        The interpreter and arguments for one loopback server.
    """
    store = Store(database_url(directory), "workspace")
    await store.initialize()
    await store.begin_generation()
    await store.close()
    marker = WorkspaceConfig(workspace_id="workspace", selector="fixture")
    (directory / "workspace.json").write_bytes(msgspec.json.encode(marker))
    assets = directory / "web"
    assets.mkdir()
    (assets / "index.html").write_text(
        "<!doctype html><title>Server lifetime fixture</title>"
    )
    return [
        sys.executable,
        "-m",
        "ishiban.cli",
        "serve",
        "--state-directory",
        str(directory),
        "--port",
        str(port),
        "--web-root",
        str(assets),
    ]


async def start_collect(
    directory: pathlib.Path, *, workspace_id: str
) -> asyncio.subprocess.Process:
    """Start ``ishiban collect`` with a Lody that lists no sessions.

    The stand-in answers the catalogue read and refuses to observe, so the
    collector starts and then waits to retry. For example, a warning about a
    stored file is written before this returns, because the store is open.

    Returns
    -------
    asyncio.subprocess.Process
        The ready collector, which the caller must signal and ``finish``.
    """
    commands = directory / "bin"
    commands.mkdir()
    lody = commands / "lody"
    payload = catalogue_payload(workspace_id=workspace_id)
    lody.write_text(
        f"#!/bin/sh\n[ \"$2\" = list ] || exit 1\nprintf '%s' '{payload}'\n",
        encoding="utf-8",
    )
    lody.chmod(0o755)
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "ishiban.cli",
        "collect",
        "--no-github",
        "--state-directory",
        str(directory),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={
            **os.environ,
            "PATH": f"{commands}{os.pathsep}{os.environ['PATH']}",
            "PYTHONUNBUFFERED": "1",
        },
    )
    try:
        if process.stdout is None:
            pytest.fail("The pipe carries the readiness line.")
        async with asyncio.timeout(20):
            ready = await process.stdout.readline()
        if not ready.startswith(b"Workspace catalogue connected"):
            pytest.fail(f"The collector did not start: {ready!r}")
    except BaseException:
        await _end(process)
        raise
    return process


async def finish(
    process: asyncio.subprocess.Process, seconds: float
) -> tuple[bytes, bytes]:
    """Collect a child's output until it exits, and never leave it running.

    For example, ``await finish(process, 20)`` kills a child that is still
    running after 20 seconds, then raises ``TimeoutError``.

    Returns
    -------
    tuple of bytes
        Standard output and standard error. A stream without a pipe is empty.
    """
    try:
        async with asyncio.timeout(seconds):
            stdout, stderr = await process.communicate()
    except BaseException:
        await _end(process)
        raise
    return stdout or b"", stderr or b""


async def _end(process: asyncio.subprocess.Process) -> None:
    """Kill and reap a child, whatever failure led here.

    Read its pipes to the end first. Some asyncio versions report an exit only
    after each pipe closes, which a paused and unread pipe never does. A
    grandchild can hold a pipe open, so stop reading after five seconds rather
    than replace the failure that the caller is about to raise.
    """
    if process.returncode is None:
        process.kill()
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(5):
            await process.communicate()
