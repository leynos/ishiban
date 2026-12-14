"""Regressions for bounded background-task discovery and retained evidence."""

import asyncio
import json
from functools import partial
from unittest import mock

import pytest

from ishiban import background_schedule, background_tasks
from ishiban.background_schedule_policy import (
    MAX_SCHEDULE_MATCH_BYTES,
    MAX_SCHEDULE_MATCHES,
)
from ishiban.background_tasks import BackgroundTaskTracker, read_background_tasks
from ishiban.storage.background_sources import stored_background_sources


def _schedule_page(session_id: str, next_offset: int | None) -> bytes:
    """Encode one Lody schedule page with a targeted enabled schedule.

    Returns
    -------
    bytes
        JSON response containing the requested continuation offset.
    """
    return _schedule_page_for_ids([session_id], next_offset)


def _schedule_page_for_ids(session_ids: list[str], next_offset: int | None) -> bytes:
    """Encode one page containing several enabled existing-session targets.

    Returns
    -------
    bytes
        A schedule page with the requested continuation.
    """
    return json.dumps({
        "schedules": [
            {
                "enabled": True,
                "destination": {"kind": "existing_session", "sessionId": session_id},
            }
            for session_id in session_ids
        ],
        "nextOffset": next_offset,
    }).encode()


def _read_page(
    command: tuple[str, ...],
    _options: object,
    *,
    pages: list[bytes | OSError],
    commands: list[tuple[str, ...]],
) -> bytes:
    """Return a controlled automation response or the next schedule page.

    Returns
    -------
    bytes
        The selected JSON response.

    Raises
    ------
    OSError
        If the selected schedule page models a failed CLI read.
    """
    commands.append(command)
    if command[1] == "automation":
        return b"[]"
    result = pages.pop(0)
    if isinstance(result, OSError):
        raise OSError from result
    return result


def _install_reader(
    monkeypatch: pytest.MonkeyPatch,
    pages: list[bytes | OSError],
    commands: list[tuple[str, ...]],
) -> None:
    """Install one async CLI double shared by the two background probes."""
    reader = mock.AsyncMock(
        side_effect=partial(_read_page, pages=pages, commands=commands)
    )
    monkeypatch.setattr(background_tasks, "read_json_value", reader)
    monkeypatch.setattr(background_schedule, "read_json_value", reader)


@pytest.mark.asyncio
async def test_schedule_probe_reads_every_page_with_bounded_continuation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An enabled schedule beyond the default first page remains visible."""
    commands: list[tuple[str, ...]] = []
    _install_reader(
        monkeypatch,
        [
            _schedule_page("first", 30),
            _schedule_page("later", None),
            _schedule_page("first", 30),
            _schedule_page("later", None),
        ],
        commands,
    )
    lookup = await read_background_tasks("workspace")
    assert lookup.schedule_available, "A complete paginated read must be available."
    assert lookup.schedule_sessions == frozenset({"first", "later"}), (
        "The second page must contribute its enabled session."
    )
    schedule_commands = [command for command in commands if command[1] == "schedule"]
    assert len(schedule_commands) == 4, (
        "A multi-page result must be rechecked before it is published."
    )
    assert "30" in schedule_commands[1], "The continuation must request offset 30."
    assert "0" in schedule_commands[2], "Verification must restart from offset zero."


@pytest.mark.asyncio
async def test_background_lookup_proposes_schedule_checkpoint_without_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Return the proposed checkpoint while leaving the caller's scan unchanged."""
    commands: list[tuple[str, ...]] = []
    pages: list[bytes | OSError] = [
        _schedule_page(f"session-{index}", index + 1)
        for index in range(background_schedule.MAX_SCHEDULE_PAGES)
    ]
    _install_reader(monkeypatch, pages, commands)
    scan = background_schedule.ScheduleScan()
    lookup = await read_background_tasks("workspace", schedule_scan=scan)
    assert lookup.schedule_scan is not None, (
        "A partial read must still propose a resumable checkpoint."
    )
    assert lookup.schedule_scan.next_offset == background_schedule.MAX_SCHEDULE_PAGES, (
        "The proposed scan must retain its next-page checkpoint."
    )
    assert scan == background_schedule.ScheduleScan(), (
        "A read must not mutate the checkpoint it was given."
    )
    assert not lookup.schedule_available, "A partial scan cannot publish membership."


