"""Prove what the collector learns when Lody cannot name a session's state."""

import contextlib
import typing as typ
from unittest import mock

import msgspec
import pytest
import storage_support
from lody_process_support import create_fake_lody
from quiet_collector_support import scan_and_poll
from test_quiet_poll_end_to_end import HOUR_SECONDS, UNKNOWN_RESPONSE, _entry

from ishiban import lazy_activity
from ishiban.collector import Collector, CollectorOptions
from ishiban.domain import Turn
from ishiban.quiet_polls import PollReport
from ishiban.quiet_queue import MAX_WAIT_SECONDS, RETRY_WAIT_SECONDS
from ishiban.storage import session_activity

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.domain import CatalogueEntry
    from ishiban.storage import Store

COMPLETED_RESPONSE = UNKNOWN_RESPONSE.replace(
    '"activeTurns": [],',
    '"activeTurns": [], "latestTurn": {"userTurnId": "u1", "state": "completed"},',
)
# Long enough for one read, which starts ten seconds in.
ONE_READ_SECONDS = 60.0


class _Unknown(typ.NamedTuple):
    """One unknown session, and the Lody that will be asked about it."""

    store: Store
    entry: CatalogueEntry
    executable: pathlib.Path
    calls: pathlib.Path

    async def poll(self, horizon: float) -> None:
        """Run one more collector's queue on this journal."""
        await scan_and_poll(self.store, self.executable, self.entry, horizon=horizon)


@contextlib.asynccontextmanager
async def _unknown_session(
    directory: pathlib.Path, body: str
) -> cabc.AsyncIterator[_Unknown]:
    """Store a session that only the catalogue knows, in generation one.

    Yields
    ------
    _Unknown
        The open journal and a Lody that runs ``body``.
    """
    executable, calls = create_fake_lody(directory / "bin", body)
    entry = _entry("s1")
    async with storage_support.opened_store(directory) as store:
        await store.catalogue(entry, await store.begin_generation())
        yield _Unknown(store, entry, executable, calls)


async def _state(store: Store) -> object:
    """Read the only session's published state.

    Returns
    -------
    object
        The state that the board shows.
    """
    (session,) = storage_support.as_snapshot(await store.snapshot())["sessions"]
    return session["state"]


@pytest.mark.asyncio
async def test_a_completed_last_turn_shows_an_unknown_session_as_idle(
    tmp_path: pathlib.Path,
) -> None:
    """The board shows idle, and a replay of Lody's answer keeps it."""
    async with _unknown_session(tmp_path, COMPLETED_RESPONSE) as asked:
        before = await _state(asked.store)
        await asked.poll(ONE_READ_SECONDS)
        polled = await _state(asked.store)
        replayed = storage_support.observed_session(
            state="unknown", latest_turn=Turn("u1", "completed")
        )
        event = storage_support.envelope(
            1,
            options=storage_support.EventOptions(
                session=msgspec.structs.replace(replayed, session_id="s1")
            ),
        )
        await asked.store.ingest(event, 1)
        after = await _state(asked.store)
    assert before == "unknown", "Start without evidence."
    assert (polled, after) == ("idle", "idle"), "Keep one answer for one fact."
    assert asked.calls.exists(), "The answer must come from the poll."


@pytest.mark.asyncio
async def test_a_failed_activity_read_is_due_again_after_two_minutes(
    tmp_path: pathlib.Path,
) -> None:
    """A real child that fails must not cost the session a long wait."""
    async with _unknown_session(tmp_path, "raise SystemExit(1)") as asked:
        with mock.patch.object(PollReport, "log", autospec=True) as log:
            await asked.poll(ONE_READ_SECONDS)
        state = await _state(asked.store)
    ((report,), _options) = log.call_args_list[0]
    assert asked.calls.exists(), "The read must start."
    assert report.outcome == "failed", "Do not report a failure as an answer."
    assert report.wait_seconds == RETRY_WAIT_SECONDS < MAX_WAIT_SECONDS, (
        "Ask again soon."
    )
    assert state == "unknown", "A failure is not evidence."


@pytest.mark.asyncio
async def test_an_answer_settled_under_the_old_rule_is_asked_again(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A journal from an earlier build must not keep its sessions unknown."""
    async with _unknown_session(tmp_path, UNKNOWN_RESPONSE) as asked:
        polls = Collector.primary(
            asked.store, "w1", options=CollectorOptions(github=False)
        ).polls
        with monkeypatch.context() as earlier:
            earlier.setattr(session_activity, "_SETTLED_RULE", 1)
            await asked.poll(HOUR_SECONDS)
            (kept,) = (await polls.scan(1)).sessions
        (current,) = (await polls.scan(1)).sessions
    assert kept.is_settled, "The earlier build stored a final answer."
    assert not current.is_settled, "The new rule can read more from the same answer."


@pytest.mark.asyncio
async def test_an_activity_read_allows_for_a_slow_synchronization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A read may take 45 seconds, and may first wait as long for a permit."""
    read = mock.AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(lazy_activity, "read_json_object", read)
    reader = lazy_activity.LazyActivity("w1", "leynos")
    assert await reader.read("s1", 1) is None, "Report no evidence."
    await reader.close()
    seconds = read.await_args_list[0].kwargs["limits"].deadline_seconds
    assert seconds == pytest.approx(45), "Allow for a slow synchronization."
    assert seconds * 2 <= (lazy_activity.MAX_OBSERVATION_LIFETIME_SECONDS), (
        "Leave a queued read its whole time."
    )
