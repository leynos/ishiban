"""Exercise published setup and Act commands at safe process boundaries."""

import asyncio
import contextlib
import os
import pathlib
import shlex
import shutil
import signal
import sys
import time
import typing as typ

import pytest
from cmd_mox import Invocation, Response
from documentation_examples import load_user_guide_examples
from merged_output_process import reap_merged_output_child

if typ.TYPE_CHECKING:
    from cmd_mox import CmdMox

REPOSITORY_ROOT = pathlib.Path(__file__).resolve().parents[1]


async def _bounded_command_output(stdout: asyncio.StreamReader | None) -> bytes:
    """Read one test command's diagnostics without unbounded pipe growth.

    For example, the Make dry-run remains below 8 KiB while exposing its
    pytest environment assignment.

    Returns
    -------
    bytes
        At most 8 KiB of command output.

    Raises
    ------
    AssertionError
        If the stream is absent or prints beyond its byte limit.
    """
    if stdout is None:
        message = "Guide command output stream missing."
        raise AssertionError(message)
    try:
        output = await stdout.readexactly(8193)
    except asyncio.IncompleteReadError as exc:
        output = exc.partial
    if len(output) > 8192:
        message = "Guide command output exceeded 8 KiB."
        raise AssertionError(message)
    return output


async def _run_example(argv: list[str], cwd: pathlib.Path) -> str:
    """Run only whitelisted guide argv with bounded output and lifetime.

    For example, the real Make dry-run can expose its pytest environment
    without running test or Act recipes.

    Returns
    -------
    str
        At most 8 KiB of command output for assertions.

    Raises
    ------
    AssertionError
        If the command fails or exceeds its diagnostic output bound.
    asyncio.CancelledError
        If the caller cancels the command; the child is reaped first.
    """
    process = await asyncio.create_subprocess_exec(
        *argv,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    cancellation: asyncio.CancelledError | None = None
    try:
        async with asyncio.timeout(5):
            output = await _bounded_command_output(process.stdout)
            await process.wait()
        if process.returncode != 0:
            raise AssertionError(output.decode(errors="replace"))
        return output.decode(errors="replace")
    except asyncio.CancelledError as exc:
        cancellation = exc
        raise
    finally:
        await reap_merged_output_child(process, cancellation=cancellation)


@pytest.mark.asyncio
async def test_guide_command_overflow_reaps_child_with_full_pipe(
    tmp_path: pathlib.Path,
) -> None:
    """Excess diagnostics cannot strand a guide command's killed child."""
    script = tmp_path / "flood.py"
    script.write_text(
        "import os\nimport time\nos.write(1, b'x' * 1048576)\ntime.sleep(30)\n",
        encoding="utf-8",
    )
    started = time.monotonic()
    with pytest.raises(AssertionError, match="exceeded 8 KiB"):
        await asyncio.wait_for(
            _run_example([sys.executable, str(script)], tmp_path), timeout=9
        )
    assert time.monotonic() - started < 5, (
        "A guide command's excess output must stop promptly after bounded cleanup."
    )


@pytest.mark.asyncio
async def test_teardown_releases_stdout_held_by_a_surviving_descendant(
    tmp_path: pathlib.Path,
) -> None:
    """A descendant holding the merged pipe must not leave the read transport open.

    ``kill()`` ends the direct child, but its inherited stdout stays writable, so
    the transport would otherwise live until that descendant exits. Teardown
    closes it, leaving no descriptor behind for the rest of the test session.
    """
    script = tmp_path / "holder.py"
    pid_file = tmp_path / "descendant.pid"
    script.write_text(
        "import pathlib, subprocess, sys, time\n"
        # Detach a holder that inherits stdout and outlives its parent, and
        # publish its PID so the test can stop it rather than leave it running.
        "holder = subprocess.Popen("
        "[sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(holder.pid))\n"
        "sys.stdout.write('spawned\\n')\n"
        "sys.stdout.flush()\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(script),
        stdout=asyncio.subprocess.PIPE,
    )
    stdout = process.stdout
    assert stdout is not None, "The child must have a piped stdout to inspect."
    # ``StreamReader`` has no public accessor, so reach for its transport the
    # same way the helper does, before teardown may replace or clear it.
    transport = getattr(stdout, "_transport", None)
    assert transport is not None, "A piped reader must own a transport."
    try:
        # Wait for the holder to exist before tearing down, or the direct child
        # may be killed first and stdout really would disconnect on its own,
        # hiding the leak this test is about.
        announcement = await asyncio.wait_for(stdout.readline(), timeout=10)
        assert announcement.strip() == b"spawned", (
            "The holder child must announce itself."
        )
        await reap_merged_output_child(process)
        assert transport.is_closing(), (
            "Teardown must close the stdout transport a descendant still holds."
        )
    finally:
        # A failed setup, or the assertion above, must still reap the direct
        # child; and the detached holder has no other owner, so stop it here or
        # every run leaves a sleeping process behind.
        await _cancel_if_still_running(process)
        _stop_descendant(pid_file)


async def _cancel_if_still_running(process: asyncio.subprocess.Process) -> None:
    """Reap a child that a mid-test failure left alive.

    ``reap_merged_output_child`` is idempotent enough for a child that already
    exited, but calling it twice would re-run its bounded waits; check first.
    """
    if process.returncode is None:
        await reap_merged_output_child(process)


def _stop_descendant(pid_file: pathlib.Path) -> None:
    """Terminate the detached holder a test started, if it is still alive.

    The holder sleeps for thirty seconds; without this, each test run leaves a
    live process, because closing the direct child's stdout transport does not
    signal it. A PID that was never published, or has already exited, is
    treated as already clean.
    """
    pid = _read_pid(pid_file)
    if pid is not None:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


def _read_pid(pid_file: pathlib.Path) -> int | None:
    """Read a published descendant PID, tolerating a missing or partial file.

    Returns
    -------
    int or None
        The published PID, or ``None`` when the file is absent or unreadable.
    """
    try:
        return int(pid_file.read_text())
    except FileNotFoundError, ValueError:
        return None


@pytest.mark.asyncio
async def test_setup_commands_use_mocked_external_tools(
    tmp_path: pathlib.Path, cmd_mox: CmdMox
) -> None:
    """The three published setup lines reach their exact uv and Bun shims."""
    examples = load_user_guide_examples()
    commands = [shlex.split(line) for line in examples["setup"].splitlines()]
    assert len(commands) == 3, "The published setup must contain three commands."
    assert all(argv[0] in {"uv", "bun"} for argv in commands), (
        "Only mocked setup executables may be dispatched."
    )
    cmd_mox.mock("uv").with_args("sync", "--group", "dev").returns()

    def record_bun(_invocation: Invocation) -> Response:
        """Acknowledge only the shim, never an installation or browser build.

        Returns
        -------
        Response
            Empty successful output for the published Bun commands.
        """
        return Response()

    bun = cmd_mox.spy("bun").runs(record_bun)
    for argv in commands:
        assert not await _run_example(argv, tmp_path), (
            "The mocked setup command must pass without performing an install."
        )
    assert [invocation.args for invocation in bun.invocations] == [
        ["install", "--frozen-lockfile"],
        ["run", "build"],
    ], "The published Bun setup must install locked dependencies and build."


@pytest.mark.asyncio
async def test_install_command_reaches_the_uv_shim(
    tmp_path: pathlib.Path, cmd_mox: CmdMox
) -> None:
    """The documented installation targets the published project."""
    argv = shlex.split(load_user_guide_examples()["install"])
    assert argv == ["uv", "tool", "install", "--python", "3.14", "ishiban"], (
        "The documented installation must target the published project."
    )
    cmd_mox.mock("uv").with_args(
        "tool", "install", "--python", "3.14", "ishiban"
    ).returns()
    assert not await _run_example(argv, tmp_path), (
        "The mocked installation must reach the uv shim."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("example", "argv"),
    [
        ("collect-installed", ["collect", "--workspace", "leynos"]),
        ("serve-installed", ["serve"]),
    ],
    ids=["collect", "serve"],
)
async def test_installed_commands_reach_the_console_script(
    tmp_path: pathlib.Path,
    cmd_mox: CmdMox,
    example: str,
    argv: list[str],
) -> None:
    """Each installed-wheel example uses the console script directly."""
    documented = shlex.split(load_user_guide_examples()[example])
    assert documented == ["ishiban", *argv], (
        f"The {example} example must use the installed console script."
    )
    cmd_mox.mock("ishiban").with_args(*argv).returns()
    assert not await _run_example(documented, tmp_path), (
        f"The {example} command must reach the ishiban shim."
    )


@pytest.mark.asyncio
async def test_act_command_sets_pytest_environment_without_running_act(
    tmp_path: pathlib.Path, cmd_mox: CmdMox
) -> None:
    """The published make command expands to the opt-in pytest environment."""
    argv = shlex.split(load_user_guide_examples()["act-validation"])
    assert argv == ["make", "test", "WITH_ACT=1"], (
        "The documented opt-in must identify the existing Make target."
    )
    make = shutil.which("make")
    assert make is not None, "The local Makefile contract needs installed make."
    dry_run = await _run_example([make, "--dry-run", *argv[1:]], REPOSITORY_ROOT)
    pytest_lines = [line for line in dry_run.splitlines() if " -- pytest -v " in line]
    assert len(pytest_lines) == 1, "Dry-run must expose one pytest invocation."
    assert "RUN_ACT_VALIDATION=1" in pytest_lines[0], (
        "WITH_ACT=1 must reach pytest as the opt-in environment variable."
    )

    cmd_mox.mock("make").with_args("test", "WITH_ACT=1").returns()
    assert not await _run_example(argv, tmp_path), (
        "The published make argv must reach the mock without running Act."
    )
