"""Check each finished turn once, from its stored evidence to its one poll."""

import typing as typ

import hypothesis
import msgspec
import pytest
import storage_support
from hypothesis import strategies as st
from lody_process_support import create_fake_lody
from quiet_collector_support import scan_and_poll
from test_quiet_poll_end_to_end import HOUR_MS, STATUS_RESPONSE, _entry, _seed

from ishiban.collector import Collector, CollectorOptions
from ishiban.domain import Turn
from ishiban.live_background_probe import epoch_ms
from ishiban.public_projection import public_session
from ishiban.quiet_queue import PROMPT_WAIT_SECONDS, PollKind, QuietQueue
from ishiban.storage.poll_facts import PollFacts
from ishiban.storage.quiet_rows import quiet_row
from ishiban.storage.session_activity import activity_key, session_activity

if typ.TYPE_CHECKING:
    import pathlib

    from ishiban.domain import CatalogueEntry
    from ishiban.quiet_polls import QuietScan
    from ishiban.storage import Store

DAY_MS = 24 * HOUR_MS
CHECK_HORIZON_SECONDS = 300


def _old_entry() -> CatalogueEntry:
    """Build an entry whose message time is outside the activity window.

    Returns
    -------
    CatalogueEntry
        A session that nobody seems to have used for two days.
    """
    return msgspec.structs.replace(
        _entry("s1"), last_message_at=epoch_ms() - 2 * DAY_MS
    )


async def _observe_turn(
    store: Store, sequence: int, generation: int, *, state: str
) -> None:
    """Store one observation of the turn, either in progress or finished."""
    is_active = state == "running"
    turn = Turn(user_turn_id="t2", state="running" if is_active else "completed")
    session = storage_support.observed_session(state=state, latest_turn=turn)
    event = storage_support.envelope(
        sequence, options=storage_support.EventOptions(session=session)
    )
    await store.ingest(event, generation)


def _is_checked_early(scan: QuietScan) -> bool:
    """Give the scan to a new queue and ask whether a prompt check follows.

    Returns
    -------
    bool
        True when a session is due after the prompt wait.
    """
    queue = QuietQueue()
    queue.replace(scan.sessions, now=0.0, quiet_for=lambda _: 0.0)
    return queue.next_due(PROMPT_WAIT_SECONDS) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("is_live", [True, False])
async def test_a_turn_that_ends_before_the_first_scan_is_checked(
    tmp_path: pathlib.Path, *, is_live: bool
) -> None:
    """Only a turn seen to end in this generation outweighs an old message."""
    async with storage_support.opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await _seed(store, {"s1": _old_entry()})
        await _observe_turn(store, 2, generation, state="running")
        if not is_live:
            generation = await store.begin_generation()
        await _observe_turn(store, 3, generation, state="idle")
        collector = Collector.primary(
            store, "w1", options=CollectorOptions(github=False)
        )
        collector.live_background.note_catalogue({"s1": _old_entry()})
        scan = await collector.polls.scan(generation)
        (stored,) = typ.cast(
            "list[dict[str, object]]", (await store.snapshot())["sessions"]
        )
    assert [session.kind for session in scan.sessions] == [PollKind.BACKGROUND], (
        "A native status applies to the idle session."
    )
    assert not scan.sessions[0].is_recent, "The stored message is still old."
    assert _is_checked_early(scan) is is_live, (
        "A turn that ended while nobody watched has no known age."
    )
    assert "_finishedTurn" not in public_session(stored), "Keep the mark private."


@pytest.mark.asyncio
async def test_a_checked_turn_is_not_checked_again_after_a_restart(
    tmp_path: pathlib.Path,
) -> None:
    """A second collector knows which finished turn already had its check."""
    executable, calls = create_fake_lody(tmp_path / "bin", STATUS_RESPONSE)
    entry = msgspec.structs.replace(_entry("s1"), last_message_at=epoch_ms())
    async with storage_support.opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await _seed(store, {"s1": entry})
        await _observe_turn(store, 2, generation, state="running")
        await _observe_turn(store, 3, generation, state="idle")
        scans = [
            await scan_and_poll(store, executable, entry, horizon=CHECK_HORIZON_SECONDS)
            for _ in range(2)
        ]
        polls = Collector.primary(
            store, "w1", options=CollectorOptions(github=False)
        ).polls
        await _observe_turn(store, 4, generation, state="running")
        await _observe_turn(store, 5, generation, state="idle")
        repeated = await polls.scan(generation)
    assert len(calls.read_text("utf-8").splitlines()) == 1, "Read the turn once."
    assert _is_checked_early(scans[0]), "The finished turn needs its check."
    assert not _is_checked_early(scans[1]), "Do not repeat the check."
    assert not _is_checked_early(repeated), "A replay of the same turn is not new."


@pytest.mark.parametrize(
    ("sources", "expected"),
    [
        (["native_background"], True),
        (["schedule", "native_background"], True),
        (["schedule"], False),
        (["automation"], False),
    ],
)
def test_only_native_work_keeps_a_session_in_the_queue(
    sources: list[str], *, expected: bool
) -> None:
    """A native status can neither confirm nor clear the other sources."""
    row = quiet_row({
        "sessionId": "s1",
        "state": "idle",
        "backgroundTaskSources": sources,
    })
    assert row is not None, "A session ID is enough for a row."
    assert row.has_background_work is expected, f"Unexpected rule for {sources}"


