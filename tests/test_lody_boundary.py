"""Real subprocess boundary tests use a deterministic read-only fake Lody.

Cuprum owns the child here; the tests read the operating system's own evidence
through Cuprum's structured execution events and a PID probe. They never patch
Cuprum internals, so the evidence is independent of the library's assumptions.
"""

import asyncio
import signal
import time
import typing as typ

import msgspec
import pytest
from lody_process_support import (
    FakeLodyOptions,
    create_fake_lody,
    exit_events,
    pid_is_gone,
    recorded_executions,
)

from ishiban import lody
from ishiban.lody import read_catalogue

if typ.TYPE_CHECKING:
    import pathlib

    from ishiban.protocol import Catalogue


def _wait_for_file(path: pathlib.Path, failure_message: str) -> None:
    """Bound polling for a native side effect that has no asyncio notifier.

    For example, a fake child's TERM marker becomes visible to the test thread.
    """
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.01)
    pytest.fail(failure_message)


def _wait_for_pid(path: pathlib.Path, failure_message: str) -> int:
    """Wait until ``path`` holds a parseable PID, then return it.

    A file that exists may still be mid-write, so an empty or partial file is
    retried rather than misread as a complete PID.

    Returns
    -------
    int
        The fully written PID.

    Raises
    ------
    AssertionError
        If no parseable PID appears within the deadline.
    """
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            return int(path.read_text())
        except FileNotFoundError, ValueError:
            time.sleep(0.01)
    raise AssertionError(failure_message)


async def _read_catalogue_with_exits(
    executable: pathlib.Path,
) -> tuple[Catalogue, list[int | None]]:
    """Read one catalogue and return it with its child's observed exit codes.

    The read is bounded to nine seconds, matching the teardown expectations the
    caller asserts against. A child that was never spawned reports a ``None``
    exit code.

    Returns
    -------
    tuple of Catalogue and list of int or None
        The decoded catalogue and the exit code of each child this read started.
    """
    with recorded_executions() as events:
        catalogue = await asyncio.wait_for(
            read_catalogue("leynos", str(executable)), timeout=9
        )
    return catalogue, [event.exit_code for event in exit_events(events, executable)]


def _term_resistant_executable(
    directory: pathlib.Path, marker: pathlib.Path | None = None
) -> pathlib.Path:
    """Write a child that emits JSON, then fills stdout after ignoring TERM.

    Returns
    -------
    pathlib.Path
        A fake executable that lingers after ten megabytes of extra output.
    """
    payload = msgspec.json.encode({
        "ok": True,
        "workspaceId": "workspace",
        "sessions": [],
    }).decode()
    mark_term = f"    pathlib.Path({str(marker)!r}).touch()\n" if marker else ""
    executable, _ = create_fake_lody(
        directory,
        "import signal\n"
        "saw_term = False\n"
        "def note_term(_signal, _frame):\n"
        "    global saw_term\n"
        f"{mark_term}"
        "    saw_term = True\n"
        "signal.signal(signal.SIGTERM, note_term)\n"
        f"sys.stdout.write({payload!r})\n"
        "sys.stdout.flush()\n"
        "while not saw_term:\n"
        "    time.sleep(0.01)\n"
        "payload = 'x' * 10_000_000",
        linger_after_output=120,
    )
    return executable


@pytest.mark.parametrize(
    ("is_term_ignored", "expected_exit_code"),
    [(False, -signal.SIGTERM), (True, -signal.SIGKILL)],
    ids=["graceful-sigterm", "term-resistant-sigkill"],
)
@pytest.mark.asyncio
async def test_catalogue_reader_stops_after_complete_json(
    tmp_path: pathlib.Path,
    *,
    is_term_ignored: bool,
    expected_exit_code: int,
) -> None:
    """A complete snapshot closes and reaps even a TERM-resistant child."""
    payload = msgspec.json.encode({
        "ok": True,
        "workspaceId": "workspace",
        "sessions": [],
    }).decode()
    ignore_term = (
        "import signal\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        if is_term_ignored
        else ""
    )
    pid_file = tmp_path / "child.pid"
    executable, _ = create_fake_lody(
        tmp_path,
        f"{ignore_term}payload = {payload!r}",
        linger_after_output=120,
        options=FakeLodyOptions(pid_file=pid_file),
    )
    catalogue, exits = await _read_catalogue_with_exits(executable)
    assert catalogue.workspace_id == "workspace", (
        "A complete response must preserve the configured workspace identity."
    )
    assert catalogue.sessions == [], (
        "An explicit empty list must return despite the lingering transport."
    )
    assert exits == [expected_exit_code], (
        "The completed read must stop its child with the documented signal."
    )
    pid = int(pid_file.read_text())
    assert pid_is_gone(pid), (
        "The stopped child must be reaped before the reader returns."
    )


