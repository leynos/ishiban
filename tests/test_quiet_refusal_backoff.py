"""Verify quiet refusal backoff against a fake Lody CLI and scripted sources."""

import asyncio
import json
import pathlib
import sys
import typing as typ
from unittest import mock

import pytest
import storage_support
from quiet_poll_support import VirtualTime
from storage_support import as_snapshot

from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_health import ReconciliationOutcome, SourceHealth
from ishiban.observation import (
    CataloguePage,
    DiscoveredSession,
    SourcePorts,
)
from ishiban.source_workers import refresh_catalogue
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import collections.abc as cabc

FIXTURES = pathlib.Path(__file__).parent / "fixtures"
_RATE_LIMIT_ERROR = json.dumps({
    "type": "error",
    "error": (
        "Streams sync failed: server_error "
        '({"requestId":"req-secret-9","roomId":"room-secret-4",'
        '"streamsContext":{"originalCode":"rate_limited","status":429,'
        '"message":"space egress rate limited"}})'
    ),
})


def _fixture_payloads() -> tuple[str, str, str]:
    """Omit ``session-2`` offline, to prove that known sessions are retained.

    Returns
    -------
    tuple[str, str, str]
        ``(online_catalogue, offline_catalogue, events)`` JSON strings.
    """
    catalogue_data = json.loads(
        (FIXTURES / "lody-catalogue.json").read_text().replace('"workspace"', '"w1"')
    )
    extra_session = {
        "id": "session-2",
        "machineId": "machine",
        "title": "Fixture 2",
        "repoFullName": "leynos/fixture",
    }
    online_catalogue = json.dumps({
        **catalogue_data,
        "sessions": [*catalogue_data["sessions"], extra_session],
    })
    offline_catalogue = json.dumps(catalogue_data)
    event_lines = (
        (FIXTURES / "lody-observer.jsonl")
        .read_text()
        .replace('"workspace"', '"w1"')
        .splitlines()
    )
    extra_event = json.dumps({
        "version": 1,
        "streamId": "fake",
        "observedAt": 1,
        "workspaceId": "w1",
        "sequence": 2,
        "type": "snapshot",
        "sessionId": "session-2",
        "session": {
            "sessionId": "session-2",
            "machineId": "machine",
            "title": "Fixture 2",
            "source": "metadata",
            "state": "unknown",
            "freshness": "synced",
            "archived": False,
            "activeTurns": [],
        },
    })
    ready = json.loads(event_lines[-1])
    ready["sequence"] = 3
    events = "\n".join([event_lines[0], extra_event, json.dumps(ready)]) + "\n"
    return online_catalogue, offline_catalogue, events


# The commands the collector may run. The first observer ends with a refusal.
_FAKE_LODY = r"""args = sys.argv[1:]
with log.open('a', encoding='utf-8') as f:
    f.write(json.dumps(args) + '\n')
if args[:2] == ['session', 'list']:
    payload = offline_catalogue if '--offline' in args else online_catalogue
    print(payload, end='', flush=True)
    raise SystemExit(0)
if args[:2] == ['session', 'show']:
    body = {
        'ok': True,
        'workspace': {'id': 'w1'},
        'session': {'id': args[-1]},
        'latestHistoryAt': None,
    }
    print(json.dumps(body), end='', flush=True)
    raise SystemExit(0)
if args[:2] == ['session', 'status']:
    body = {
        'ok': True,
        'sessionId': args[-1],
        'status': {'type': 'idle'},
        'activeTurn': None,
    }
    print(json.dumps(body), end='', flush=True)
    raise SystemExit(0)
if args[:2] == ['session', 'observe'] and '--json' in args:
    sid = args[-1]
    body = {
        'ok': True,
        'version': 1,
        'workspaceId': 'w1',
        'session': {
            'sessionId': sid,
            'machineId': 'machine',
            'title': 'Fixture',
            'source': 'metadata',
            'state': 'idle',
            'freshness': 'synced',
            'archived': False,
            'activeTurns': [],
        },
    }
    print(json.dumps(body), end='', flush=True)
    raise SystemExit(0)
if args[:2] == ['session', 'observe']:
    count = int(state.read_text()) if state.exists() else 0
    state.write_text(str(count + 1))
    if count == 0:
        payload = events.rstrip('\n') + '\n' + err + '\n'
        print(payload, end='', flush=True)
        raise SystemExit(0)
    print(events, end='', flush=True)
    import time
    time.sleep(5)
    raise SystemExit(0)
raise SystemExit(2)
"""


