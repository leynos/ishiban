"""Virtual-clock contention and refusal tests against the real admission file."""

import asyncio
import dataclasses as dc
import typing as typ

import pytest
from hypothesis import given
from hypothesis import strategies as st
from lody_process_support import create_fake_lody

from ishiban.background_schedule import ScheduleScanRequest, advance_schedule_scan
from ishiban.lody import read_json_value
from ishiban.lody_admission import ACTIVE, Admission, DeferredError, observe_feedback
from ishiban.lody_budget import Budget, Lane
from ishiban.lody_feedback import RoomWarnings, classify
from ishiban.lody_source import LodySource
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import pathlib

_LANES = (
    ("session", "observe", "--", "a"),
    ("session", "show", "--", "b"),
    ("session", "status", "--", "c"),
    ("session", "history", "d"),
    ("agent-config", "show", "agent"),
    ("automation", "list"),
    ("schedule", "list", "--offset", "70"),
    ("session", "list"),
    ("project", "list"),
    ("github", "list"),
)
_LIMITED = b'{"ok":false,"error":{"streamsContext":{"originalCode":"rate_limited"}}}'


@dc.dataclass(slots=True)
class Clock:
    """Advance admission independently of real subprocess time."""

    now: float = 1000

    def __call__(self) -> float:
        """Read the injected time.

        Returns
        -------
        float
            Seconds since the test epoch.
        """
        return float(self.now)


def _starts(state: Budget) -> dict[str, int]:
    """Read the admitted starts by operation.

    Returns
    -------
    dict
        For example, one start of ``automation.list``.
    """
    return {name: tally.starts for name, tally in state.usage.operations.items()}


async def _good() -> bytes:
    """Represent a completed online request.

    Returns
    -------
    bytes
        A positive CLI envelope.
    """
    return await asyncio.sleep(0, result=b'{"ok":true}')


@pytest.mark.asyncio
@pytest.mark.parametrize("args", _LANES)
async def test_every_auxiliary_refusal_stops_other_lanes(
    tmp_path: pathlib.Path, args: tuple[str, ...]
) -> None:
    """The child runs once, even across a new adapter with a different lane."""
    executable, calls = create_fake_lody(tmp_path, f"payload={_LIMITED.decode()!r}")
    clock = Clock()
    gate = Admission(tmp_path, clock=clock, jitter=lambda: 0)
    with ACTIVE.set(gate):
        await read_json_value((str(executable), *args))
    clock.now += 299
    restarted = dc.replace(gate, interactive=True)
    with ACTIVE.set(restarted), pytest.raises(DeferredError):
        await read_json_value((str(executable), "session", "show", "--", "other"))
    assert len(calls.read_text(encoding="utf-8").splitlines()) == 1, (
        "No child starts during cooldown."
    )


@pytest.mark.asyncio
async def test_shared_half_open_window(tmp_path: pathlib.Path) -> None:
    """Only one worker wins. Living observers cannot clear repeated refusals."""
    clock = Clock()
    gate = Admission(tmp_path, clock=clock, jitter=lambda: 0)
    with ACTIVE.set(gate):
        await observe_feedback(b'{"type":"error","error":"busy ({\\"status\\":429})"}')
    clock.now += 300
    results = await asyncio.gather(
        *(dc.replace(gate).start(Lane.parse(args)) for args in _LANES),
        return_exceptions=True,
    )
    assert results.count(1) == 1, "Only one half-open command can start."
    assert (
        sum(isinstance(item, DeferredError) for item in results) == len(_LANES) - 1
    ), "Every other process must defer."
    with ACTIVE.set(gate):
        await observe_feedback(_LIMITED)
    clock.now += 599
    lane = Lane("session.show")
    with pytest.raises(DeferredError):
        await gate.start(lane)
    clock.now += 1
    for _ in range(5):
        await gate.read(lane, _good)
        clock.now += 59
        with pytest.raises(DeferredError):
            await gate.start(lane)
        clock.now += 1
    assert await gate.apply(lambda state: state.strikes) == 1, (
        "A stable success window removes only one strike."
    )


