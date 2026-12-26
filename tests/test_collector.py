"""A real fake-CLI boundary exercises catalogue and observer lifecycle together."""

import asyncio
import contextlib
import pathlib
import sys
import typing as typ

import msgspec
import pytest
from lody_process_support import (
    assert_observer_reaped,
    exit_events,
    pid_is_gone,
    tracked_fake_lody_children,
    wait_for_targeted_start,
)
from quiet_poll_support import VirtualTime
from storage_support import as_detail, as_events

from ishiban.collector import Collector, CollectorOptions
from ishiban.lody import read_catalogue
from ishiban.storage import Store
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    import cuprum

    from ishiban.read_pacer import ReadPacer


class CollectorStatus(msgspec.Struct):
    """Only source health is relevant to this boundary assertion."""

    state: str


class SessionStatus(msgspec.Struct, rename="camel"):
    """A narrow semantic projection asserted after catalogue reconciliation."""

    repo_full_name: str | None
    stage: str
    state: str
    title: str
    last_event_id: int


class SnapshotStatus(msgspec.Struct):
    """Typed public response without incidental timestamps or host identifiers."""

    collector: CollectorStatus
    sessions: list[SessionStatus]


def fake_lody(
    directory: pathlib.Path,
    observer_tail: str = "",
    *,
    block_targeted_observe: bool = False,
) -> pathlib.Path:
    """Write a hanging fake CLI from the non-secret fixture corpus.

    Parameters
    ----------
    directory : pathlib.Path
        Directory that owns the executable and launch log.
    observer_tail : str, default ""
        Extra observer records appended to the fixture stream.
    block_targeted_observe : bool, default False
        Keep a targeted ``session observe`` child running without output.

    Returns
    -------
    pathlib.Path
        Executable that emits one complete response before lingering.
    """
    fixtures = pathlib.Path(__file__).parent / "fixtures"
    catalogue = (fixtures / "lody-catalogue.json").read_text()
    events = (fixtures / "lody-observer.jsonl").read_text() + observer_tail
    executable = directory / "fake-lody"
    launch_log = directory / "fake-lody-pids.log"
    executable.write_text(
        f"#!{sys.executable}\nimport os, sys, time\n"
        f"catalogue = {catalogue!r}\nevents = {events!r}\n"
        f"with open({str(launch_log)!r}, 'a', encoding='utf-8') as log:\n"
        "    log.write(str(os.getpid()) + '\\n')\n"
        "targeted = 'observe' in sys.argv and '--all' not in sys.argv\n"
        f"if {block_targeted_observe!r} and targeted:\n"
        "    time.sleep(120)\n"
        "else:\n"
        "    print(catalogue if 'list' in sys.argv else events, end='', flush=True)\n"
        "    time.sleep(120)\n"
    )
    executable.chmod(0o700)
    return executable


async def assert_observer_transition(store: Store, session: SessionStatus) -> None:
    """Check this collector fixture's source event and corresponding projection."""
    history = as_events(await store.events(after=0))
    transitions = [
        event
        for event in history
        if event["source"] == "lody.observe"
        and event["projection"].get("state") == "running"
    ]
    assert len(transitions) == 1, (
        "The observer activity transition must have one durable journal row."
    )
    assert transitions[0]["cursor"] <= session.last_event_id, (
        "Later catalogue metadata may advance the session cursor after live evidence."
    )
    assert transitions[0]["projection"]["title"] == "Observer activity transition", (
        "The observer payload must remain in its committed source event."
    )
    detail = as_detail(await store.detail("session"))
    assert detail is not None, "The observed session must retain its journal detail."
    assert any(
        event["eventType"] == "session.changed" and event["observedAt"] == 2
        for event in detail["recentEvents"]
    ), "The source journal must retain the distinct observer event."


def _has_expected_following_session(
    snapshot: SnapshotStatus, expected_state: str
) -> bool:
    """Find the fixture session only after the collector reports following.

    Returns
    -------
    bool
        Whether the expected session state is visible in a following snapshot.
    """
    if snapshot.collector.state != "following":
        return False
    for session in snapshot.sessions:
        if session.repo_full_name != "leynos/fixture":
            continue
        if session.state == expected_state:
            return True
    return False


async def _wait_for_following_session(
    store: Store, expected_state: str
) -> SnapshotStatus:
    """Wait for catalogue and optional observer evidence to reach the projection.

    Returns
    -------
    SnapshotStatus
        First following snapshot containing the expected fixture session.
    """
    async with asyncio.timeout(10):
        while True:
            current = msgspec.convert(await store.snapshot(), type=SnapshotStatus)
            if _has_expected_following_session(current, expected_state):
                return current
            await asyncio.sleep(0.01)


