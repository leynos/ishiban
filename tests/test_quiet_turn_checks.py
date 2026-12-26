"""Check each finished turn once, from its stored evidence to its one poll."""

import typing as typ
from unittest import mock

import msgspec
import pytest
import storage_support
from quiet_poll_support import VirtualTime
from test_quiet_poll_end_to_end import HOUR_MS, _entry, _seed

from ishiban.collector import Collector, CollectorOptions
from ishiban.collector_polls import PollGeneration
from ishiban.domain import Turn
from ishiban.live_background_probe import epoch_ms
from ishiban.public_projection import public_session
from ishiban.quiet_queue import PROMPT_WAIT_SECONDS, PollKind, QuietQueue
from ishiban.read_pacer import ReadPacer
from ishiban.storage.quiet_rows import quiet_row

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
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second collector knows which finished turn already had its check."""
    time = VirtualTime()

    async def sleep(delay: float) -> None:
        """Stop the queue soon after the prompt check.

        Raises
        ------
        TimeoutError
            Past the horizon, as when the collector stops.
        """
        await time.sleep(delay)
        if time.now > CHECK_HORIZON_SECONDS:
            message = "The queue has run long enough."
            raise TimeoutError(message)

    entry = msgspec.structs.replace(_entry("s1"), last_message_at=epoch_ms())
    probe = mock.AsyncMock(return_value=False)
    async with storage_support.opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        await _seed(store, {"s1": entry})
        await _observe_turn(store, 2, generation, state="running")
        await _observe_turn(store, 3, generation, state="idle")
        scans = []
        for _ in range(2):
            collector = Collector.primary(
                store,
                "w1",
                options=CollectorOptions(
                    github=False, poll_pacer=ReadPacer(lambda: time.now, sleep)
                ),
            )
            collector.live_background.note_catalogue({"s1": entry})
            scans.append(await collector.polls.scan(generation))
            if len(scans) == 1:
                monkeypatch.setattr(collector.live_background, "probe", probe)
                with pytest.raises(TimeoutError, match="long enough"):
                    await collector.polls.run(
                        PollGeneration(
                            number=generation,
                            persist_native=mock.AsyncMock(),
                            readers=collector._observer.readers,
                        )
                    )
        await _observe_turn(store, 4, generation, state="running")
        await _observe_turn(store, 5, generation, state="idle")
        repeated = await collector.polls.scan(generation)
    probe.assert_awaited_once()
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
