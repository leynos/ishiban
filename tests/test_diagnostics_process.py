"""Prove the diagnostics boundary never stalls the caller, at a process edge.

These tests start a real child, so the claim is about the process the collector
runs in, not an in-process mock. The child is bounded and reaped on every exit
path.
"""

import asyncio
import contextlib
import os
import pathlib
import signal
import sys
import time
import typing as typ

import pytest
from serve_process_support import end, finish, start_collect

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
async def test_a_stalled_sink_ends_within_the_documented_limit() -> None:
    """The whole run is bounded by the shutdown limit, not the stalled sink."""
    started = asyncio.get_running_loop().time()
    await _run_child()
    elapsed = asyncio.get_running_loop().time() - started

    # One earlier flush takes two seconds, and shutdown up to eight and a half.
    assert elapsed < 16, (
        "The child must finish well within the deadline even with a stuck handler."
    )


# Fill the pipe, so that records wait in the queue, then stop as an operator would.
_BURST = 500
_STOPPING = f"""
import signal
from ishiban import command_diagnostics, diagnostics

with command_diagnostics.owned_stderr_handler():
    for index in range({_BURST}):
        diagnostics.get_logger("ishiban.collector").warning(f"n={{index}} " + "x" * 400)
    print("stopping", flush=True)
    signal.raise_signal(signal.SIGTERM)
"""


# The same burst, but the command returns by itself instead of being stopped.
_RETURNING = _STOPPING.replace("    signal.raise_signal(signal.SIGTERM)\n", "")


@contextlib.asynccontextmanager
async def _paused_reader(
    stderr: int, source: str = _STOPPING
) -> cabc.AsyncIterator[asyncio.subprocess.Process]:
    """Start a child whose standard error nobody reads yet, and never leave it.

    Pass ``asyncio.subprocess.PIPE``, or a descriptor that the test owns.

    Yields
    ------
    asyncio.subprocess.Process
        The child, which has queued every record and is stopping.
    """
    # A small limit keeps asyncio from reading the whole stream ahead of the test.
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        source,
        stdout=asyncio.subprocess.PIPE,
        stderr=stderr,
        limit=1,
    )
    try:
        if process.stdout is None:
            pytest.fail("The pipe carries the readiness line.")
        async with asyncio.timeout(CHILD_DEADLINE_SECONDS):
            await process.stdout.readexactly(len("stopping\n"))
        yield process
    finally:
        await end(process)


@pytest.mark.parametrize(
    ("source", "pause_seconds", "is_signalled"),
    [
        pytest.param(_STOPPING, 3, False, id="stopping"),
        pytest.param(_RETURNING, 1, True, id="signalled-while-returning"),
    ],
)
@pytest.mark.asyncio
async def test_a_slow_reader_receives_every_record(
    source: str, pause_seconds: float, *, is_signalled: bool
) -> None:
    """Neither a long pause nor a signal in the last drain loses a record."""
    async with _paused_reader(asyncio.subprocess.PIPE, source) as process:
        await asyncio.sleep(pause_seconds)
        if is_signalled:
            process.send_signal(signal.SIGTERM)
        _, stderr = await finish(process, CHILD_DEADLINE_SECONDS)
    assert stderr.count(b"[WARN] n=") == _BURST, "Wait for the reader to resume."
    assert process.returncode == -signal.SIGTERM, "Keep the signal's exit status."


@pytest.mark.asyncio
async def test_a_child_that_never_reports_readiness_is_reaped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The wait for readiness can fail before a caller holds the process."""
    statuses = []
    reap = end

    async def recorded(process: asyncio.subprocess.Process) -> None:
        """Keep the exit status that the cleanup leaves."""
        await reap(process)
        statuses.append(process.returncode)

    monkeypatch.setitem(globals(), "end", recorded)
    monkeypatch.setitem(globals(), "CHILD_DEADLINE_SECONDS", 1)
    with pytest.raises(TimeoutError):
        async with _paused_reader(
            asyncio.subprocess.PIPE, "import time; time.sleep(60)"
        ):
            pytest.fail("The child was never ready.")
    assert statuses == [-signal.SIGKILL], "Leave no child behind."


# This sink fails every flush, but standard error still has a reader.
_UNCONFIRMED = """
import threading
from ishiban import command_diagnostics, diagnostics

