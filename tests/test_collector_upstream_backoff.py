"""An observer that Lody ends after an error record is retried in minutes."""

import asyncio
import pathlib
import sys

import pytest
from storage_support import as_snapshot

from ishiban import collector as observation
from ishiban.collector import CollectorOptions
from ishiban.observer_backoff import UPSTREAM_FLOOR_SECONDS
from ishiban.storage import Store
from ishiban.task_ownership import cancel_and_reap

FIXTURES = pathlib.Path(__file__).parent / "fixtures"
_REFRESH_INTERVAL = 300


def _exiting_lody(directory: pathlib.Path, *, has_error: bool) -> pathlib.Path:
    """Write a fake CLI whose observer prints its stream and then exits.

    Returns
    -------
    pathlib.Path
        The executable, which mirrors Lody 0.118 after a Streams 429 when
        ``has_error`` is set.
    """
    catalogue = (FIXTURES / "lody-catalogue.json").read_text()
    events = (FIXTURES / "lody-observer.jsonl").read_text()
    if has_error:
        events += (FIXTURES / "lody-observer-error.jsonl").read_text()
    executable = directory / "fake-lody"
    executable.write_text(
        f"#!{sys.executable}\nimport sys\n"
        f"catalogue = {catalogue!r}\nevents = {events!r}\n"
        "print(catalogue if 'list' in sys.argv else events, end='', flush=True)\n"
    )
    executable.chmod(0o700)
    return executable


class _ReconnectWait:
    """Capture the first reconnect delay and hold the collector there."""

    def __init__(self) -> None:
        """Start before any reconnect."""
        self.delays: list[float] = []
        self.refresh_delay = 0.0
        self.reached = asyncio.Event()
        self.refreshed_while_waiting = asyncio.Event()

    async def sleep(self, delay: float) -> None:
        """Hold every wait, noting the reconnect wait and later refreshes.

        A refresh-period wait that starts after the reconnect wait proves a
        whole catalogue refresh, including its health write, ran meanwhile.
        """
        if delay not in {_REFRESH_INTERVAL, 30}:
            self.delays.append(delay)
            self.reached.set()
        elif self.reached.is_set():
            self.refresh_delay = delay
            self.refreshed_while_waiting.set()
        await asyncio.Event().wait()


async def _first_reconnect(
    tmp_path: pathlib.Path, *, has_error: bool
) -> tuple[float, dict[str, object]]:
    """Run one generation to its exit and return the wait and collector health.

    After a refusal, the health is read once a catalogue refresh has completed
    during the wait.

    Returns
    -------
    tuple of float and dict
        The first reconnect delay and the persisted collector state.
    """
    executable = _exiting_lody(tmp_path, has_error=has_error)
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'backoff.sqlite3'}", "workspace")
    await store.initialize()
    wait = _ReconnectWait()
    collector = observation.Collector(
        store,
        "leynos",
        options=CollectorOptions(
            executable=str(executable), github=False, sleep=wait.sleep
        ),
    )
    task = asyncio.create_task(collector.run())
    try:
        async with asyncio.timeout(9):
            await wait.reached.wait()
            if has_error:
                await wait.refreshed_while_waiting.wait()
        state = as_snapshot(await store.snapshot())["collector"]
    finally:
        await cancel_and_reap((task,))
        await store.close()
    return wait.delays[0], dict(state)


@pytest.mark.asyncio
async def test_exit_after_a_lody_error_waits_at_least_a_minute(
    tmp_path: pathlib.Path,
) -> None:
    """Lody's refusal is retried in minutes, while the catalogue is still polled."""
    delay, state = await _first_reconnect(tmp_path, has_error=True)
    assert delay >= UPSTREAM_FLOOR_SECONDS, (
        "Re-joining every room within seconds would renew the rate limit."
    )
    assert state["state"] == "disconnected", "The refused observer is not following."
    assert state["lastError"] == (
        "Lody observer error: Streams sync failed: server_error; observer exited."
    ), "A refresh during the wait must not report the observer as following."


@pytest.mark.asyncio
async def test_plain_exit_still_reconnects_quickly(tmp_path: pathlib.Path) -> None:
    """Without an error record, an exit keeps the short first retry."""
    delay, state = await _first_reconnect(tmp_path, has_error=False)
    assert delay < 3, "A plain exit keeps the one-second first retry."
    assert str(state["lastError"]).startswith("Observer exited"), (
        "A plain exit is not reported as Lody's refusal."
    )


@pytest.mark.asyncio
async def test_poll_only_reconciles_without_opening_a_stream(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Polling publishes the startup catalogue and owns its readers until stopped."""
    wait = _ReconnectWait()
    wait.reached.set()
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'poll.sqlite3'}", "workspace")
    await store.initialize()
    monkeypatch.setattr(observation, "observer_lines", pytest.fail)
    collector = observation.Collector(
        store,
        "leynos",
        options=CollectorOptions(
            github=False,
            executable=str(_exiting_lody(tmp_path, has_error=True)),
            sleep=wait.sleep,
        ),
    )
    initial = await observation.read_catalogue("leynos", collector.executable)
    task = asyncio.create_task(collector.run(initial, poll_only=True))
    try:
        async with asyncio.timeout(9):
            await wait.refreshed_while_waiting.wait()
        snapshot = as_snapshot(await store.snapshot())
        health = snapshot["collector"]
        assert health["state"] == "disconnected", "Polling never claims a live stream."
        assert "Polling" in str(health["lastError"]), "Explain the disabled observer."
        assert len(snapshot["sessions"]) == 1, "Publish the startup catalogue."
        assert wait.refresh_delay == 30, "Polling must not sleep for five minutes."
        assert not wait.delays, "There must be no reconnect cycle."
    finally:
        await cancel_and_reap((task,))
        stopped = as_snapshot(await store.snapshot())["collector"]
        await store.close()
    assert stopped["state"] == "stopped", "Shutdown must release the generation."