@pytest.mark.asyncio
async def test_negative_members_and_priority(tmp_path: pathlib.Path) -> None:
    """One timed-out operation does not mark the workspace rate limited."""
    clock = Clock()
    gate = Admission(tmp_path, clock=clock, jitter=lambda: 0.25)
    lane = Lane.parse(_LANES[1])

    async def timeout() -> bytes:
        """Simulate a read whose own deadline expired.

        Raises
        ------
        TimeoutError
            No valid response was received.
        """
        await asyncio.sleep(0)
        raise TimeoutError

    with pytest.raises(TimeoutError):
        await gate.read(lane, timeout)
    clock.now += 10
    await dc.replace(gate, interactive=True).read(Lane.parse(_LANES[2]), _good)
    clock.now += 10
    with pytest.raises(DeferredError):
        await gate.start(Lane("session.list"))
    clock.now += 54
    with pytest.raises(DeferredError):
        await dc.replace(gate).start(lane)
    clock.now += 1
    await gate.read(lane, _good)
    assert await gate.apply(lambda state: not state.negatives), (
        "Success clears the failure."
    )


@pytest.mark.asyncio
async def test_isolated_room_and_permission(tmp_path: pathlib.Path) -> None:
    """A healthy interactive room remains accessible until a permission failure."""
    clock = Clock()
    gate = Admission(tmp_path, interactive=True, clock=clock)
    await gate.room("b", 900)
    with pytest.raises(DeferredError):
        await gate.start(Lane.parse(_LANES[1]))
    await gate.read(Lane.parse(_LANES[2]), _good)
    with ACTIVE.set(gate):
        await observe_feedback(b'{"ok":false,"status":403}')
    clock.now += 100000
    with pytest.raises(DeferredError):
        await dc.replace(gate).start(Lane("session.list"))
    assert await gate.apply(lambda state: state.refused) == 0, "No workspace 429."


def test_dates_and_reset() -> None:
    """Use the greatest valid minimum. Never scan successful payload contents."""
    date = (
        b'{"ok":false,"status":429,'
        b'"headers":{"Retry-After":"Thu, 01 Jan 1970 01:00:00 GMT"}}'
    )
    assert classify(date, 1000).minimum == 2600, "HTTP dates use wall time."
    reset = (
        b'{"ok":false,"status":429,'
        b'"headers":{"retry-after":"20","X-RateLimit-Reset":"9000"}}'
    )
    assert classify(reset, 1000).minimum == 8000, "Reset wins over shorter retry hints."
    assert classify(b'{"ok":true,"error":"rate_limited"}', 0).kind == "success", (
        "Successful data cannot inject a cooldown."
    )


def test_strict_room_framing() -> None:
    """A fragment or arbitrary log suffix cannot inject a warning."""
    framer = RoomWarnings()
    warning = b"[session.observe] [abc] rate limited, retrying in 42s: secret"
    assert not list(framer.feed(b"x" * 100000 + warning)), "Discard oversized noise."
    assert not list(framer.feed(b"\n" + warning[:20])), "Wait for the action."
    assert list(framer.feed(warning[20:])) == [("abc", 43)], "Round up the delay."
    assert not framer.prefix, "Do not retain the error detail."


@pytest.mark.asyncio
async def test_cached_catalogue_requires_exact_facts(tmp_path: pathlib.Path) -> None:
    """A changed local cache cannot claim a fresh complete membership."""
    page = '{"ok":true,"workspaceId":"ws","sessions":[]}'
    executable, calls = create_fake_lody(tmp_path, f"payload={page!r}")
    source = LodySource("ws", str(executable))
    clock = Clock()
    gate = Admission(tmp_path, clock=clock)
    with ACTIVE.set(gate):
        initial = await source.discover()
        with pytest.raises(DeferredError):
            await source.discover()
        clock.now += 300
        cached = await source.discover()
        assert cached == dc.replace(initial, is_cached=True), "Label cached metadata."
        clock.now += 300
        create_fake_lody(tmp_path, f"payload={page.replace('ws', 'other')!r}")
        with pytest.raises(ProtocolError, match="differs"):
            await source.discover()
    assert calls.read_text(encoding="utf-8").count("--offline") == 2, (
        "Only the initial read syncs."
    )


@pytest.mark.asyncio
async def test_a_claimed_offline_read_names_its_wait(tmp_path: pathlib.Path) -> None:
    """Another worker learns how long the first claim has left."""
    clock = Clock()
    first, second = (Admission(tmp_path, clock=clock) for _ in range(2))
    await first.offline_slot()
    clock.now += 100
    with pytest.raises(DeferredError) as deferred:
        await second.offline_slot()
    assert deferred.value.retry_after == 200, "Report only the time that remains."
    clock.now += 200
    await second.offline_slot()


