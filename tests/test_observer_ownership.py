"""Run real collectors that compete to observe one workspace (#213)."""

import contextlib
import dataclasses as dc
import json
import os
import signal
import subprocess  # ruff: ignore[suspicious-subprocess-import] - the contract is between operating system processes.
import sys
import time
import typing as typ

import pytest

from ishiban.lody_admission import ACTIVE, shared_budget
from ishiban.lody_budget import opaque
from ishiban.observer_ownership import ObserverHeldError, observer_ownership
from tests.lody_process_support import create_fake_lody

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

# Each test starts two or more interpreters, which is slow on a busy machine.
pytestmark = pytest.mark.timeout(120)

# A shell makes its background jobs ignore SIGINT, and children inherit that. Undo
# it, so that the collectors stop however the tests were started.
_MAIN = """
import signal
signal.signal(signal.SIGINT, signal.default_int_handler)
from ishiban.cli import app
app()
"""
_COLLECT = (sys.executable, "-c", _MAIN, "collect", "--no-github")
_REFUSED = "Another collector already observes workspace"


@dc.dataclass(slots=True)
class _Host:
    """Run collectors that share one user's state root and one fake Lody."""

    root: pathlib.Path
    running: list[subprocess.Popen[str]] = dc.field(default_factory=list)
    owned: contextlib.ExitStack = dc.field(default_factory=contextlib.ExitStack)

    def install(self, *, observer_seconds: float) -> None:
        """Provide an observer that prints one record and stays that long."""
        record = '{"type":"observer.heartbeat"}\n'
        executable, _calls = create_fake_lody(
            self.root / "bin", f"payload = {record!r}", linger_after_output=0
        )
        source = executable.read_text(encoding="utf-8")
        executable.write_text(
            source.replace("time.sleep(0)", f"time.sleep({observer_seconds})"),
            encoding="utf-8",
        )
        executable.rename(self.root / "bin" / "lody")

    @property
    def attachments(self) -> int:
        """How often any collector started the observer."""
        calls = self.root / "bin" / "calls.log"
        if not calls.exists():
            return 0
        return calls.read_text(encoding="utf-8").count("session\tobserve")

    def prepare(self, name: str, workspace: str, selector: str) -> pathlib.Path:
        """Save an identity, so that startup needs no discovery or spacing.

        Returns
        -------
        pathlib.Path
            A state directory outside the default root.
        """
        state = self.root / name
        state.mkdir()
        marker = {"workspaceId": workspace, "selector": selector}
        (state / "workspace.json").write_text(json.dumps(marker), encoding="utf-8")
        budget = self.root / "xdg" / "ishiban-lody-admission" / opaque(selector)
        budget.mkdir(parents=True, exist_ok=True)
        later = time.time() + 3600
        seed = {"fresh": {"session.list": later}, "offline_after": later}
        if not (budget / "budget.json").exists():
            (budget / "budget.json").write_text(json.dumps(seed), encoding="utf-8")
        return state

    def collect(
        self, name: str, workspace: str = "w1", selector: str = "leynos"
    ) -> subprocess.Popen[str]:
        """Start one real collector with its own state directory.

        Returns
        -------
        subprocess.Popen
            The running command.
        """
        state = self.prepare(name, workspace, selector)
        process = self.owned.enter_context(
            subprocess.Popen(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed interpreter and fixture PATH.
                [*_COLLECT, "--workspace", selector, "--state-directory", str(state)],
                cwd=self.root,
                env={
                    "PATH": f"{self.root / 'bin'}{os.pathsep}{os.defpath}",
                    "PYTHONUNBUFFERED": "1",
                    "XDG_STATE_HOME": str(self.root / "xdg"),
                },
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                start_new_session=True,
            )
        )
        self.running.append(process)
        return process

    def incumbent(self) -> subprocess.Popen[str]:
        """Start the first collector and wait until it observes.

        Returns
        -------
        subprocess.Popen
            The collector that owns workspace ``w1``.
        """
        self.collect("one")
        self.wait_for_attachments(1, seconds=30)
        return self.running[0]

    def wait_for_attachments(self, count: int, seconds: float = 30) -> None:
        """Wait until the observer has started that many times."""
        deadline = time.monotonic() + seconds
        while self.attachments < count:
            assert time.monotonic() < deadline, f"Attached {self.attachments} times."
            time.sleep(0.05)

    def stop(self) -> None:
        """Kill and reap every process group."""
        for process in self.running:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
        self.owned.close()


