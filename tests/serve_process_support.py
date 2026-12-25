"""Start and finish real Ishiban processes from source in a test."""

import asyncio
import sys
import typing as typ

import msgspec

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
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    return stdout or b"", stderr or b""
