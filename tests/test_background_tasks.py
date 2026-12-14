"""Verify background-task probing, state derivation, and storage projections."""

import json
import sys
import typing as typ

import hypothesis as hyp
import msgspec
import pytest
from cmd_mox import Response
from hypothesis import strategies as st
from storage_support import as_snapshot, opened_store

from ishiban.background_tasks import (
    BackgroundTaskLookup,
    BackgroundTaskTracker,
    read_background_tasks,
)
from ishiban.domain import CatalogueEntry, Envelope, ObservedSession
from ishiban.public_projection import public_session
from ishiban.runtime_evidence import effective_activity_state

if typ.TYPE_CHECKING:
    import pathlib

    from cmd_mox import CmdMox, Invocation, SpyCommand

    from ishiban.storage import Store

_STOPPED_AUTOMATION_ARGS = ("automation", "list", "--workspace", "leynos", "--json")
_SCHEDULE_ARGS = (
    "schedule",
    "list",
    "--workspace",
    "leynos",
    "--json",
    "--offset",
    "0",
)


def _fake_lody_script(
    directory: pathlib.Path,
    *,
    automation: tuple[str, int],
    schedule: tuple[str, int],
) -> pathlib.Path:
    """Create a fake ``lody`` binary responding to automation and schedule list.

    Returns
    -------
    pathlib.Path
        Executable path for controlled subprocess tests.
    """
    automation_output, automation_exit = automation
    schedule_output, schedule_exit = schedule
    executable = directory / "lody"
    source = "\n".join([
        f"#!{sys.executable}",
        "import sys",
        "args = sys.argv[1:]",
        "if args[:2] == ['automation', 'list']:",
        f"    sys.stdout.write({automation_output!r})",
        f"    raise SystemExit({automation_exit})",
        "if args[:2] == ['schedule', 'list']:",
        f"    sys.stdout.write({schedule_output!r})",
        f"    raise SystemExit({schedule_exit})",
        "raise SystemExit(2)",
        "",
    ])
    executable.write_text(source, encoding="utf-8")
    executable.chmod(0o700)
    return executable


@pytest.mark.asyncio
async def test_read_background_tasks_combines_active_waits_and_enabled_schedules(
    tmp_path: pathlib.Path,
) -> None:
    """Active automation waits and enabled existing-session schedules merge."""
    automations = [
        {"id": "w1", "sessionId": "s-auto", "state": "waiting"},
        {"id": "w2", "sessionId": "s-checking", "state": "checking"},
        {"id": "w3", "sessionId": "s-done", "state": "matched"},
        {"id": "w4", "sessionId": "s-cancelled", "state": "cancelled"},
    ]
    schedules = {
        "schedules": [
            {
                "scheduleId": "sch-1",
                "enabled": True,
                "destination": {
                    "kind": "existing_session",
                    "sessionId": "s-sched",
                },
            },
            {
                "scheduleId": "sch-2",
                "enabled": False,
                "destination": {
                    "kind": "existing_session",
                    "sessionId": "s-disabled",
                },
            },
            {
                "scheduleId": "sch-3",
                "enabled": True,
                "destination": {"kind": "new_session"},
            },
        ],
        "matched": 3,
    }
    schedule_stdout = (
        "[w1] Remote Streams transport attached\n"
        "[w1] Remote Streams transport detached\n"
        f"{json.dumps(schedules)}\n"
    )
    executable = _fake_lody_script(
        tmp_path,
        automation=(f"{json.dumps(automations)}\n", 0),
        schedule=(schedule_stdout, 0),
    )

    lookup = await read_background_tasks("leynos", str(executable))

    assert lookup.automation_available is True, (
        "Valid automation array output must report automation availability."
    )
    assert lookup.schedule_available is True, (
        "Valid schedule output after transport logs must report schedule availability."
    )
    assert lookup.automation_sessions == frozenset({"s-auto", "s-checking"}), (
        "Only waiting and checking automation waits qualify as active background work."
    )
    assert lookup.schedule_sessions == frozenset({"s-sched"}), (
        "Only enabled existing_session schedules qualify as active background work."
    )