def _recording_lody(
    directory: pathlib.Path,
) -> tuple[pathlib.Path, pathlib.Path]:
    """Create a fake Lody CLI that logs every argv and refuses gen 1 with 429.

    Returns
    -------
    tuple[pathlib.Path, pathlib.Path]
        ``(executable, argv_log)`` paths in ``directory``.
    """
    online_catalogue, offline_catalogue, events = _fixture_payloads()
    argv_log = directory / "lody-calls.jsonl"
    state_file = directory / "observe-count.txt"
    executable = directory / "fake-lody"
    executable.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, sys\n"
        f"log = pathlib.Path({str(argv_log)!r})\n"
        f"state = pathlib.Path({str(state_file)!r})\n"
        f"online_catalogue = {online_catalogue!r}\n"
        f"offline_catalogue = {offline_catalogue!r}\n"
        f"events = {events!r}\n"
        f"err = {_RATE_LIMIT_ERROR!r}\n" + _FAKE_LODY
    )
    executable.chmod(0o700)
    return executable, argv_log


def _read_calls(log: pathlib.Path) -> list[list[str]]:
    """Return every recorded argv list from the fake CLI log.

    Returns
    -------
    list[list[str]]
        Ordered argv lists excluding the executable path.
    """
    raw = log.read_text(encoding="utf-8") if log.exists() else ""
    return [json.loads(line) for line in raw.splitlines() if line]


class _RefusalClock:
    """Hold the refusal backoff and separate its calls from earlier reads."""

    def __init__(self, argv_log: pathlib.Path) -> None:
        """Start before any backoff wait or offline poll."""
        self._argv_log = argv_log
        self._calls_before_backoff = 0
        self.delays: list[float] = []
        self.release_backoff = asyncio.Event()
        self.offline_polled = asyncio.Event()

    async def sleep(self, delay: float) -> None:
        """Hold the backoff wait until ``release_backoff`` is set."""
        if delay != 300 and not self.delays:
            self._calls_before_backoff = len(_read_calls(self._argv_log))
            self.delays.append(delay)
            await self.release_backoff.wait()
            return
        if self.delays and delay != 300:
            return
        if self.delays and delay == 300:
            self.offline_polled.set()
        await asyncio.Event().wait()

    def calls_since_backoff(self) -> list[list[str]]:
        """Skip the refused generation's own reads, which may run online.

        Returns
        -------
        list[list[str]]
            Argument lists logged after the backoff wait began.
        """
        return _read_calls(self._argv_log)[self._calls_before_backoff :]


def _calls_to(calls: list[list[str]], *commands: str) -> list[list[str]]:
    """Select ``lody session`` calls, for example every ``list`` call.

    Returns
    -------
    list[list[str]]
        The matching argument lists, in call order.
    """
    return [c for c in calls if c[1] in commands]


def _per_session_reads(calls: list[list[str]]) -> list[list[str]]:
    """Select the online reads that target one session.

    Returns
    -------
    list[list[str]]
        One-shot reads, without the attached observer.
    """
    probes = [c for c in _calls_to(calls, "observe") if "--json" in c]
    return probes + _calls_to(calls, "show", "status")


def _has_recovered(calls: list[list[str]], health: cabc.Mapping[str, object]) -> bool:
    """Require a following observer, an online catalogue and per-session reads.

    Returns
    -------
    bool
        Whether the generation after the refusal reads online again.
    """
    has_online_list = any("--offline" not in c for c in _calls_to(calls, "list"))
    is_following = health["state"] == "following"
    return has_online_list and is_following and bool(_per_session_reads(calls))