@pytest.mark.asyncio
async def test_schedule_refreshes_progress_beyond_page_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bounded refresh sequence eventually publishes schedules past page 32."""
    offsets: list[int] = []

    def page_for_offset(command: tuple[str, ...], _options: object) -> bytes:
        """Return one checked 30-row page at the requested offset.

        Returns
        -------
        bytes
            A valid schedule response with a forward-only continuation.
        """
        offset = int(command[command.index("--offset") + 1])
        offsets.append(offset)
        return _schedule_page(
            f"session-{offset}", offset + 30 if offset < 960 else None
        )

    monkeypatch.setattr(
        background_schedule,
        "read_json_value",
        mock.AsyncMock(side_effect=page_for_offset),
    )
    scan = background_schedule.ScheduleScan()
    results: list[background_schedule.ScheduleAdvance] = []
    for _ in range(3):
        result = await background_schedule.advance_schedule_scan(
            "workspace",
            "lody",
            request=background_schedule.ScheduleScanRequest(scan=scan),
        )
        results.append(result)
        scan = result.scan  # The collector commits each proposed checkpoint.
    assert len(offsets) <= 3 * background_schedule.MAX_SCHEDULE_PAGES, (
        "Each refresh must retain its bounded page volume."
    )
    assert any(offset >= 960 for offset in offsets), (
        "Later refreshes must reach schedules beyond the first page cap."
    )
    assert any(
        result.available and {"session-0", "session-960"}.issubset(result.sessions)
        for result in results
    ), "A complete later result must include both the first and final pages."


@pytest.mark.asyncio
async def test_schedule_deadline_retains_validated_pages_for_next_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Slow successful pages resume after the scan's total deadline expires."""
    original_timeout = asyncio.timeout
    active_timeout: asyncio.Timeout | None = None
    has_expired = False
    offsets: list[int] = []

    def controlled_timeout(delay: float) -> asyncio.Timeout:
        """Expose the real timeout so the second valid page can expire it.

        Returns
        -------
        asyncio.Timeout
            The scan's actual deadline context.
        """
        nonlocal active_timeout
        active_timeout = original_timeout(delay)
        return active_timeout

    async def slow_page(command: tuple[str, ...], _options: object) -> bytes:
        """Return valid pages while expiring the first scan after page two.

        Returns
        -------
        bytes
            A valid next page until the final continuation.
        """
        nonlocal has_expired
        await asyncio.sleep(0)
        offset = int(command[command.index("--offset") + 1])
        offsets.append(offset)
        if offset == 30 and not has_expired:
            assert active_timeout is not None, (
                "The total scan deadline must own this read."
            )
            active_timeout.reschedule(asyncio.get_running_loop().time())
            has_expired = True
        return _schedule_page(f"session-{offset}", offset + 30 if offset < 90 else None)

    monkeypatch.setattr(
        background_schedule, "read_json_value", mock.AsyncMock(side_effect=slow_page)
    )
    scan = background_schedule.ScheduleScan()
    partial = await background_schedule.advance_schedule_scan(
        "workspace",
        "lody",
        request=background_schedule.ScheduleScanRequest(
            scan=scan, deadline=controlled_timeout
        ),
    )
    assert partial == background_schedule.ScheduleAdvance(failure_kind="deadline"), (
        "A timed-out scan must not publish partial evidence."
    )
    assert scan == background_schedule.ScheduleScan(), (
        "A timed-out read must leave the caller's checkpoint unchanged."
    )
    assert partial.scan.next_offset == 60, (
        "The proposed checkpoint must resume after both validated pages."
    )
    complete = await background_schedule.advance_schedule_scan(
        "workspace",
        "lody",
        request=background_schedule.ScheduleScanRequest(scan=partial.scan),
    )
    assert complete == background_schedule.ScheduleAdvance(
        frozenset({"session-0", "session-30", "session-60", "session-90"}),
        available=True,
    ), "A later refresh must publish all validated pages after reaching the end."
    assert offsets[:4] == [0, 30, 60, 90], (
        "The deadline must resume validated progress before verification."
    )
    assert offsets[4:] == offsets[:4], (
        "The independent verification pass must revisit the same pages."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", ["count", "bytes"])
async def test_collector_schedule_scan_keeps_known_sessions_at_match_budget(
    monkeypatch: pytest.MonkeyPatch, budget: str
) -> None:
    """Off-catalogue schedules cannot starve targets at either real budget."""
    first_ids: list[str]
    second_ids: list[str]
    if budget == "count":
        first_ids = [f"unrelated-{index}" for index in range(MAX_SCHEDULE_MATCHES + 1)]
        second_ids = ["aa", "bbbbbb"]
    else:
        long_id = "x" * (MAX_SCHEDULE_MATCH_BYTES // 2 + 100)
        first_ids = [f"a{long_id}"]
        second_ids = [f"b{long_id}", "aa", "bbbbbb"]
    commands: list[int] = []

    def page_for_offset(command: tuple[str, ...], _options: object) -> bytes:
        """Return irrelevant matches before two known catalogue targets.

        Returns
        -------
        bytes
            One bounded page at the requested offset.
        """
        offset = int(command[command.index("--offset") + 1])
        commands.append(offset)
        return _schedule_page_for_ids(
            first_ids if offset == 0 else second_ids, 30 if offset == 0 else None
        )

    monkeypatch.setattr(
        background_schedule,
        "read_json_value",
        mock.AsyncMock(side_effect=page_for_offset),
    )
    standalone = await background_schedule.advance_schedule_scan("workspace", "lody")
    assert standalone == background_schedule.ScheduleAdvance(failure_kind="capacity"), (
        "An unscoped standalone probe must keep its existing memory budget."
    )
    commands.clear()
    outcome = await background_schedule.advance_schedule_scan(
        "workspace",
        "lody",
        request=background_schedule.ScheduleScanRequest(
            scan=background_schedule.ScheduleScan(),
            known_session_ids=frozenset({"aa", "bbbbbb"}),
        ),
    )
    assert outcome.available, "Unrelated matches must not invalidate collector scans."
    assert outcome.sessions == frozenset({"aa", "bbbbbb"}), (
        "The completed scan must retain only its verified session matches."
    )
    assert commands == [0, 30, 0, 30], (
        "The scan must follow later pages and verify the complete match set."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "later_page", [OSError(), b"{}"], ids=["read-failed", "missing-schedules"]
)
async def test_incomplete_later_schedule_page_preserves_previous_evidence(
    monkeypatch: pytest.MonkeyPatch, later_page: bytes | OSError
) -> None:
    """A failed or malformed continuation cannot erase complete prior evidence."""
    tracker = BackgroundTaskTracker()
    tracker.schedule_sessions = frozenset({"previous"})
    _install_reader(monkeypatch, [_schedule_page("partial", 30), later_page], [])
    tracker.update(await read_background_tasks("workspace"))
    assert tracker.schedule_sessions == frozenset({"previous"}), (
        "An incomplete schedule read must leave the prior complete set intact."
    )


def test_restart_hydrates_each_background_source_independently() -> None:
    """Unavailable first reads retain all persisted source kinds."""
    tracker = BackgroundTaskTracker()
    snapshot: dict[str, object] = {
        "sessions": [
            {"sessionId": "automation", "backgroundTaskSources": ["automation"]},
            {"sessionId": "schedule", "backgroundTaskSources": ["schedule"]},
            {"sessionId": "native", "backgroundTaskSources": ["native_background"]},
        ]
    }
    tracker.hydrate_from_sources(stored_background_sources(snapshot))
    tracker.update(None)
    assert tracker.sources_for("automation") == ["automation"], (
        "A failed automation probe must retain the persisted automation source."
    )
    assert tracker.sources_for("schedule") == ["schedule"], (
        "A failed schedule probe must retain the persisted schedule source."
    )
    assert tracker.sources_for("native") == ["native_background"], (
        "Native evidence must remain independent of the two CLI sources."
    )