def _stopped_daemon_spy(cmd_mox: CmdMox) -> SpyCommand:
    """Register exact static responses independent of concurrent read order.

    Returns
    -------
    SpyCommand
        The command spy for exact invocation assertions.
    """
    daemon_stopped = json.dumps({
        "ok": False,
        "error": "Local CLI daemon is not running.",
    })
    schedules = json.dumps({
        "schedules": [
            {
                "scheduleId": "sch-1",
                "enabled": True,
                "destination": {"kind": "existing_session", "sessionId": "s-sched"},
            }
        ],
        "matched": 1,
    })

    def respond(invocation: Invocation) -> Response:
        """Match either exact command regardless of concurrent launch order.

        Returns
        -------
        Response
            The corresponding static CLI response.

        Raises
        ------
        AssertionError
            If a command falls outside the two exact fixtures.
        """
        args = tuple(invocation.args)
        if args == _STOPPED_AUTOMATION_ARGS:
            return Response(stdout=f"{daemon_stopped}\n", exit_code=1)
        if args == _SCHEDULE_ARGS:
            return Response(stdout=f"{schedules}\n")
        message = "Unexpected Lody command arguments in static fixture."
        raise AssertionError(message)

    return cmd_mox.spy("lody").runs(respond)


@pytest.mark.asyncio
async def test_read_background_tasks_degrades_gracefully_when_local_daemon_stopped(
    cmd_mox: CmdMox,
) -> None:
    """A stopped local daemon still preserves cloud schedule evidence."""
    spy = _stopped_daemon_spy(cmd_mox)

    lookup = await read_background_tasks("leynos")

    assert lookup.automation_available is False, (
        "Stopped local daemon must mark automation unavailable rather than raising."
    )
    assert lookup.schedule_available is True, (
        "Cloud schedules must still resolve when the local daemon is stopped."
    )
    assert lookup.schedule_sessions == frozenset({"s-sched"}), (
        "Schedule-backed sessions must survive local automation unavailability."
    )
    assert len(spy.invocations) == 2, "Each static command must run exactly once."
    assert {tuple(invocation.args) for invocation in spy.invocations} == {
        _STOPPED_AUTOMATION_ARGS,
        _SCHEDULE_ARGS,
    }, "Both read-only commands must use exact arguments regardless of order."


def test_background_task_tracker_preserves_and_clears_sources() -> None:
    """Tracker retains last-known source sets on failure and clears on empty success."""
    tracker = BackgroundTaskTracker()
    tracker.update(
        BackgroundTaskLookup(
            automation_sessions=frozenset({"s1"}),
            schedule_sessions=frozenset({"s1", "s2"}),
            automation_available=True,
            schedule_available=True,
        )
    )
    assert tracker.sources_for("s1") == ["automation", "schedule"], (
        "Sessions present in both sources must list both sorted source labels."
    )

    tracker.update(
        BackgroundTaskLookup(
            automation_sessions=frozenset(),
            schedule_sessions=frozenset(),
            automation_available=True,
            schedule_available=False,
        )
    )
    assert tracker.sources_for("s1") == ["schedule"], (
        "An empty available automation read clears automation while an unavailable "
        "schedule read retains earlier schedule evidence."
    )
    assert tracker.sources_for("s2") == ["schedule"], (
        "Unavailable schedule probe must not erase previously known schedules."
    )

    tracker.update(
        BackgroundTaskLookup(
            schedule_sessions=frozenset(),
            schedule_available=True,
        )
    )
    assert not tracker.sources_for("s1"), (
        "A subsequent empty schedule read must clear completed schedules."
    )

    assert tracker.update_native_background("s1", is_active=True) is True, (
        "Activating native background work for an idle session must report a change."
    )
    assert tracker.update_native_background("s1", is_active=True) is False, (
        "Re-confirming an active native background hold must be a no-op."
    )
    assert tracker.sources_for("s1") == ["native_background"], (
        "Tracker must expose native_background alongside automation and schedule."
    )
    assert tracker.update_native_background("s1", is_active=False) is True, (
        "Clearing an active native background hold must report a change."
    )
    assert not tracker.sources_for("s1"), (
        "Clearing native background work must remove its source label."
    )


