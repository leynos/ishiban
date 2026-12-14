"""Reap test children whose stderr was merged into their stdout pipe.

This is a test-only helper, retained deliberately. The production adapters run
through Cuprum, but two test harnesses start a raw ``asyncio`` child for
evidence Cuprum cannot give them: the user-guide command runner reads a fixed
prefix before the child exits, and the Bun capture writes a private FIFO. Those
children are not Cuprum's, so tearing them down is this helper's job.

The contract mirrors what the deleted in-house adapter guaranteed: SIGTERM, a
three-second grace, SIGKILL, three more seconds, all within a seven-second
backstop, draining stdout during teardown so a full pipe cannot block the wait,
and completing despite repeated caller cancellation.
"""

import asyncio
import contextlib

GRACE_SECONDS = 3.0
BACKSTOP_SECONDS = 7.0


async def _discard(pipe: asyncio.StreamReader | None) -> None:
    """Read and discard a pipe until EOF so a killed child can be reaped."""
    if pipe is not None:
        while await pipe.read(8192):
            pass


async def _await_exit(process: asyncio.subprocess.Process) -> None:
    """Wait until the direct child exits, without waiting for stdout EOF.

    ``process.wait()`` returns only once every pipe transport disconnects, so a
    descendant that inherits the merged stdout pipe and keeps it open would let a
    kill-bounded window outlive the child. Polling ``returncode`` observes the
    child's own exit, which ``kill()`` delivers regardless of the pipe.
    """
    async with asyncio.timeout(GRACE_SECONDS):
        # Neither ``wait()`` nor an ``Event`` observes the child's exit bare of
        # the stdout pipe: ``wait()`` also waits for pipe EOF, and no public event
        # reports ``returncode``. A bounded poll is the only awaitable that
        # reports the child's own exit, so the busy-wait rule does not apply here.
        while process.returncode is None:  # ruff: ignore[async-busy-wait]
            await asyncio.sleep(0.05)


def _close_stdout(process: asyncio.subprocess.Process) -> None:
    """Close the owned stdout read transport if a descendant still holds it.

    ``Process`` exposes no ``close``, and its transport stays open until every
    pipe writer disconnects. The reader carries the same transport, so closing
    it releases the descriptor at once; the child is already reaped, so nothing
    is left to observe.
    """
    stdout = process.stdout
    transport = getattr(stdout, "_transport", None)
    if transport is not None:
        transport.close()


async def _terminate(process: asyncio.subprocess.Process) -> None:
    """Give a child three seconds to exit, then kill and reap within three more.

    Only the direct child's exit is awaited inside each grace window, and it is
    observed through ``returncode`` rather than ``wait()`` because ``wait()``
    also waits for the stdout pipe to reach EOF, which a descendant can hold
    open after the child has gone. The drainer is cancelled in the ``finally``
    block rather than awaited within the grace window, whose bound is for the
    child, not for an unrelated pipe holder. ``kill()`` has already ended the
    child before the second window, so the escalation is bounded whatever the
    pipe does.
    """
    drainer = asyncio.create_task(_discard(process.stdout))
    try:
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
        try:
            await _await_exit(process)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await _await_exit(process)
    finally:
        drainer.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await drainer
        # ``kill()`` ends the direct child, but a descendant holding the merged
        # stdout pipe keeps the read transport live; CPython only drops it on
        # disconnection. Close it explicitly so teardown leaves no descriptor
        # behind, without waiting for that descendant's EOF.
        _close_stdout(process)


async def reap_merged_output_child(
    process: asyncio.subprocess.Process,
    *,
    cancellation: asyncio.CancelledError | None = None,
) -> None:
    """Drain and reap a child after its bounded stdout reader has stopped.

    For example, a child blocked writing excess diagnostics is terminated
    while stdout is discarded in chunks, so its pipe cannot stall ``wait``.

    Parameters
    ----------
    process : asyncio.subprocess.Process
        The test harness's owned child.
    cancellation : asyncio.CancelledError or None, optional
        An incoming cancellation to preserve through bounded teardown.

    Raises
    ------
    asyncio.CancelledError
        If the caller was cancelled; the child is nevertheless reaped first.
    """
    cleanup = asyncio.create_task(_bounded_terminate(process))
    was_cancelled = False
    # asyncio.wait observes completion without transferring either the caller's
    # cancellation or the cleanup's exception; the task owns its own bound.
    while not cleanup.done():
        try:
            await asyncio.wait({cleanup})
        except asyncio.CancelledError:
            was_cancelled = True
    if cancellation is not None:
        raise cancellation from cleanup.exception()
    if was_cancelled:
        raise asyncio.CancelledError from cleanup.exception()
    await cleanup


async def _bounded_terminate(process: asyncio.subprocess.Process) -> None:
    """Terminate within the seven-second backstop."""
    async with asyncio.timeout(BACKSTOP_SECONDS):
        await _terminate(process)
