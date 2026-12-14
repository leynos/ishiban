"""Exercise targeted child cleanup across a real collector disconnect.

The real-child regression drives ``ishiban.collector`` through a fake observer
that disconnects while a targeted stale-active read is in flight. It gates the
next generation write while checking that exactly one targeted child has exited
and been reaped.

The test reuses prior observation setup and session/turn identifiers from
``test_stale_active_reconciler_reconnect`` as ``reconnect_support``, child
tracking from ``lody_process_support``, and the opened database fixture from
``storage_support``. It complements the reconnect worker tests in
``tests/test_stale_active_reconciler_reconnect.py`` at the collector boundary.
"""

import asyncio
import sys
import typing as typ
from unittest import mock

import pytest
import test_stale_active_reconciler_reconnect as reconnect_support
from lody_process_support import pid_is_gone, tracked_fake_lody_children
from storage_support import opened_store

from ishiban import collector as observation
from ishiban import protocol, task_ownership
from ishiban.background_tasks import BackgroundTaskLookup

if typ.TYPE_CHECKING:
    import pathlib

    import cuprum

    from ishiban.storage import Store


def _disconnecting_lody(directory: pathlib.Path) -> pathlib.Path:
    """Create an observer that disconnects while a targeted child waits.

    Returns
    -------
    pathlib.Path
        Executable for a real, controlled subprocess boundary.
    """
    ready = (
        '{"version":1,"streamId":"observer","sequence":1,'
        '"observedAt":1,"workspaceId":"w1","type":"ready"}'
    )
    source = (
        f"#!{sys.executable}\n"
        "import pathlib, sys, time\n"
        f"root = pathlib.Path({str(directory)!r})\n"
        "args = sys.argv[1:]\n"
        "if '--all' in args:\n"
        "    launched = root / 'observer-count'\n"
        "    count = int(launched.read_text()) + 1 if launched.exists() else 1\n"
        "    launched.write_text(str(count))\n"
        f"    print({ready!r}, flush=True)\n"
        "    if count == 1:\n"
        "        while not (root / 'disconnect').exists(): time.sleep(0.01)\n"
        "    else:\n"
        "        while True: time.sleep(0.01)\n"
        "elif 'observe' in args:\n"
        "    while True: time.sleep(0.01)\n"
        "else:\n"
        "    sys.exit(2)\n"
    )
    executable = directory / "disconnecting-lody"
    executable.write_text(source, encoding="utf-8")
    executable.chmod(0o700)
    return executable


def _is_targeted(event: cuprum.ExecEvent, executable: pathlib.Path) -> bool:
    """Report whether an execution event is this fixture's targeted read.

    Returns
    -------
    bool
        True for ``session observe`` without ``--all`` from ``executable``.
    """
    argv = list(event.argv)
    return (
        event.resolved_path == str(executable)
        and "observe" in argv
        and "--all" not in argv
    )


async def _wait_for_targeted_start(
    events: list[cuprum.ExecEvent], executable: pathlib.Path
) -> cuprum.ExecEvent:
    """Wait until Cuprum reports the blocked targeted child as spawned.

    Returns
    -------
    cuprum.ExecEvent
        The ``start`` event, which carries the child's PID.
    """
    async with asyncio.timeout(5):
        while True:
            for event in events:
                if event.phase == "start" and _is_targeted(event, executable):
                    return event
            await asyncio.sleep(0.01)


async def _collector_with_stale_session(
    store: Store, executable: pathlib.Path
) -> tuple[observation.Collector, protocol.Catalogue]:
    """Seed old running evidence and configure an idle reconnect catalogue.

    Returns
    -------
    tuple[observation.Collector, protocol.Catalogue]
        Collector and initial idle catalogue for the next generation.
    """
    gen1 = await store.begin_generation()
    await reconnect_support._ingest_state(
        store,
        gen1,
        reconnect_support._ObservationSpec(
            stream_id="running-before-disconnect",
            state="running",
            source="persisted",
            turn_id=reconnect_support.TURN_ID,
        ),
    )
    collector = observation.Collector(
        store,
        "leynos",
        options=observation.CollectorOptions(
            executable=str(executable),
            github=False,
            sleep=mock.AsyncMock(),
        ),
    )
    initial = protocol.Catalogue(
        ok=True,
        workspace_id="w1",
        sessions=[
            protocol.RawSession(
                id=reconnect_support.SESSION_ID,
                status=protocol.RawSessionStatus(type="idle"),
            )
        ],
    )
    return collector, initial


@pytest.mark.asyncio
async def test_collector_reaps_inflight_targeted_child_before_new_generation(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An observer disconnect must finish targeted child cleanup before restart."""
    executable = _disconnecting_lody(tmp_path)
    async with opened_store(tmp_path) as store:
        collector, initial = await _collector_with_stale_session(store, executable)
        monkeypatch.setattr(
            "ishiban.collector.read_background_tasks",
            mock.AsyncMock(return_value=BackgroundTaskLookup()),
        )
        restart_seen, allow_restart = _probe_generation_restart(
            store, collector, monkeypatch
        )
        with tracked_fake_lody_children() as events:
            task = asyncio.create_task(collector.run(initial))
            try:
                started = await _wait_for_targeted_start(events, executable)
                (tmp_path / "disconnect").touch()
                await asyncio.wait_for(restart_seen.wait(), 5)
                targeted = [
                    event
                    for event in events
                    if event.phase == "exit" and _is_targeted(event, executable)
                ]
                assert len(targeted) == 1, (
                    "The stale-active sweep must own exactly one targeted child."
                )
                assert targeted[0].exit_code is not None, (
                    "The in-flight targeted child must exit before generation restart."
                )
                assert started.pid is not None, "Cuprum must report the child PID."
                assert pid_is_gone(started.pid), (
                    "The targeted process must be reaped before the next generation."
                )
            finally:
                allow_restart.set()
                await task_ownership.cancel_and_reap((task,))


def _probe_generation_restart(
    store: Store,
    collector: observation.Collector,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[asyncio.Event, asyncio.Event]:
    """Block the second generation write until the test checks child ownership.

    Returns
    -------
    tuple[asyncio.Event, asyncio.Event]
        Restart notification and release gate for the next generation.
    """
    restart_seen = asyncio.Event()
    allow_restart = asyncio.Event()
    original = store.begin_generation

    async def begin_generation() -> int:
        """Signal immediately before the collector begins its next generation.

        Returns
        -------
        int
            The acknowledged generation after the test releases the gate.
        """
        if collector.generation != 0:
            restart_seen.set()
            await allow_restart.wait()
        return await original()

    monkeypatch.setattr(store, "begin_generation", begin_generation)
    return restart_seen, allow_restart
