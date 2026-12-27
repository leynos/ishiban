"""Run quiet polls from stored sessions to real ``lody`` processes."""

import asyncio
import dataclasses as dc
import typing as typ

import msgspec
import pytest
import storage_support
from lody_process_support import create_fake_lody
from quiet_collector_support import scan_and_poll
from quiet_poll_support import VirtualTime
from sqlalchemy import event as sql_event
from test_collector_upstream_backoff import _exiting_lody

from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_polls import PollGeneration
from ishiban.domain import CatalogueEntry
from ishiban.live_background_probe import epoch_ms
from ishiban.quiet_polls import RATE_LIMIT_PAUSE_SECONDS
from ishiban.quiet_queue import BASE_WAIT_SECONDS, PollKind
from ishiban.quiet_selection import quiet_seconds
from ishiban.read_pacer import READ_INTERVAL_SECONDS
from ishiban.storage import Store
from ishiban.storage.poll_facts import PollFacts
from ishiban.storage.quiet_rows import load_live_activity, load_quiet_rows
from ishiban.task_ownership import cancel_and_reap

if typ.TYPE_CHECKING:
    import pathlib

    from ishiban.domain import NativeUpdate

HOUR_MS = 3_600_000
HOUR_SECONDS = 3600
REFRESH_INTERVAL_SECONDS = 300
# One status answer that shows background work for whichever session is asked.
STATUS_RESPONSE = """
import json
payload = json.dumps({
    "ok": True,
    "sessionId": args[-1],
    "status": {"type": "idle"},
    "liveStatus": {"state": "running", "source": "machine"},
    "activeTurn": None,
})
"""

# One synced, persisted observation in which Lody itself does not know the state.
UNKNOWN_RESPONSE = """
import json
payload = json.dumps({
    "ok": True,
    "version": 1,
    "workspaceId": "w1",
    "session": {
        "sessionId": args[-1],
        "machineId": "m1",
        "title": "s1",
        "source": "persisted",
        "state": "unknown",
        "freshness": "synced",
        "archived": False,
        "activeTurns": [],
    },
})
"""


def _entry(session_id: str, *, archived: bool = False) -> CatalogueEntry:
    """Build an unmerged session whose last message is an hour old.

    Returns
    -------
    CatalogueEntry
        A complete catalogue row.
    """
    return CatalogueEntry(
        session_id=session_id,
        machine_id="m1",
        title=session_id,
        archived=archived,
        repo_full_name=None,
        branch_name=None,
        pull_requests=[],
        stage="building",
        stage_reason="No pull request",
        last_message_at=epoch_ms() - HOUR_MS,
    )


async def _seed(
    store: Store, entries: dict[str, CatalogueEntry], *, first_sequence: int = 1
) -> None:
    """Store sessions that were last observed idle."""
    for sequence, (session_id, entry) in enumerate(
        entries.items(), start=first_sequence
    ):
        session = msgspec.structs.replace(
            storage_support.observed_session(state="idle"), session_id=session_id
        )
        event = msgspec.structs.replace(
            storage_support.envelope(
                sequence, options=storage_support.EventOptions(session=session)
            ),
            session_id=session_id,
        )
        await store.ingest(event, 1)
        await store.catalogue(entry, 1)


@pytest.mark.asyncio
async def test_archived_and_removed_sessions_never_leave_storage(
    tmp_path: pathlib.Path,
) -> None:
    """The scan drops these rows before any rule or reader sees them."""
    entries = {
        key: _entry(key, archived=key == "old") for key in ("gone", "live", "old")
    }
    async with storage_support.opened_store(tmp_path) as store:
        await store.begin_generation()
        await _seed(store, entries)
        removal = msgspec.structs.replace(
            storage_support.envelope(
                4,
                options=storage_support.EventOptions(event_type="session.removed"),
            ),
            session_id="gone",
        )
        await store.ingest(removal, 1)
        engine = store.registry.engine
        rows = await load_quiet_rows(engine, "w1")
        live = [key for key in entries if await load_live_activity(engine, "w1", key)]
    assert [row.session_id for row in rows] == ["live"], "Scan live sessions only."
    assert live == ["live"], "The check before a process must agree with the scan."


