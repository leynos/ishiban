"""Keep collector schedule checkpoints valid across catalogue and task changes."""

import asyncio
from unittest import mock

import pytest
import test_background_task_regressions as schedule_support

from ishiban import background_schedule


def _partial_scan() -> background_schedule.ScheduleScan:
    """Seed an incomplete scan awaiting its later page.

    Returns
    -------
    ScheduleScan
        A checkpoint with one earlier matching session.
    """
    return background_schedule.ScheduleScan(
        next_offset=30, matched_sessions=frozenset({"earlier"})
    )


async def _advance_once(
    scan: background_schedule.ScheduleScan,
    *,
    known_session_ids: frozenset[str] | None = None,
) -> background_schedule.ScheduleAdvance:
    """Run one read and return its proposed checkpoint result.

    Returns
    -------
    ScheduleAdvance
        The verified or partial result and its proposed replacement scan.
    """
    return await background_schedule.advance_schedule_scan(
        "workspace",
        "lody",
        request=background_schedule.ScheduleScanRequest(
            scan=scan, known_session_ids=known_session_ids
        ),
    )


async def _advance_repeatedly(
    scan: background_schedule.ScheduleScan,
    *,
    known_session_ids: frozenset[str] | None = None,
    rounds: int = 3,
) -> list[background_schedule.ScheduleAdvance]:
    """Commit each proposed checkpoint and collect consecutive read results.

    Returns
    -------
    list[ScheduleAdvance]
        One result per refresh, matching how the collector tracker commits.
    """
    outcomes: list[background_schedule.ScheduleAdvance] = []
    for _ in range(rounds):
        result = await _advance_once(scan, known_session_ids=known_session_ids)
        outcomes.append(result)
        scan = result.scan
    return outcomes


def _assert_checkpoint_discarded(
    scan: background_schedule.ScheduleScan, reason: str
) -> None:
    """Require an uncertain checkpoint to be unavailable for later refreshes."""
    assert (scan.next_offset, scan.matched_sessions) == (0, frozenset()), reason


@pytest.mark.parametrize(
    "replacement", [None, "e"], ids=["deletion", "same-count-change"]
)
@pytest.mark.asyncio
async def test_changed_schedule_pages_never_publish_a_mixed_scan(
    monkeypatch: pytest.MonkeyPatch, replacement: str | None
) -> None:
    """Fresh Lody pages must agree before a multi-page scan becomes available."""
    schedules = ["a", "b", "c", "d"]
    current = ["b", "c", "d", *([replacement] if replacement else [])]
    known_ids = frozenset({"a", "b", "c", "d", "e"})
    reads = 0

    def fresh_page(command: tuple[str, ...], _options: object) -> bytes:
        """Delete the first schedule between two offset-based CLI reads.

        Returns
        -------
        bytes
            A valid page from the schedule list current at this request.
        """
        nonlocal reads
        offset = int(command[command.index("--offset") + 1])
        page_ids = schedules[offset : offset + 2]
        next_offset = offset + 2 if offset + 2 < len(schedules) else None
        reads += 1
        if reads == 1:
            schedules[:] = current
        return schedule_support._schedule_page_for_ids(page_ids, next_offset)

    monkeypatch.setattr(
        background_schedule,
        "read_json_value",
        mock.AsyncMock(side_effect=fresh_page),
    )
    scan = background_schedule.ScheduleScan()
    outcomes = await _advance_repeatedly(scan, known_session_ids=known_ids)

    expected = frozenset(current)
    assert all(
        not outcome.available or outcome.sessions == expected for outcome in outcomes
    ), "A mixed pre-deletion and post-deletion page set must never be published."
    assert any(outcome.available for outcome in outcomes), (
        "A stable later scan must eventually publish the changed schedule list."
    )


@pytest.mark.asyncio
async def test_changed_catalogue_ids_restart_a_partial_schedule_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A new session ID set cannot publish an incomplete old match set."""
    monkeypatch.setattr(background_schedule, "MAX_SCHEDULE_PAGES", 1)
    offsets: list[int] = []
    known_ids = frozenset({"old"})

    def page(command: tuple[str, ...], _options: object) -> bytes:
        """Return the two pages for whichever catalogue is current.

        Returns
        -------
        bytes
            Valid schedule data at the requested offset.
        """
        offset = int(command[command.index("--offset") + 1])
        offsets.append(offset)
        session_id = next(iter(known_ids))
        return schedule_support._schedule_page(session_id, 30 if offset == 0 else None)

    monkeypatch.setattr(
        background_schedule, "read_json_value", mock.AsyncMock(side_effect=page)
    )
    scan = background_schedule.ScheduleScan()
    scan = (await _advance_once(scan, known_session_ids=known_ids)).scan
    known_ids = frozenset({"new"})
    scan = (await _advance_once(scan, known_session_ids=known_ids)).scan
    outcomes = await _advance_repeatedly(scan, known_session_ids=known_ids)
    assert offsets == [0, 0, 30, 0, 30], (
        "A changed catalogue must restart and verify the complete later scan."
    )
    assert outcomes[-1] == background_schedule.ScheduleAdvance(
        frozenset({"new"}), available=True
    ), "The next complete result must exclude old catalogue matches."


@pytest.mark.asyncio
async def test_malformed_continuation_discards_schedule_checkpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An invalid later page cannot retain an earlier partial checkpoint."""
    scan = _partial_scan()
    monkeypatch.setattr(
        background_schedule, "read_json_value", mock.AsyncMock(return_value=b"{}")
    )
    result = await _advance_once(scan)
    assert result == background_schedule.ScheduleAdvance(failure_kind="protocol"), (
        "Malformed data must remain unavailable."
    )
    _assert_checkpoint_discarded(
        result.scan, "A malformed page must discard the incomplete scan."
    )


@pytest.mark.asyncio
async def test_external_cancellation_propagates_without_partial_checkpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancelled collector work cannot publish or retain an uncertain page."""
    entered = asyncio.Event()
    release = asyncio.Event()

    async def blocked_page(_command: tuple[str, ...], _options: object) -> bytes:
        """Hold an in-flight page until the caller cancels it.

        Returns
        -------
        bytes
            A valid page if the test releases the read.
        """
        entered.set()
        await release.wait()
        return schedule_support._schedule_page("later", None)

    monkeypatch.setattr(
        background_schedule,
        "read_json_value",
        mock.AsyncMock(side_effect=blocked_page),
    )
    scan = _partial_scan()
    task = asyncio.create_task(_advance_once(scan))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)
    finally:
        release.set()
    assert scan == _partial_scan(), (
        "Cancellation must leave the caller's checkpoint unchanged."
    )