def _assert_backoff_state(
    calls_during_backoff: list[list[str]], snap: cabc.Mapping[str, typ.Any]
) -> int:
    """Assert offline-only reads and disconnected health during refusal.

    Returns
    -------
    int
        Observer generation recorded during the refusal backoff window.
    """
    list_calls = _calls_to(calls_during_backoff, "list")
    assert list_calls == [
        ["session", "list", "--workspace", "leynos", "--all", "--offline", "--json"],
    ], f"Expected offline-only poll during refusal, got {list_calls!r}."
    per_session = _per_session_reads(calls_during_backoff)
    assert per_session == [], (
        f"No online per-session reads may run during refusal: {per_session!r}."
    )
    health = snap["collector"]
    assert health["state"] == "disconnected", (
        "Offline cache read must never count as recovery."
    )
    assert "(HTTP 429, rate_limited)" in str(health["lastError"]), (
        "Safe 429 rate_limited classification must reach collector health."
    )
    assert "-secret-" not in str(health["lastError"]), (
        "Request and room IDs must stay redacted."
    )
    session_ids = {session["sessionId"] for session in snap["sessions"]}
    assert session_ids == {"session", "session-2"}, (
        f"Previously known sessions must be preserved; got {session_ids!r}."
    )
    return int(health["generation"])


@pytest.mark.asyncio
async def test_refusal_uses_offline_catalogue_and_keeps_disconnected_health(
    tmp_path: pathlib.Path,
) -> None:
    """During 429 refusal backoff only ``--offline`` list runs; gen 2 resumes."""
    executable, argv_log = _recording_lody(tmp_path)
    clock = _RefusalClock(argv_log)
    async with storage_support.opened_store(tmp_path) as store:
        task = asyncio.create_task(
            Collector.primary(
                store,
                "leynos",
                options=CollectorOptions(
                    executable=str(executable),
                    github=False,
                    sleep=clock.sleep,
                    # The refusal also pauses the queue for five minutes.
                    poll_pacer=VirtualTime().pacer(),
                ),
            ).run()
        )
        try:
            async with asyncio.timeout(10):
                await clock.offline_polled.wait()
                gen_before = _assert_backoff_state(
                    clock.calls_since_backoff(), as_snapshot(await store.snapshot())
                )

                # Release the backoff wait so generation 2 resumes online reads.
                clock.release_backoff.set()
                snap_after = as_snapshot(await store.snapshot())
                while not _has_recovered(
                    clock.calls_since_backoff(), snap_after["collector"]
                ):
                    await asyncio.sleep(0.05)
                    snap_after = as_snapshot(await store.snapshot())
                assert snap_after["collector"]["lastError"] is None, (
                    "Recovery must clear the refusal from collector health."
                )
                assert snap_after["collector"]["generation"] > gen_before, (
                    "Recovery must advance to a fresh observer generation."
                )
        finally:
            await cancel_and_reap((task,))


class _OnlineOnlyCatalogue:
    """Count online reads, which a refused source must never receive."""

    def __init__(self, workspace_id: str) -> None:
        """Record online discovery calls."""
        self.workspace_id = workspace_id
        self.calls = 0

    async def discover(self) -> CataloguePage:
        """Return an empty page while counting online calls.

        Returns
        -------
        CataloguePage
            One-session catalogue page for the configured workspace.
        """
        self.calls += 1
        return CataloguePage(
            workspace_id=self.workspace_id,
            sessions=[DiscoveredSession(id="s-1")],
        )


@pytest.mark.asyncio
async def test_refusal_skips_catalogue_when_source_lacks_offline_port(
    tmp_path: pathlib.Path,
) -> None:
    """A source without an offline port skips polling instead of going online."""
    online_only = _OnlineOnlyCatalogue("w1")
    async with storage_support.opened_store(tmp_path) as store:
        primary = Collector.primary(
            store,
            "selector",
            options=CollectorOptions(
                source_ports=SourcePorts(online_only, mock.Mock()),
                github=False,
            ),
        )
        primary.generation = await store.begin_generation()
        outcome = await refresh_catalogue(
            primary, None, SourceHealth.blocked_by("Lody observer error: 429")
        )
        assert outcome is ReconciliationOutcome.INCOMPLETE, (
            "Skipped refused poll must report incomplete without recovery."
        )
        assert online_only.calls == 0, (
            "Refusal backoff must never fall back to online discover()."
        )
