"""Verify quiet refusal backoff against a fake Lody CLI and scripted sources."""

import asyncio
import contextlib
import json
import pathlib
import sys
import typing as typ

import pytest
import storage_support
from storage_support import as_snapshot

from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_health import ReconciliationOutcome, SourceHealth
from ishiban.observation import (
    CataloguePage,
    DiscoveredSession,
    SourceDiagnostic,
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
    """Build online/offline catalogues and two-session observer events.

    The offline catalogue omits ``session-2`` so the test proves previously
    known sessions are retained across offline refusal polls.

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
        f"err = {_RATE_LIMIT_ERROR!r}\n"
        "args = sys.argv[1:]\n"
        "with log.open('a', encoding='utf-8') as f:\n"
        "    f.write(json.dumps(args) + '\\n')\n"
        "if args[:2] == ['session', 'list']:\n"
        "    payload = offline_catalogue if '--offline' in args else online_catalogue\n"
        "    print(payload, end='', flush=True)\n"
        "    raise SystemExit(0)\n"
        "if args[:2] == ['session', 'show']:\n"
        "    body = {\n"
        "        'ok': True,\n"
        "        'workspace': {'id': 'w1'},\n"
        "        'session': {'id': args[-1]},\n"
        "        'latestHistoryAt': None,\n"
        "    }\n"
        "    print(json.dumps(body), end='', flush=True)\n"
        "    raise SystemExit(0)\n"
        "if args[:2] == ['session', 'status']:\n"
        "    body = {\n"
        "        'ok': True,\n"
        "        'sessionId': args[-1],\n"
        "        'status': {'type': 'idle'},\n"
        "        'activeTurn': None,\n"
        "    }\n"
        "    print(json.dumps(body), end='', flush=True)\n"
        "    raise SystemExit(0)\n"
        "if args[:2] == ['session', 'observe'] and '--json' in args:\n"
        "    sid = args[-1]\n"
        "    body = {\n"
        "        'ok': True,\n"
        "        'version': 1,\n"
        "        'workspaceId': 'w1',\n"
        "        'session': {\n"
        "            'sessionId': sid,\n"
        "            'machineId': 'machine',\n"
        "            'title': 'Fixture',\n"
        "            'source': 'metadata',\n"
        "            'state': 'idle',\n"
        "            'freshness': 'synced',\n"
        "            'archived': False,\n"
        "            'activeTurns': [],\n"
        "        },\n"
        "    }\n"
        "    print(json.dumps(body), end='', flush=True)\n"
        "    raise SystemExit(0)\n"
        "if args[:2] == ['session', 'observe']:\n"
        "    count = int(state.read_text()) if state.exists() else 0\n"
        "    state.write_text(str(count + 1))\n"
        "    if count == 0:\n"
        "        payload = events.rstrip('\\n') + '\\n' + err + '\\n'\n"
        "        print(payload, end='', flush=True)\n"
        "        raise SystemExit(0)\n"
        "    print(events, end='', flush=True)\n"
        "    import time\n"
        "    time.sleep(5)\n"
        "    raise SystemExit(0)\n"
        "raise SystemExit(2)\n"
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
    """Release the refusal backoff once the offline catalogue poll finishes."""

    def __init__(self) -> None:
        """Start before any backoff wait or offline poll."""
        self.delays: list[float] = []
        self.release_backoff = asyncio.Event()
        self.offline_polled = asyncio.Event()

    async def sleep(self, delay: float) -> None:
        """Hold the backoff wait until ``release_backoff`` is set."""
        if delay != 300 and not self.delays:
            self.delays.append(delay)
            await self.release_backoff.wait()
            return
        if self.delays and delay != 300:
            return
        if self.delays and delay == 300:
            self.offline_polled.set()
        await asyncio.Event().wait()


def _assert_backoff_state(
    calls_during_backoff: list[list[str]], snap: cabc.Mapping[str, typ.Any]
) -> int:
    """Assert offline-only reads and disconnected health during refusal.

    Returns
    -------
    int
        Observer generation recorded during the refusal backoff window.
    """
    list_calls = [c for c in calls_during_backoff if c[:2] == ["session", "list"]]
    assert list_calls == [
        ["session", "list", "--workspace", "leynos", "--all", "--offline", "--json"],
    ], f"Expected offline-only poll during refusal, got {list_calls!r}."
    per_session = [
        c
        for c in calls_during_backoff
        if (c[:2] == ["session", "observe"] and "--json" in c)
        or c[:2] in (["session", "show"], ["session", "status"])
    ]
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
    assert "req-secret-9" not in str(health["lastError"]), (
        "Request IDs must stay redacted."
    )
    assert "room-secret-4" not in str(health["lastError"]), (
        "Room IDs must stay redacted."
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
    clock = _RefusalClock()
    async with storage_support.opened_store(tmp_path) as store:
        task = asyncio.create_task(
            Collector.primary(
                store,
                "leynos",
                options=CollectorOptions(
                    executable=str(executable),
                    github=False,
                    sleep=clock.sleep,
                ),
            ).run()
        )
        try:
            async with asyncio.timeout(10):
                await clock.offline_polled.wait()
                gen_before = _assert_backoff_state(
                    _read_calls(argv_log), as_snapshot(await store.snapshot())
                )

                # Release the backoff wait so generation 2 resumes online reads.
                clock.release_backoff.set()
                while True:
                    await asyncio.sleep(0.05)
                    calls_after = _read_calls(argv_log)
                    online_lists = [
                        c
                        for c in calls_after
                        if c
                        == [
                            "session",
                            "list",
                            "--workspace",
                            "leynos",
                            "--all",
                            "--json",
                        ]
                    ]
                    per_session_reads = [
                        c
                        for c in calls_after
                        if (
                            (c[:2] == ["session", "observe"] and "--json" in c)
                            or c[:2] in (["session", "show"], ["session", "status"])
                        )
                        and c[-1] in {"session", "session-2"}
                    ]
                    if online_lists and per_session_reads:
                        break
                snap_after = as_snapshot(await store.snapshot())
                assert snap_after["collector"]["generation"] > gen_before, (
                    "Recovery must advance to a fresh observer generation."
                )
        finally:
            await cancel_and_reap((task,))


class _OnlineOnlyCatalogue:
    """Catalogue double without ``discover_offline`` to verify skip policy."""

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
    """A source without ``discover_offline`` skips polling instead of going online."""
    online_only = _OnlineOnlyCatalogue("w1")

    @contextlib.asynccontextmanager
    async def _idle_observe(
        workspace_id: str,
    ) -> cabc.AsyncIterator[cabc.AsyncIterator[SourceDiagnostic]]:
        """Yield an idle observer stream.

        Yields
        ------
        AsyncIterator[SourceDiagnostic]
            Stream that emits one diagnostic and waits indefinitely.
        """

        async def _empty() -> cabc.AsyncIterator[SourceDiagnostic]:
            """Wait forever after one harmless diagnostic.

            Yields
            ------
            SourceDiagnostic
                Harmless diagnostic bound to ``workspace_id``.
            """
            yield SourceDiagnostic(f"idle {workspace_id}")
            await asyncio.Event().wait()

        yield _empty()

    async with storage_support.opened_store(tmp_path) as store:
        primary = Collector.primary(
            store,
            "selector",
            options=CollectorOptions(
                source_ports=SourcePorts(online_only, _idle_observe),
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
