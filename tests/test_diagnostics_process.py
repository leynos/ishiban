"""Prove the diagnostics boundary never stalls the caller, at a process edge.

These tests start a real child, so the claim is about the process the collector
runs in, not an in-process mock. The child is bounded and reaped on every exit
path.
"""

import asyncio
import os
import pathlib
import signal
import sys
import time
import typing as typ

import pytest
from serve_process_support import finish

if typ.TYPE_CHECKING:
    import collections.abc as cabc

CHILD = pathlib.Path(__file__).with_name("blocked_sink_process.py")
# The flush barrier has a fixed two-second deadline; allow a generous margin for
# interpreter start-up and scheduler noise on a loaded host.
CHILD_DEADLINE_SECONDS = 20


async def _run_child() -> tuple[int, bytes, bytes]:
    """Run the blocked-sink child with bounded output and lifetime.

    Returns
    -------
    tuple[int, bytes, bytes]
        Exit status, standard output and standard error.
    """
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(CHILD),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await finish(process, CHILD_DEADLINE_SECONDS)
    return process.returncode or 0, stdout, stderr


@pytest.mark.asyncio
async def test_stalled_sink_never_blocks_the_caller_or_shutdown() -> None:
    """A burst against a never-returning handler completes and shuts down."""
    returncode, stdout, stderr = await _run_child()

    assert returncode == 0, f"the child failed: {stderr.decode(errors='replace')}"
    assert b"EMITTED 5000" in stdout, (
        "Every emit must return even though the handler never drains."
    )
    assert b"SHUTDOWN" in stdout, (
        "Shutdown must complete; the flush barrier is bounded."
    )
    assert b"boundary stderr probe" in stderr, (
        "A record that outlives the stalled handler must reach the boundary's "
        "own stderr handler, so diagnostics are not lost to the stalled sink."
    )
    assert b"boundary stderr probe" not in stdout, (
        "Diagnostics belong on stderr, not mixed into the command's stdout."
    )


@pytest.mark.asyncio
async def test_child_stays_within_the_flush_deadline() -> None:
    """The whole run is bounded by the flush deadline, not the stalled sink."""
    started = asyncio.get_running_loop().time()
    await _run_child()
    elapsed = asyncio.get_running_loop().time() - started

    assert elapsed < CHILD_DEADLINE_SECONDS, (
        "The child must finish well within the deadline even with a stuck handler."
    )


# Fill the pipe, so that records wait in the queue, then stop as an operator would.
_BURST = 500
_STOPPING = f"""
import signal
from ishiban import diagnostics

with diagnostics.owned_stderr_handler():
    for index in range({_BURST}):
        diagnostics.get_logger("ishiban.collector").warning(f"n={{index}} " + "x" * 400)
    print("stopping", flush=True)
    signal.raise_signal(signal.SIGTERM)
"""


async def _stop_with_a_paused_reader(stderr: int) -> asyncio.subprocess.Process:
    """Start a child whose standard error nobody reads yet.

    Pass ``asyncio.subprocess.PIPE``, or a descriptor that the test owns.

    Returns
    -------
    asyncio.subprocess.Process
        The child, which has queued every record and is stopping.
    """
    # A small limit keeps asyncio from reading the whole stream ahead of the test.
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _STOPPING,
        stdout=asyncio.subprocess.PIPE,
        stderr=stderr,
        limit=1,
    )
    if process.stdout is None:
        pytest.fail("The pipe carries the readiness line.")
    async with asyncio.timeout(CHILD_DEADLINE_SECONDS):
        await process.stdout.readexactly(len("stopping\n"))
    return process


@pytest.mark.asyncio
async def test_a_slow_reader_receives_every_record() -> None:
    """A pause longer than one flush does not lose accepted records."""
    process = await _stop_with_a_paused_reader(asyncio.subprocess.PIPE)
    await asyncio.sleep(3)
    _, stderr = await finish(process, CHILD_DEADLINE_SECONDS)
    assert stderr.count(b"[WARN] n=") == _BURST, "Wait for the reader to resume."
    assert process.returncode == -signal.SIGTERM, "Keep the signal's exit status."


@pytest.fixture
def unread_pipe() -> cabc.Iterator[tuple[typ.BinaryIO, int]]:
    """Own a pipe that asyncio does not watch.

    Some asyncio versions report an exit only after each of their own pipes
    closes, which an unread pipe never does.

    Yields
    ------
    tuple
        The reader, and the descriptor that the test must close after use.
    """
    unread, write_end = os.pipe()
    with os.fdopen(unread, "rb") as reader:
        yield reader, write_end


@pytest.mark.asyncio
async def test_a_stalled_reader_does_not_hang_the_command(
    unread_pipe: tuple[typ.BinaryIO, int],
) -> None:
    """Shutdown stays bounded, so the remaining records are lost."""
    reader, write_end = unread_pipe
    try:
        process = await _stop_with_a_paused_reader(write_end)
    finally:
        os.close(write_end)
    started = time.monotonic()
    await finish(process, CHILD_DEADLINE_SECONDS)
    elapsed = time.monotonic() - started
    stderr = await asyncio.to_thread(reader.read)
    assert process.returncode == -signal.SIGTERM, "End by the signal, not by the test."
    assert elapsed < 12, "Allow eight seconds, and four for a loaded host."
    assert 0 < stderr.count(b"[WARN] n=") < _BURST, "The pipe must have been full."