@hyp.given(
    state=st.sampled_from([
        "idle",
        "pending",
        "running",
        "waiting",
        "awaiting_background",
        "unknown",
    ]),
    has_background_task=st.booleans(),
)
def test_effective_activity_state_elevates_only_idle_sessions(
    state: str, *, has_background_task: bool
) -> None:
    """Only idle sessions with an active background task become awaiting_background."""
    actual = effective_activity_state(state, has_background_task=has_background_task)
    expected = (
        "awaiting_background" if state == "idle" and has_background_task else state
    )
    assert actual == expected, (
        "Background tasks must elevate only idle sessions without masking running, "
        "waiting, pending, or unknown activity."
    )


async def _ingest_background_state(
    store: Store, generation: int, sequence: int, state: str
) -> dict[str, object]:
    """Commit one observed state and return the session's public projection.

    Returns
    -------
    dict[str, object]
        Public session after the persisted observation is ingested.
    """
    await store.ingest(
        Envelope(
            1,
            "stream-1",
            sequence,
            1_700_000_000_000 + sequence * 10,
            "w1",
            "session.changed",
            "s1",
            ObservedSession(
                session_id="s1",
                machine_id="m1",
                title="Long build",
                state=state,
                source="persisted",
                freshness="synced",
            ),
        ),
        generation,
    )
    return public_session(
        typ.cast(
            "dict[str, object]",
            as_snapshot(await store.snapshot())["sessions"][0],
        )
    )


@pytest.mark.asyncio
async def test_public_projection_tracks_idle_running_and_lazy_background_transitions(
    tmp_path: pathlib.Path,
) -> None:
    """Idle + background work projects awaiting_background across sources."""
    entry_with_bg = CatalogueEntry(
        session_id="s1",
        machine_id="m1",
        title="Long build",
        archived=False,
        repo_full_name="leynos/ishiban",
        branch_name="feat/bg",
        pull_requests=[],
        stage="planning",
        stage_reason="Catalogue confirms no associated PR.",
        has_background_task=True,
        background_task_sources=["automation"],
    )
    entry_without_bg = msgspec.structs.replace(
        entry_with_bg,
        has_background_task=False,
        background_task_sources=[],
    )

    async with opened_store(tmp_path) as store:
        gen = await store.begin_generation()
        await store.catalogue(entry_with_bg, gen)

        raw_unknown = typ.cast(
            "dict[str, object]", as_snapshot(await store.snapshot())["sessions"][0]
        )
        assert public_session(raw_unknown)["state"] == "unknown", (
            "Unknown activity must not be fabricated into awaiting_background."
        )

        lazy = await store.remember_activity({
            **raw_unknown,
            "state": "idle",
            "source": "persisted",
            "freshness": "synced",
            "lastObservedAt": 1_700_000_000_000,
        })
        assert lazy is not None, "Lazy idle read must overlay onto unknown projection."
        assert public_session(lazy)["state"] == "awaiting_background", (
            "Lazy idle activity with background work must project awaiting_background."
        )

        running_view = await _ingest_background_state(store, gen, 1, "running")
        assert running_view["state"] == "running", (
            "Running state must take precedence over an active background task."
        )

        awaiting_view = await _ingest_background_state(store, gen, 2, "idle")
        assert awaiting_view["state"] == "awaiting_background", (
            "Returning to idle with background work must project awaiting_background."
        )

        await store.catalogue(entry_without_bg, gen)
        idle_view = public_session(
            typ.cast(
                "dict[str, object]", as_snapshot(await store.snapshot())["sessions"][0]
            )
        )
        assert idle_view["state"] == "idle", (
            "Clearing the background task must return the session to plain idle."
        )
