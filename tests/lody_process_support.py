"""Shared plumbing for fake Lody subprocesses in reader tests.

The fake CLI is a real executable started by Cuprum, so Cuprum's structured
execution events report the PID, signal and exit status of a genuine child
rather than a mock's assumptions.
"""

import asyncio
import contextlib
import os
import pathlib
import sys
import typing as typ

import cuprum

if typ.TYPE_CHECKING:
    import collections.abc as cabc


def create_fake_lody(  # ruff: ignore[too-many-arguments] - each keyword states one fixture behaviour; tests set only the ones they need.
    directory: pathlib.Path,
    response_code: str,
    *,
    linger_after_output: float = 0,
    pid_file: pathlib.Path | None = None,
    trailing_output: int = 0,
) -> tuple[pathlib.Path, pathlib.Path]:
    """Write a fake CLI that logs arguments and emits the supplied response.

    Parameters
    ----------
    directory : pathlib.Path
        Directory that owns the executable and call log.
    response_code : str
        Python source that assigns the response text to ``payload``.
    linger_after_output : float, default 0
        Number of seconds the child remains alive after output is flushed.
    pid_file : pathlib.Path or None, optional
        When given, the child writes its own PID here before responding, so a
        test can confirm the operating system reaped it.
    trailing_output : int, default 0
        When positive, the child writes this many extra bytes after the
        response, so a reader that stops early leaves a blocked pipe behind.

    Returns
    -------
    tuple of pathlib.Path
        The executable path followed by the command invocation log path.
    """
    directory.mkdir(parents=True, exist_ok=True)
    call_log = pathlib.Path(directory, "calls.log")
    announce_pid = (
        f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()))\n"
        if pid_file is not None
        else ""
    )
    source = (
        f"#!{sys.executable}\n"
        "import os\n"
        "import pathlib\n"
        "import sys\n"
        "import time\n"
        f"call_log = pathlib.Path({str(call_log)!r})\n"
        "args = sys.argv[1:]\n"
        "with call_log.open('a', encoding='utf-8') as log:\n"
        "    log.write('\\t'.join(args) + '\\n')\n"
        f"{announce_pid}"
        f"{response_code}\n"
        "sys.stdout.write(payload)\n"
        "sys.stdout.flush()\n"
        f"sys.stdout.write('x' * {trailing_output})\n"
        "sys.stdout.flush()\n"
        f"time.sleep({linger_after_output!r})\n"
    )
    executable = pathlib.Path(directory, "fake-lody")
    executable.write_text(source, encoding="utf-8")
    executable.chmod(0o700)
    return executable, call_log


@contextlib.contextmanager
def recorded_executions() -> cabc.Iterator[list[cuprum.ExecEvent]]:
    """Record Cuprum's structured events for every child a test starts.

    For example, a bounded catalogue read leaves one ``exit`` event naming the
    signal that stopped its lingering child, with no access to Cuprum internals.

    Yields
    ------
    list of cuprum.ExecEvent
        Events in arrival order, appended by Cuprum's observe hook.
    """
    events: list[cuprum.ExecEvent] = []
    with cuprum.observe(events.append):
        yield events


def exit_events(
    events: cabc.Iterable[cuprum.ExecEvent],
    executable: pathlib.Path,
) -> list[cuprum.ExecEvent]:
    """Return the exit events belonging to the supplied fake executable.

    For example, a test filters out unrelated catalogue refreshes by path.

    Returns
    -------
    list of cuprum.ExecEvent
        ``exit`` phase events for this executable only.
    """
    return [
        event
        for event in events
        if event.phase == "exit" and event.resolved_path == str(executable)
    ]


@contextlib.contextmanager
def tracked_fake_lody_children() -> cabc.Iterator[list[cuprum.ExecEvent]]:
    """Record the real execution events of every fake Lody child a test starts.

    The fake executable is a real process, so Cuprum's ``exit`` event reports the
    signal or status the operating system observed. No collector seam is
    patched; ``observer_exits`` filters the live list by the fixture path.

    Yields
    ------
    list of cuprum.ExecEvent
        A live list of every event Cuprum emits inside the block.
    """
    events: list[cuprum.ExecEvent] = []
    with cuprum.observe(events.append):
        yield events


def observer_exits(
    events: cabc.Iterable[cuprum.ExecEvent], executable: pathlib.Path
) -> list[cuprum.ExecEvent]:
    """Return exit events for observer children of one fake executable.

    Returns
    -------
    list of cuprum.ExecEvent
        ``exit`` events whose argv is the follow-observer command.
    """
    return [
        event
        for event in exit_events(events, executable)
        if list(event.argv[1:3]) == ["session", "observe"]
    ]


def pid_is_gone(pid: int) -> bool:
    """Report whether the operating system no longer knows this child.

    Returns
    -------
    bool
        Whether a signal probe finds no process at ``pid``.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


async def wait_until_pid_is_gone(
    pid: int | None, *, deadline_seconds: float = 3
) -> bool:
    """Wait for a reaped child to disappear from the process table.

    Cuprum reports a PID only once a child has started, so a ``None`` PID is
    treated as "no process to wait for" and reports true.

    Returns
    -------
    bool
        Whether the PID disappeared within ``deadline_seconds`` seconds.
    """
    if pid is None:
        return True
    loop = asyncio.get_running_loop()
    deadline = loop.time() + deadline_seconds
    while loop.time() < deadline:
        if pid_is_gone(pid):
            return True
        await asyncio.sleep(0.01)
    return pid_is_gone(pid)


async def wait_for_calls(path: pathlib.Path, count: int = 1) -> list[str]:
    """Wait for the fake executable to record the requested command count.

    Returns
    -------
    list of str
        Recorded argument lines after at least ``count`` calls are present.

    Raises
    ------
    AssertionError
        If the expected command records do not appear within three seconds.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 3
    while loop.time() < deadline:
        lines = await asyncio.to_thread(_read_call_lines, path)
        if len(lines) >= count:
            return lines
        await asyncio.sleep(0.01)
    message = "The fake Lody executable did not record the expected commands."
    raise AssertionError(message)


def _read_call_lines(path: pathlib.Path) -> list[str]:
    """Read call records without blocking the event loop.

    Returns
    -------
    list of str
        Recorded command arguments, or an empty list before the first call.
    """
    if not path.exists():
        return []
    return path.read_text(encoding="utf-8").splitlines()