async def _poll_until_saved(
    collector: Collector, expected: frozenset[str]
) -> list[tuple[str, bool]]:
    """Run the collector's queue until every expected session is committed.

    Returns
    -------
    list of tuple
        Each session offered to storage, and whether storage accepted it.
    """
    offered: list[tuple[str, bool]] = []
    is_done = asyncio.Event()

    async def persist(update: NativeUpdate) -> bool:
        """Commit through the collector's own fence and record the order.

        Returns
        -------
        bool
            Whether the collector accepted the update.
        """
        has_saved = await collector._persist_catalogue_entry(update)
        offered.append((update.entry.session_id, has_saved))
        if expected <= {session_id for session_id, _ in offered}:
            is_done.set()
        return has_saved

    generation = PollGeneration(
        number=collector.generation,
        persist_native=persist,
        readers=collector._observer.readers,
    )
    polls = asyncio.create_task(collector.polls.run(generation))
    try:
        async with asyncio.timeout(20):
            await is_done.wait()
    finally:
        await cancel_and_reap((polls,))
    return offered


@pytest.mark.asyncio
async def test_a_collector_polls_live_sessions_one_at_a_time(
    tmp_path: pathlib.Path,
) -> None:
    """Quiet sessions reach the CLI in order and their answers reach storage."""
    time = VirtualTime()
    origin = epoch_ms()
    executable, calls = create_fake_lody(tmp_path / "bin", STATUS_RESPONSE)
    entries = {
        "a": _entry("a"),
        "b": _entry("b"),
        "old": _entry("old", archived=True),
    }
    async with storage_support.opened_store(tmp_path) as store:
        collector = Collector.primary(
            store,
            "w1",
            options=CollectorOptions(
                github=False,
                executable=str(executable),
                poll_pacer=time.pacer(),
                poll_clock_ms=lambda: origin + int(time.now * 1000),
            ),
        )
        collector.generation = await store.begin_generation()
        await _seed(store, entries)
        collector.live_background.note_catalogue(entries)
        collector.polls.stale_active.note_catalogue(frozenset({"sentinel"}))
        offered = await _poll_until_saved(collector, frozenset({"a", "b"}))
        assert not collector.polls.stale_active.idle_ids, "Fence the old generation."
        scan = await collector.polls.scan(collector.generation)
        assert time.now > 0, "Polling must advance the virtual pacer."
        assert scan.now_ms == origin + int(time.now * 1000), "Use the supplied clock."
        rows = await load_quiet_rows(store.registry.engine, "w1")
    assert offered == [("a", True), ("b", True)], "Commit each answer once, in order."
    assert all(row.has_background_work for row in rows), "The board shows the work."
    assert "old" not in calls.read_text("utf-8"), "Never ask about archived work."


@pytest.mark.asyncio
async def test_a_refused_observer_pauses_the_collectors_queue(
    tmp_path: pathlib.Path,
) -> None:
    """Lody's HTTP 429 record stops optional reads across the reconnect."""
    time = VirtualTime()
    is_waiting = asyncio.Event()

    async def hold(delay: float) -> None:
        """Hold the collector at its reconnect wait, and at every refresh."""
        if delay != REFRESH_INTERVAL_SECONDS:
            is_waiting.set()
        await asyncio.Event().wait()

    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'refused.sqlite3'}", "workspace")
    await store.initialize()
    try:
        collector = Collector.primary(
            store,
            "workspace",
            options=CollectorOptions(
                github=False,
                executable=str(_exiting_lody(tmp_path, has_error=True)),
                sleep=hold,
                poll_pacer=time.pacer(),
            ),
        )
        running = asyncio.create_task(collector.run())
        try:
            async with asyncio.timeout(20):
                await is_waiting.wait()
        finally:
            await cancel_and_reap((running,))
    finally:
        await store.close()
    pacer = collector.polls.poller.pacer
    time.now += READ_INTERVAL_SECONDS
    assert not pacer.try_start(), "The pause outlasts the normal interval."
    time.now += RATE_LIMIT_PAUSE_SECONDS
    assert pacer.try_start(), "The queue resumes after the pause."


@pytest.mark.asyncio
async def test_a_settled_unknown_is_not_read_after_a_restart(
    tmp_path: pathlib.Path,
) -> None:
    """One real answer lasts for a second collector on the same journal."""
    executable, calls = create_fake_lody(tmp_path / "bin", UNKNOWN_RESPONSE)
    entry = _entry("s1")
    async with storage_support.opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await store.catalogue(entry, generation)
        scans = [
            await scan_and_poll(store, executable, entry, horizon=HOUR_SECONDS)
            for _ in range(2)
        ]
        polls = Collector.primary(
            store, "w1", options=CollectorOptions(github=False)
        ).polls
        moved = msgspec.structs.replace(entry, last_message_at=epoch_ms())
        await store.catalogue(moved, generation)
        scans.append(await polls.scan(generation))
    assert scans[0].sessions[0].kind is PollKind.ACTIVITY, "Start from unknown."
    assert [scan.sessions[0].is_settled for scan in scans] == [False, True, False], (
        "Remember the answer until a newer message opens the question again."
    )
    assert len(calls.read_text("utf-8").splitlines()) == 1, "Ask Lody only once."