def assert_launched_children_reaped(
    directory: pathlib.Path,
    events: list[cuprum.ExecEvent],
    executable: pathlib.Path,
) -> None:
    """Require every recorded child PID to have exited and disappeared.

    Parameters
    ----------
    directory : pathlib.Path
        Directory holding the fake executable's launched-PID log.
    events : list
        Cuprum execution events observed during the collector run.
    executable : pathlib.Path
        Fake executable whose exit events must account for each launch.
    """
    launched = {
        int(line)
        for line in (directory / "fake-lody-pids.log").read_text().splitlines()
        if line.strip()
    }
    exited = {
        event.pid: event
        for event in exit_events(events, executable)
        if event.pid is not None
    }
    assert launched, "The fake collector must record every launched child PID."
    assert launched <= set(exited), (
        "Every launched child must have a matching process exit event."
    )
    for event in exited.values():
        assert event.exit_code is not None, (
            "Collector cancellation must terminate every owned child process."
        )
        assert event.pid is not None, "Cuprum must report each child PID."
        assert pid_is_gone(event.pid), (
            "Collector cancellation must reap every child before stopping."
        )
    for pid in launched:
        assert pid_is_gone(pid), (
            "Every launched collector child must be gone after cancellation."
        )


@contextlib.asynccontextmanager
async def _running_collector(
    directory: pathlib.Path,
    executable: pathlib.Path,
    *,
    database_name: str,
    poll_pacer: ReadPacer | None = None,
) -> cabc.AsyncIterator[tuple[Store, asyncio.Task[None], list[cuprum.ExecEvent]]]:
    """Own an initialized store, collector task and fake-child events.

    Yields
    ------
    tuple
        Store, collector task and live Cuprum execution events.
    """
    store = Store(f"sqlite+aiosqlite:///{directory / database_name}", "workspace")
    await store.initialize()
    async with contextlib.AsyncExitStack() as cleanup:
        cleanup.push_async_callback(store.close)
        events = cleanup.enter_context(tracked_fake_lody_children())
        initial = await read_catalogue("leynos", str(executable))
        collector = Collector.primary(
            store,
            "leynos",
            options=CollectorOptions(
                executable=str(executable), github=False, poll_pacer=poll_pacer
            ),
        )
        task = asyncio.create_task(collector.run(initial))
        cleanup.push_async_callback(cancel_and_reap, (task,))
        yield store, task, events


async def _cancel_collector(task: asyncio.Task[None]) -> None:
    """Cancel a collector task and require cancellation to unwind."""
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=9)


def _exit_events_for_pid(
    events: list[cuprum.ExecEvent], executable: pathlib.Path, pid: int | None
) -> list[cuprum.ExecEvent]:
    """Return exit events for one fake-child PID.

    Returns
    -------
    list[cuprum.ExecEvent]
        Exit events recorded for the required process identity.
    """
    return [event for event in exit_events(events, executable) if event.pid == pid]


@pytest.mark.parametrize(
    ("observer_fixture", "expected_state"),
    [(None, "unknown"), ("lody-observer-activity.jsonl", "running")],
    ids=["metadata-baseline", "observer-activity-transition"],
)
@pytest.mark.asyncio
async def test_collector_ingests_observer_and_reaps_it_on_cancellation(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    observer_fixture: str | None,
    expected_state: str,
) -> None:
    """The observer path persists activity independently of catalogue metadata."""
    tail = (
        ""
        if observer_fixture is None
        else (pathlib.Path(__file__).parent / "fixtures" / observer_fixture).read_text()
    )
    executable = fake_lody(tmp_path, tail)
    async with _running_collector(
        tmp_path, executable, database_name="collector.sqlite3"
    ) as (store, task, events):
        current = await _wait_for_following_session(store, expected_state)
        assert current.sessions[0].repo_full_name == "leynos/fixture", (
            "Catalogue enrichment must retain the repository association."
        )
        assert current.sessions[0].stage == "planning", (
            "A successful empty PR association must classify as Planning."
        )
        assert current.sessions[0].state == expected_state, (
            "Only the distinct observer event may change catalogue-only activity."
        )
        if observer_fixture is not None:
            await assert_observer_transition(store, current.sessions[0])
        await _cancel_collector(task)
        final = msgspec.convert(await store.snapshot(), type=SnapshotStatus)
        assert final.collector.state == "stopped", (
            "Cancellation must persist stopped health after reaping the child."
        )
        assert_observer_reaped(events, executable)
        assert_launched_children_reaped(tmp_path, events, executable)


@pytest.mark.asyncio
async def test_collector_cancellation_reaps_active_enrichment_child(
    tmp_path: pathlib.Path,
) -> None:
    """Cancellation must reap a still-running targeted enrichment child."""
    executable = fake_lody(tmp_path, block_targeted_observe=True)
    async with _running_collector(
        tmp_path,
        executable,
        database_name="enrichment-cancellation.sqlite3",
        poll_pacer=VirtualTime().pacer(),
    ) as (_, task, events):
        started = await wait_for_targeted_start(events, executable)
        assert started.pid is not None, "Cuprum must report the targeted child PID."
        assert not pid_is_gone(started.pid), (
            "The targeted enrichment child must still be running before cancel."
        )
        assert not _exit_events_for_pid(events, executable, started.pid), (
            "The targeted enrichment child must not exit before cancellation."
        )
        await _cancel_collector(task)
        exits = _exit_events_for_pid(events, executable, started.pid)
        assert len(exits) == 1, (
            "Cancellation must produce one exit event for the targeted child."
        )
        assert exits[0].exit_code is not None, (
            "Cancellation must terminate the targeted enrichment child."
        )
        assert pid_is_gone(started.pid), (
            "Cancellation must reap the targeted child before returning."
        )
        assert_launched_children_reaped(tmp_path, events, executable)