@pytest.mark.asyncio
async def test_a_late_check_does_not_cover_a_newer_turn(tmp_path: pathlib.Path) -> None:
    """A check belongs to the turn observed before the upstream read."""
    async with storage_support.opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await _seed(store, {"s1": _old_entry()})
        await _observe_turn(store, 2, generation, state="idle")
        polls = Collector.primary(
            store, "w1", options=CollectorOptions(github=False)
        ).polls
        facts = PollFacts(store)
        (asked,) = (await polls.scan(generation)).sessions
        newer = Turn(user_turn_id="t3", state="completed")
        session = storage_support.observed_session(state="idle", latest_turn=newer)
        event = storage_support.envelope(
            3, options=storage_support.EventOptions(session=session)
        )
        await store.ingest(event, generation)
        await facts.record_checked_turn(asked)
        (pending,) = (await polls.scan(generation)).sessions
        assert pending.has_unchecked_turn, "The late write only covers t2."
        await facts.record_checked_turn(pending)
        (checked,) = (await polls.scan(generation)).sessions
    assert checked.is_turn_checked, "The check for t3 must survive a fresh scan."


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (("a\x1fb", "c"), ("a", "b\x1fc")),
        (("a", None), ("a", "None")),
    ],
)
def test_distinct_turn_fields_cannot_share_a_check(
    first: tuple[str, str | None], second: tuple[str, str | None]
) -> None:
    """Neither a delimiter nor a missing ID can collide with a real ID."""

    def identity(pair: tuple[str, str | None]) -> str | None:
        """Encode a completed turn.

        Returns
        -------
        str or None
            The identity used by the prompt check.
        """
        user, assistant = pair
        return session_activity({
            "latestTurn": {
                "userTurnId": user,
                "assistantTurnId": assistant,
                "state": "completed",
            }
        }).turn

    assert identity(first) != identity(second), "Each turn needs its own check."


def test_active_turn_changes_invalidate_a_pending_or_settled_poll() -> None:
    """A sibling can change while the latest turn and state stay fixed."""
    latest = {"userTurnId": "new", "state": "running"}
    other = {"userTurnId": "old", "state": "running"}
    row = {"state": "running", "latestTurn": latest}
    before = session_activity({**row, "activeTurns": [other, latest]})
    replay = session_activity({**row, "activeTurns": [latest, other]})
    after = session_activity({**row, "activeTurns": [latest]})
    assert before == replay, "Reordering the same active turns is a replay."
    assert before != after, "Recheck a permit when a sibling retires."
    assert activity_key(before) != activity_key(after), "Invalidate settled evidence."


def test_large_active_set_keeps_one_fixed_size_revision() -> None:
    """A hidden sibling affects the queue without retaining its identity."""
    turns = [
        {
            "userTurnId": f"user-{i}",
            "assistantTurnId": f"assistant-{i}",
            "state": "running",
            "durationMs": i,
        }
        for i in range(4096)
    ]
    first = session_activity({"activeTurns": turns[:1]})
    full = session_activity({"activeTurns": turns})
    assert len(full.active_turns_revision or "") == 64, (
        "Retain a single 256-bit revision in the queue."
    )
    assert len(activity_key(full)) == len(activity_key(first)), (
        "Retaining a full set must cost the same as retaining one turn."
    )
    turns.reverse()
    turns[0]["durationMs"] = 0
    assert session_activity({"activeTurns": turns}) == full, (
        "Reordered replays and timing changes leave the revision alone."
    )
    turns[0]["assistantTurnId"] = "replacement"
    assert session_activity({"activeTurns": turns}) != full, (
        "Even a same-count assistant change outside the public preview matters."
    )


def test_empty_active_set_preserves_legacy_key() -> None:
    """Metadata-only projections can reuse a settled answer from before revisions."""
    row = {"lastMessageAt": 1.0}
    assert activity_key(session_activity({**row, "activeTurns": []})) == (
        '[2,"unknown",null,1.0,0,0]'
    ), "An empty revision must add no field to the stored key."
    assert session_activity(row) == session_activity({**row, "activeTurns": [None]}), (
        "Ignore malformed non-turn entries just like an absent active set."
    )


@hypothesis.given(
    ids=st.lists(st.integers(min_value=0, max_value=15), min_size=1, max_size=32),
    data=st.data(),
)
def test_active_revision_counts_repeated_turns(
    ids: list[int], data: st.DataObject
) -> None:
    """Permuting a multiset is a replay, but dropping a duplicate changes it."""
    turns = [{"userTurnId": str(i), "state": "running"} for i in ids]
    repeated = data.draw(st.sampled_from(turns))
    extended = [*turns, repeated]
    shuffled = data.draw(st.permutations(extended))
    before = session_activity({"activeTurns": turns})
    after = session_activity({"activeTurns": extended})
    replay = session_activity({"activeTurns": shuffled})
    assert after == replay, "The order of repeated turns must not affect a permit."
    assert activity_key(before) != activity_key(after), (
        "Dropping one occurrence must invalidate the settled answer."
    )