@pytest.mark.asyncio
async def test_schedule_deferral_keeps_progress(tmp_path: pathlib.Path) -> None:
    """A scan cannot burst pages or reset on a reconnect within its TTL."""
    executable, calls = create_fake_lody(
        tmp_path, """payload='{"schedules":[],"nextOffset":10}'"""
    )
    with ACTIVE.set(Admission(tmp_path, clock=Clock())):
        first = await advance_schedule_scan("ws", str(executable))
        second = await advance_schedule_scan(
            "ws", str(executable), request=ScheduleScanRequest(scan=first.scan)
        )
    assert first.scan.next_offset == 10, "Checkpoint after one validated page."
    assert second.scan == first.scan, "A deferred read preserves the checkpoint."
    assert len(calls.read_text(encoding="utf-8").splitlines()) == 1, (
        "No pagination burst."
    )


@given(st.integers(1, 18), st.integers(0, 100000), st.floats(0, 0.25))
def test_cooldown_floor(strikes: int, hint: int, jitter: float) -> None:
    """A server floor always wins, even beyond the cap or after a restart."""
    budget = Budget()
    for _ in range(strikes):
        budget.refusal(0, hint, jitter)
    expected = max(hint, min(7200, 300 * 2 ** (strikes - 1) * (1 + jitter)))
    assert budget.cooldown == expected, "Jitter cannot lower the refusal minimum."
    assert not budget.reserve(Lane("session.show"), expected - 1, interactive=True), (
        "Even urgent reads wait until the floor."
    )


@pytest.mark.asyncio
async def test_independent_success_deadlines(tmp_path: pathlib.Path) -> None:
    """The two background sources keep separate clocks across reconnects."""
    clock = Clock()
    worker = Admission(tmp_path, clock=clock)
    automation = Lane("automation.list")
    schedule = Lane("schedule.list")
    await worker.read(automation, _good)
    clock.now += 10
    await worker.read(schedule, _good)
    clock.now += 600
    with pytest.raises(DeferredError):
        await dc.replace(worker).start(automation)
    await dc.replace(worker).read(schedule, _good)
    clock.now += 290
    await dc.replace(worker).read(automation, _good)
    assert await worker.apply(_starts) == {
        automation.name: 2,
        schedule.name: 2,
    }, "Only due lanes start."


@pytest.mark.asyncio
async def test_corrupt_state_stops_launch(tmp_path: pathlib.Path) -> None:
    """An unreadable budget never means permission to start over."""
    (tmp_path / "budget.json").write_bytes(b"{")
    with pytest.raises(DeferredError):
        await Admission(tmp_path).start(Lane("session.follow"))


@pytest.mark.asyncio
async def test_changed_catalogue_resets_even_on_deferral(
    tmp_path: pathlib.Path,
) -> None:
    """A later return to the old catalogue cannot revive its partial matches."""
    executable, calls = create_fake_lody(
        tmp_path, """payload='{"schedules":[],"nextOffset":10}'"""
    )
    old = ScheduleScanRequest(known_session_ids=frozenset({"a"}))
    with ACTIVE.set(Admission(tmp_path, clock=Clock())):
        first = await advance_schedule_scan("ws", str(executable), request=old)
        changed = ScheduleScanRequest(
            scan=first.scan.checkpointed(10, {"a"}), known_session_ids=frozenset({"b"})
        )
        second = await advance_schedule_scan("ws", str(executable), request=changed)
        third = await advance_schedule_scan(
            "ws", str(executable), request=dc.replace(old, scan=second.scan)
        )
    assert second.scan.known_session_ids == changed.known_session_ids, "Adopt B."
    assert third.scan.next_offset == 0, "Restart A at the first page."
    assert not third.scan.matched_sessions, "Discard A's previous matches."
    assert len(calls.read_text(encoding="utf-8").splitlines()) == 1, (
        "Neither deferral starts a read."
    )


@pytest.mark.asyncio
async def test_invalid_schedule_cannot_claim_freshness(tmp_path: pathlib.Path) -> None:
    """A non-advancing page is a failed read even with a valid list field."""
    executable, _ = create_fake_lody(
        tmp_path, """payload='{"schedules":[],"nextOffset":0}'"""
    )
    worker = Admission(tmp_path, clock=Clock())
    with ACTIVE.set(worker):
        result = await advance_schedule_scan("ws", str(executable))
    assert result.failure_kind == "protocol", "Reject the repeated offset."
    fresh = await worker.apply(lambda state: state.fresh)
    assert "schedule.list" not in fresh, "A rejected page has no success TTL."