@pytest.mark.asyncio
@pytest.mark.parametrize("is_read_overtaken", [False, True])
async def test_a_settled_answer_ends_when_a_session_is_found_again(
    tmp_path: pathlib.Path, *, is_read_overtaken: bool
) -> None:
    """Removal and rediscovery restore the same facts but not the old answer."""
    async with storage_support.opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        entries = {"s1": _entry("s1")}
        await _seed(store, entries)
        polls = Collector.primary(
            store, "w1", options=CollectorOptions(github=False)
        ).polls
        (session,) = (await polls.scan(generation)).sessions
        if not is_read_overtaken:
            assert await polls.facts.settle(session), "Store a valid answer."
            (kept,) = (await polls.scan(generation)).sessions
            assert kept.is_settled, "The answer holds until something changes."
        removal = storage_support.envelope(
            2, options=storage_support.EventOptions(event_type="session.removed")
        )
        await store.ingest(
            msgspec.structs.replace(removal, session_id="s1"), generation
        )
        await _seed(store, entries, first_sequence=3)
        if is_read_overtaken:
            assert not await polls.facts.settle(session), "Drop an overtaken answer."
        (found,) = (await polls.scan(generation)).sessions
    visible = dc.replace(found.activity, fence=session.activity.fence)
    assert visible == session.activity, "The visible facts are the same."
    assert not found.is_settled, "Ask again about a rediscovered session."


@pytest.mark.asyncio
@pytest.mark.parametrize("is_read_overtaken", [False, True])
async def test_a_settled_answer_ends_when_a_message_time_moves_and_returns(
    tmp_path: pathlib.Path, *, is_read_overtaken: bool
) -> None:
    """Two catalogue updates between scans still count as an update."""
    first = _entry("s1")
    later = msgspec.structs.replace(first, last_message_at=epoch_ms())
    async with storage_support.opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await _seed(store, {"s1": first})
        facts = PollFacts(store)
        polls = Collector.primary(
            store, "w1", options=CollectorOptions(github=False)
        ).polls
        (asked,) = (await polls.scan(generation)).sessions
        is_kept = is_read_overtaken or await facts.settle(asked)
        for entry in (later, first):
            await store.catalogue(entry, generation)
        is_late_answer_kept = is_read_overtaken and await facts.settle(asked)
        (found,) = (await polls.scan(generation)).sessions
        observed = await facts.observe("s1")
    assert is_kept, "Store the answer when nothing has changed."
    assert not is_late_answer_kept, "Drop an answer that an update overtook."
    assert found.activity.last_message_at == asked.activity.last_message_at, (
        "The visible message time is the same."
    )
    assert not found.is_settled, "Ask again after the message time moved."
    assert observed != asked.activity, "Decline a poll chosen before the change."


@pytest.mark.asyncio
async def test_a_recent_change_is_found_behind_an_old_message(
    tmp_path: pathlib.Path,
) -> None:
    """The scan reads when the last execution event arrived."""
    async with storage_support.opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await _seed(store, {"s1": _entry("s1")})
        polls = Collector.primary(
            store, "w1", options=CollectorOptions(github=False)
        ).polls
        scan = await polls.scan(generation)
    (session,) = scan.sessions
    assert quiet_seconds(session, scan.now_ms) < BASE_WAIT_SECONDS, (
        "An hour-old message must not make a new state look quiet."
    )


@pytest.mark.asyncio
async def test_the_poll_queries_only_read(tmp_path: pathlib.Path) -> None:
    """A scan and a last check must never change the journal."""
    statements: list[str] = []

    def record(*call: object) -> None:
        """Keep the SQL text, which is the third event argument."""
        statements.append(str(call[2]))

    async with storage_support.opened_store(tmp_path) as store:
        await store.begin_generation()
        await _seed(store, {"s1": _entry("s1")})
        facts = PollFacts(store)
        engine = store.registry.engine.sync_engine
        sql_event.listen(engine, "before_cursor_execute", record)
        rows = await facts.load()
        activity = await facts.observe("s1")
        sql_event.remove(engine, "before_cursor_execute", record)
    assert [row.activity for row in rows] == [activity], "Both queries find it."
    verbs = [text.split()[0] for text in statements]
    assert verbs == ["BEGIN", "SELECT"] * 2, "Each query is one read."
