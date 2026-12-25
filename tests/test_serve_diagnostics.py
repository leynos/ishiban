"""Check that a real server process writes each diagnostic before it stops."""

import asyncio
import re
import signal
import sys
import typing as typ

import httpx2
import pytest
from distribution_support import unused_port
from serve_process_support import finish, serve_command

if typ.TYPE_CHECKING:
    import pathlib

_STOPS = [
    pytest.param(signal.SIGINT, 0, id="interrupt"),
    pytest.param(signal.SIGTERM, -signal.SIGTERM, id="terminate"),
]
_BURST = 500
_STALE_SAVE = {"type": "template", "revision": "old", "name": "A", "source": "B"}
# Log a burst in the last moment that the application still runs.
_CHILD = f"""
import sys
import uvicorn
from ishiban import command_diagnostics, diagnostics

async def app(scope, receive, send):
    while True:
        phase = (await receive())["type"]
        if phase == sys.argv[2]:
            for index in range({_BURST}):
                diagnostics.get_logger("ishiban.studio_service").warning(f"n={{index}}")
        outcome = "failed" if phase == sys.argv[2] == "lifespan.startup" else "complete"
        await send({{"type": f"{{phase}}.{{outcome}}"}})
        if phase == "lifespan.shutdown":
            return

with command_diagnostics.owned_stderr_handler():
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="info")
"""


async def _wait_for_port(port: int) -> None:
    """Connect as soon as the server listens, without a fixed delay."""
    async with asyncio.timeout(12):
        while True:
            try:
                _, writer = await asyncio.open_connection("127.0.0.1", port)
            except ConnectionRefusedError:
                await asyncio.sleep(0.02)
            else:
                writer.close()
                return


async def _stop(
    process: asyncio.subprocess.Process, stop: signal.Signals | None
) -> list[str]:
    """Send any signal, then collect standard error until the process exits.

    Returns
    -------
    list of str
        Every line that the process wrote.
    """
    if stop is not None and process.returncode is None:
        process.send_signal(stop)
    _, errors = await finish(process, 12)
    return errors.decode().splitlines()


@pytest.mark.asyncio
@pytest.mark.parametrize(("stop", "status"), _STOPS)
async def test_serve_reports_a_warning_once(
    tmp_path: pathlib.Path, stop: signal.Signals, status: int
) -> None:
    """The installed command names the logger and level, then stops as before."""
    port = unused_port()
    process = await asyncio.create_subprocess_exec(
        *await serve_command(tmp_path, port),
        "--config-directory",
        str(tmp_path / "settings"),
        cwd=tmp_path,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        await _wait_for_port(port)
        async with httpx2.AsyncClient() as client:
            save = await client.put(
                f"http://127.0.0.1:{port}/api/v1/roadmap-prompts?repo=team/tool",
                json=_STALE_SAVE,
                timeout=20,
            )
    finally:
        lines = await _stop(process, stop)
    assert save.status_code == 409, "Refuse a stale revision."
    expected = (
        "ishiban.roadmap_prompt_api [WARN] "
        "Roadmap prompt request rejected category=conflict"
    )
    reported = [line for line in lines if "Roadmap prompt" in line]
    assert reported == [expected], "Write the record once, with its owner."
    assert process.returncode == status, "Keep the signal's own exit status."


async def _run_child(
    phase: str, stop: signal.Signals | None = None
) -> tuple[list[str], int | None]:
    """Serve an application that logs in one lifespan phase.

    Returns
    -------
    tuple
        The application's log records and the exit status.
    """
    port = unused_port()
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _CHILD,
        str(port),
        phase,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        if stop is not None:
            await _wait_for_port(port)
    finally:
        lines = await _stop(process, stop)
    # Femtologging writes a record and its newline separately, so a Uvicorn line
    # can follow a record directly. Match the records, not the lines.
    records = re.findall(r"ishiban\.studio_service \[WARN\] n=\d+", "\n".join(lines))
    return records, process.returncode


_EXPECTED = [f"ishiban.studio_service [WARN] n={index}" for index in range(_BURST)]


@pytest.mark.asyncio
@pytest.mark.parametrize(("stop", "status"), _STOPS)
async def test_records_from_shutdown_survive_the_signal(
    stop: signal.Signals, status: int
) -> None:
    """Uvicorn repeats the signal, which must not discard queued records."""
    reported, returned = await _run_child("lifespan.shutdown", stop)
    assert reported == _EXPECTED, "Write every queued record, once and in order."
    assert returned == status, "Keep the signal's own exit status."


@pytest.mark.asyncio
async def test_records_from_a_failed_startup_are_written() -> None:
    """The server never listens, so nothing but the owner can flush."""
    reported, returned = await _run_child("lifespan.startup")
    assert reported == _EXPECTED, "Explain the failure before exiting."
    assert returned == 3, "Keep Uvicorn's startup failure status."