@pytest.mark.asyncio
async def test_term_resistant_child_with_full_stdout_is_reaped_after_early_json(
    tmp_path: pathlib.Path,
) -> None:
    """A TERM-resistant child that floods stdout is killed after an early JSON read."""
    pid_file = tmp_path / "child.pid"
    payload = msgspec.json.encode({
        "ok": True,
        "workspaceId": "workspace",
        "sessions": [],
    }).decode()
    executable, _ = create_fake_lody(
        tmp_path,
        "import signal\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"sys.stdout.write({payload!r})\n"
        "sys.stdout.flush()\n"
        # Ten more megabytes cannot fit the pipe, so the child blocks writing
        # and only SIGKILL can stop it. ``payload`` stays empty so the wrapper's
        # trailing write adds nothing after the flood.
        "sys.stdout.write('x' * 10_000_000)\n"
        "payload = ''",
        linger_after_output=120,
        options=FakeLodyOptions(pid_file=pid_file),
    )
    catalogue, exits = await _read_catalogue_with_exits(executable)
    assert catalogue.workspace_id == "workspace", (
        "A catalogue must be read even when the child floods stdout afterwards."
    )
    assert exits == [-signal.SIGKILL], (
        "A TERM-resistant flooding child must be killed, not merely terminated."
    )
    pid = int(pid_file.read_text())
    assert pid_is_gone(pid), (
        "The flooded child must be reaped before the early JSON read returns."
    )


@pytest.mark.asyncio
async def test_cancelling_a_read_still_reaps_term_resistant_child(
    tmp_path: pathlib.Path,
) -> None:
    """Cancellation during the grace period must finish owned child cleanup."""
    marker = tmp_path / "term-received"
    executable = _term_resistant_executable(tmp_path, marker)
    with recorded_executions() as events:
        task = asyncio.create_task(read_catalogue("leynos", str(executable)))
        await asyncio.to_thread(
            _wait_for_file,
            marker,
            "The fake child did not acknowledge SIGTERM.",
        )
        assert task.cancel(), "The live catalogue read must accept cancellation."
        await asyncio.sleep(0)
        assert task.cancel(), "Repeated cancellation must not abandon child cleanup."
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=9)
    assert exit_events(events, executable), (
        "Cancellation must still leave an exit event for the one owned child."
    )


@pytest.mark.asyncio
async def test_observer_eof_ends_lines_without_inventing_records(
    tmp_path: pathlib.Path,
) -> None:
    """An observer EOF closes the line stream cleanly, leaving the exit check up.

    ``observer_lines`` reports transport end as ordinary completion; the
    collector decides that an observer exit is a protocol failure, so no record
    is invented here.
    """
    executable, _ = create_fake_lody(tmp_path, "payload = ''")
    from ishiban.lody_observer import observer_lines

    received: list[bytes] = []
    async with observer_lines(
        "leynos", executable=str(executable), max_line_bytes=1024
    ) as lines:
        received.extend([line async for line in lines])
    assert not received, "An empty observer stream yields no records."