@pytest.fixture
def host(tmp_path: pathlib.Path) -> cabc.Iterator[_Host]:
    """Provide a machine whose observer stays attached.

    Yields
    ------
    _Host
        Starts collectors and reaps them afterwards.
    """
    machine = _Host(tmp_path)
    machine.install(observer_seconds=120)
    try:
        yield machine
    finally:
        machine.stop()


def _refusal(process: subprocess.Popen[str]) -> str:
    """Return why a collector refused to start.

    Returns
    -------
    str
        Its output, with the terminal's line wrapping removed.
    """
    output, _ = process.communicate(timeout=30)
    assert process.returncode != 0, f"It must refuse to start: {output}"
    text = " ".join(output.replace("│", " ").split())
    assert _REFUSED in text, output
    return text


def test_simultaneous_collectors_attach_once(host: _Host) -> None:
    """Different directories and selector aliases still name one workspace."""
    pair = [host.collect("one"), host.collect("two", selector="alias")]
    deadline = time.monotonic() + 30
    while all(process.poll() is None for process in pair):
        assert time.monotonic() < deadline, "One of the two must give way."
        time.sleep(0.05)
    loser = next(process for process in pair if process.poll() is not None)
    _refusal(loser)
    host.wait_for_attachments(1)
    winner = next(process for process in pair if process is not loser)
    assert winner.poll() is None, "The other collector keeps observing."
    assert host.attachments == 1, "The workspace has one observer."


def test_a_late_collector_leaves_the_incumbent_alone(host: _Host) -> None:
    """The refusal names the incumbent, which keeps observing."""
    first = host.incumbent()
    reason = _refusal(host.collect("two"))
    assert f"process {first.pid}" in reason, "Say which process to look at."
    assert first.poll() is None, "Contention does not stop the incumbent."


@pytest.mark.parametrize("ending", [signal.SIGINT, signal.SIGKILL])
def test_a_finished_collector_hands_over(host: _Host, ending: signal.Signals) -> None:
    """An interrupt and a crash both free the workspace at once."""
    with host.incumbent() as first:
        first.send_signal(ending)
    host.collect("two", selector="alias")
    host.wait_for_attachments(2)


def test_distinct_workspaces_run_together(host: _Host) -> None:
    """Ownership covers one workspace, not the whole machine."""
    pair = [host.collect("one"), host.collect("two", "w2", "other")]
    host.wait_for_attachments(len(pair))
    assert [process.poll() for process in pair] == [None, None], "Both continue."


def test_ownership_lasts_between_connections(tmp_path: pathlib.Path) -> None:
    """A collector waiting to reconnect still owns its workspace."""
    machine = _Host(tmp_path)
    machine.install(observer_seconds=0)
    try:
        first = machine.collect("one")
        machine.wait_for_attachments(1)
        time.sleep(0.5)
        _refusal(machine.collect("two", selector="alias"))
        machine.wait_for_attachments(2)
        assert first.poll() is None, "The incumbent reconnects by itself."
    finally:
        machine.stop()


@pytest.mark.asyncio
async def test_bounded_reads_continue_while_a_collector_observes(
    tmp_path: pathlib.Path,
) -> None:
    """Holding a workspace does not hold the budget's transaction lock."""
    with shared_budget(tmp_path / "state", "leynos"):
        admission = ACTIVE.get()
        assert admission is not None, "The scope binds an admission."
        with observer_ownership("w1", tmp_path):
            assert await admission.apply(lambda state: state.sequence) == 0, (
                "Another worker can still use the budget."
            )
            with pytest.raises(ObserverHeldError), observer_ownership("w1", tmp_path):
                pytest.fail("One process must not observe twice either.")


def test_a_holder_without_a_record_is_still_respected(tmp_path: pathlib.Path) -> None:
    """The lock decides. Its text only helps the operator."""
    with (
        shared_budget(tmp_path / "state", "leynos"),
        observer_ownership("w1", tmp_path),
    ):
        lock = next((tmp_path / "ishiban-lody-admission" / "observers").iterdir())
        lock.write_text("not json", encoding="utf-8")
        with contextlib.ExitStack() as second, pytest.raises(ObserverHeldError) as held:
            second.enter_context(observer_ownership("w1", tmp_path))
    assert held.value.holder is None, "Report no holder rather than guess."
