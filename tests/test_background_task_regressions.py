"""Regressions for bounded background-task discovery and retained evidence."""

import json
import typing as typ
from functools import partial
from unittest import mock

import pytest

from ishiban import background_schedule, background_tasks
from ishiban.background_tasks import BackgroundTaskTracker, read_background_tasks

if typ.TYPE_CHECKING:
    import collections.abc as cabc


def _schedule_page(session_id: str, next_offset: int | None) -> bytes:
    """Encode one Lody schedule page with a targeted enabled schedule.

    Returns
    -------
    bytes
        JSON response containing the requested continuation offset.
    """
    return json.dumps({
        "schedules": [
            {
                "enabled": True,
                "destination": {"kind": "existing_session", "sessionId": session_id},
            }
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
        [_schedule_page("first", 30), _schedule_page("later", None)],
        commands,
    )
    lookup = await read_background_tasks("workspace")
    assert lookup.schedule_available, "A complete paginated read must be available."
    assert lookup.schedule_sessions == frozenset({"first", "later"}), (
        "The second page must contribute its enabled session."
    )
    schedule_commands = [command for command in commands if command[1] == "schedule"]
    assert len(schedule_commands) == 2, (
        "The nextOffset cursor must trigger one more page."
    )
    assert "30" in schedule_commands[1], "The continuation must request offset 30."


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
    results = [
        await background_schedule.read_schedule_sessions("workspace", "lody", scan=scan)
        for _ in range(3)
    ]
    assert len(offsets) <= 3 * background_schedule.MAX_SCHEDULE_PAGES, (
        "Each refresh must retain its bounded page volume."
    )
    assert any(offset >= 960 for offset in offsets), (
        "Later refreshes must reach schedules beyond the first page cap."
    )
    assert any(
        available and {"session-0", "session-960"}.issubset(sessions)
        for sessions, available in results
    ), "A complete later result must include both the first and final pages."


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
    snapshot: cabc.Mapping[str, object] = {
        "sessions": [
            {"sessionId": "automation", "backgroundTaskSources": ["automation"]},
            {"sessionId": "schedule", "backgroundTaskSources": ["schedule"]},
            {"sessionId": "native", "backgroundTaskSources": ["native_background"]},
        ]
    }
    tracker.hydrate_from_snapshot(snapshot)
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