class Unconfirmed:
    dispatched = 0
    batch = threading.Event()

    def handle(self, *_record):
        self.dispatched += 1
        if self.dispatched % 128 == 0:
            self.batch.set()

    def flush(self): return False

with command_diagnostics.owned_stderr_handler():
    root = diagnostics.get_logger("root")
    witness = Unconfirmed()
    root.add_handler(witness)
"""
_KEEP_ONE = (
    _UNCONFIRMED + '    diagnostics.get_logger("ishiban.collector").warning("kept")'
)


@pytest.mark.asyncio
async def test_a_command_reports_that_shutdown_gave_up() -> None:
    """An operator who can still read learns that records may be missing."""
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", _KEEP_ONE, stderr=asyncio.subprocess.PIPE
    )
    _, stderr = await finish(process, CHILD_DEADLINE_SECONDS)
    record, report = stderr.decode().splitlines()
    assert record == "ishiban.collector [WARN] kept", "Write the accepted record."
    assert "records abandoned at shutdown reason=deadline" in report, "Report once."
    assert process.returncode == 0, "Keep the command's exit status."


@pytest.mark.asyncio
async def test_stream_overflow_is_absent_from_root_dispatch_count() -> None:
    """A full stream queue loses records even when the root dispatches all."""
    # Wait for the second handler after each small batch to prevent root
    # dispatch drops. The reader stays paused until the stream queue fills.
    source = (
        _UNCONFIRMED
        + """
    for _ in range(32):
        for _ in range(128):
            root.warning("probe " + "x" * 400)
        if not witness.batch.wait(5):
            raise RuntimeError("The root logger failed to dispatch a batch.")
        witness.batch.clear()
    print("stopping", flush=True)
    print(witness.dispatched, flush=True)
    # Drain accepted records first so the gap can only be stream overflow.
    root.remove_handler(witness)
    if not root.flush_handlers():
        raise RuntimeError("The stream did not finish draining.")
    root.add_handler(witness)
"""
    )
    async with _paused_reader(asyncio.subprocess.PIPE, source) as process:
        stdout, stderr = await finish(process, CHILD_DEADLINE_SECONDS)
    assert process.returncode == 0, "Overflow must not fail the command."
    dispatched = int(stdout)
    assert dispatched == 4096, "The second handler must see every record."
    assert 0 < stderr.count(b"[WARN] probe ") < dispatched, (
        "The stream must both accept and refuse records."
    )
    assert stderr.endswith(b" root_dispatch_dropped=0\n"), (
        "The root counter excludes the stream handler's own losses."
    )


@pytest.mark.asyncio
async def test_a_timed_out_child_with_a_full_pipe_is_reaped() -> None:
    """Cleanup drains the paused pipe and keeps the original failure."""
    async with (
        _paused_reader(asyncio.subprocess.PIPE) as process,
        asyncio.timeout(CHILD_DEADLINE_SECONDS),
    ):
        with pytest.raises(TimeoutError):
            await finish(process, 0)
    assert process.returncode == -signal.SIGKILL, "Leave no child behind."


@pytest.mark.asyncio
async def test_a_failed_start_reports_the_first_line(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cleanup must not replace the reason that a collector did not start."""
    stand_in = tmp_path / "python"
    stand_in.write_text("#!/bin/sh\necho unready\nexec sleep 60\n", encoding="utf-8")
    stand_in.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(stand_in))
    with pytest.raises(pytest.fail.Exception, match="did not start: b'unready"):
        await start_collect(tmp_path, workspace_id="w1")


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
    async with contextlib.AsyncExitStack() as stack:
        try:
            process = await stack.enter_async_context(_paused_reader(write_end))
        finally:
            os.close(write_end)
        started = time.monotonic()
        await finish(process, CHILD_DEADLINE_SECONDS)
        elapsed = time.monotonic() - started
    stderr = await asyncio.to_thread(reader.read)
    assert process.returncode == -signal.SIGTERM, "End by the signal, not by the test."
    assert elapsed < 12, "Allow nine seconds, and three for a loaded host."
    assert 0 < stderr.count(b"[WARN] n=") < _BURST, "The pipe must have been full."
