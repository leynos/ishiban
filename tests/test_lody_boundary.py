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
    create_fake_lody,
    exit_events,
    recorded_executions,
    wait_until_pid_is_gone,
)

from ishiban import lody
from ishiban.lody import read_catalogue
from ishiban.protocol import ProtocolError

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
        pid_file=pid_file,
    )
    with recorded_executions() as events:
        catalogue = await asyncio.wait_for(
            read_catalogue("leynos", str(executable)), timeout=9
        )
    assert catalogue.workspace_id == "workspace", (
        "A complete response must preserve the configured workspace identity."
    )
    assert catalogue.sessions == [], (
        "An explicit empty list must return despite the lingering transport."
    )
    endings = exit_events(events, executable)
    assert [event.exit_code for event in endings] == [expected_exit_code], (
        "The completed read must stop its child with the documented signal."
    )
    pid = int(pid_file.read_text())
    assert await wait_until_pid_is_gone(pid), (
        "The stopped child must be reaped before the reader returns."
    )


@pytest.mark.asyncio
async def test_term_resistant_child_with_full_stdout_is_reaped_after_early_json(
    tmp_path: pathlib.Path,
) -> None:
    """A blocked stdout pipe cannot stall cleanup after a complete catalogue."""
    pid_file = tmp_path / "child.pid"
    executable, _ = create_fake_lody(
        tmp_path,
        "payload = 'x' * 10_000_000",
        linger_after_output=120,
        pid_file=pid_file,
    )
    payload = msgspec.json.encode({
        "ok": True,
        "workspaceId": "workspace",
        "sessions": [],
    }).decode()
    executable, _ = create_fake_lody(
        tmp_path,
        f"sys.stdout.write({payload!r})\n"
        "sys.stdout.flush()\n"
        "payload = 'x' * 10_000_000",
        linger_after_output=120,
        pid_file=pid_file,
    )
    with recorded_executions() as events:
        catalogue = await asyncio.wait_for(
            read_catalogue("leynos", str(executable)), timeout=9
        )
    assert catalogue.workspace_id == "workspace", (
        "A catalogue must be read even when the child floods stdout afterwards."
    )
    assert exit_events(events, executable), (
        "Cuprum must report the stopped child's own exit event."
    )
    pid = int(pid_file.read_text())
    assert await wait_until_pid_is_gone(pid), (
        "The flooded child must still be reaped after the early JSON read."
    )


@pytest.mark.asyncio
async def test_cancelling_a_read_still_reaps_term_resistant_child(
    tmp_path: pathlib.Path,
) -> None:
    """Cancellation during the grace period must finish owned child cleanup."""
    marker = tmp_path / "term-received"
    pid_file = tmp_path / "child.pid"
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
    command = lody.lody_command(
        "session", "observe", "--workspace", "leynos", "--all", "--jsonl", "--follow"
    )
    from ishiban.commands import observer_lines

    received: list[bytes] = []
    async with observer_lines(
        command, max_line_bytes=1024, lody_executable=str(executable)
    ) as lines:
        async for line in lines:
            received.append(line)
    assert received == [], "An empty observer stream yields no records."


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