@pytest.mark.asyncio
async def test_cancelling_observer_consumption_propagates_and_reaps_child(
    tmp_path: pathlib.Path,
) -> None:
    """A caller cancelled mid-teardown still sees CancelledError, child reaped."""
    from ishiban.lody_observer import observer_lines

    pid_file = tmp_path / "child.pid"
    executable, _ = create_fake_lody(
        tmp_path,
        "payload = ''",
        # Stays alive and keeps the pipe open so teardown is actually in flight
        # when the caller cancels.
        linger_after_output=120,
        options=FakeLodyOptions(pid_file=pid_file),
    )
    started = asyncio.Event()

    async def consume() -> None:
        """Read the observer until the surrounding task is cancelled."""
        async with observer_lines(
            "leynos", executable=str(executable), max_line_bytes=1024
        ) as lines:
            started.set()
            async for _line in lines:
                pass

    task = asyncio.create_task(consume())
    await asyncio.wait_for(started.wait(), timeout=3)
    # The child announces its PID before its first payload; wait for the fully
    # written PID (not merely the file) so cancellation cannot race a mid-write.
    pid = await asyncio.to_thread(
        _wait_for_pid, pid_file, "child did not announce its PID"
    )
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=9)
    assert pid_is_gone(pid), (
        "Caller cancellation must reap the observer before it propagates."
    )


@pytest.mark.asyncio
async def test_chunked_catalogue_is_decoded_once_when_its_root_is_complete(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Transport chunk count must not multiply full-buffer JSON decoding work."""
    payload = msgspec.json.encode({
        "ok": True,
        "workspaceId": "workspace",
        "sessions": [{"id": "session", "title": 'Nested {braces} and "quotes"'}],
    }).decode()
    # Emit the object five bytes at a time with a flush between writes, so the
    # parent observes several pipe reads before the root object closes.
    writes = "\n".join(
        f"sys.stdout.write({payload[offset : offset + 5]!r}); sys.stdout.flush();"
        " time.sleep(0.002)"
        for offset in range(0, len(payload), 5)
    )
    executable, _ = create_fake_lody(tmp_path, f"payload = ''\nimport time\n{writes}")
    decoded_lengths: list[int] = []
    original_decoder = lody.decode_catalogue

    def counted_decoder(data: bytes) -> Catalogue:
        """Count full-document work while exercising the real typed decoder.

        Returns
        -------
        Catalogue
            The catalogue produced by the original typed decoder.
        """
        decoded_lengths.append(len(data))
        return original_decoder(data)

    monkeypatch.setattr(lody, "decode_catalogue", counted_decoder)
    catalogue = await lody.read_catalogue("leynos", str(executable))
    assert catalogue.sessions[0].id == "session", (
        "Chunking and quoted structural characters must preserve catalogue facts."
    )
    assert decoded_lengths == [len(payload)], (
        "A complete catalogue must be decoded once, independent of pipe chunk count."
    )


@pytest.mark.asyncio
async def test_read_json_object_excludes_trailing_output_in_one_chunk(
    tmp_path: pathlib.Path,
) -> None:
    """A trailing flood in the same write cannot leak past the closing brace.

    The reader returns only through the root object's closing delimiter, so a
    later decode never sees the trailing bytes as part of the object.
    """
    body = msgspec.json.encode({"ok": True, "value": "x" * 64}).decode()
    executable, _ = create_fake_lody(
        tmp_path,
        # One write: the object, then a flood with no intervening flush, so the
        # parent may observe both in a single chunk.
        f"payload = {body!r} + '\\n' + 'y' * 4096",
        linger_after_output=5,
    )
    data = await lody.read_json_object(
        ("session", "list", "--json"),
        executable=str(executable),
        limits=lody.ReadLimits(1_048_576, 10.0),
    )
    assert data == body.encode(), "Only the JSON object through its brace is returned."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("size", "is_accepted"),
    [(1024, True), (1025, False)],
    ids=["at-bound", "one-over"],
)
async def test_run_bytes_accepts_exactly_the_bound_and_rejects_one_over(
    tmp_path: pathlib.Path, *, size: int, is_accepted: bool
) -> None:
    """The complete-capture bound accepts its limit and rejects one more byte."""
    from ishiban.commands import GH, ByteRead, Command, run_bytes
    from ishiban.protocol import ProtocolError

    executable, _ = create_fake_lody(tmp_path, f"payload = 'z' * {size}")
    read = ByteRead(1024, 10.0, b"", "CLI response exceeds its bound.")
    command = Command(GH, str(executable), ())
    if is_accepted:
        output, code = await run_bytes(command, read=read)
        assert output == b"z" * size, "A payload at the bound is returned whole."
        assert code == 0, "A payload at the bound completes with a zero exit."
    else:
        with pytest.raises(ProtocolError, match="exceeds its bound"):
            await run_bytes(command, read=read)
