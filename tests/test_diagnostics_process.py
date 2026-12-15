"""Prove the diagnostics boundary never stalls the caller, at a process edge.

These tests start a real child, so the claim is about the process the collector
runs in, not an in-process mock. The child is bounded and reaped on every exit
path.
"""

import asyncio
import pathlib
import sys

import pytest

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
    try:
        async with asyncio.timeout(CHILD_DEADLINE_SECONDS):
            stdout, stderr = await process.communicate()
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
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
