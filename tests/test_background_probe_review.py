"""Regressions for background-probe failure and domain evidence boundaries."""

import logging
from unittest import mock

import pytest
from diagnostic_assertions import drain

from ishiban import (
    background_schedule,
    background_tasks,
    live_background_probe,
    native_status_reader,
)
from ishiban.background_policy import NativeStatusFacts, classify_native_background
from ishiban.background_tasks import BackgroundTaskLookup, BackgroundTaskTracker
from ishiban.domain import CatalogueEntry
from ishiban.protocol import ProtocolError
from ishiban.public_projection import public_session


@pytest.mark.parametrize(
    "case",
    [
        (TimeoutError("private deadline"), "deadline"),
        (ProtocolError("private protocol"), "protocol"),
        (OSError("private command"), "cli"),
    ],
)
@pytest.mark.parametrize("probe", ["automation", "schedule", "native"])
@pytest.mark.asyncio
async def test_background_probe_failures_emit_redacted_categories(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    case: tuple[Exception, str],
    probe: str,
) -> None:
    """Each bounded probe reports its safe failure class without private text."""
    failure, category = case
    module = {
        "automation": background_tasks,
        "schedule": background_schedule,
        "native": native_status_reader,
    }[probe]
    monkeypatch.setattr(module, "read_json_value", mock.AsyncMock(side_effect=failure))
    if probe == "native":
        # The single native read returns a typed category; its sweeping batch
        # owns the aggregate warning, so the read itself must stay silent.
        with caplog.at_level(logging.WARNING, logger="ishiban.live_background_probe"):
            outcome = await native_status_reader.read_native_status_outcome(
                "workspace", "session-private", "lody"
            )
        assert outcome.failure_category == category, (
            "The native read must return its fixed failure class."
        )
        drain()
        assert not [r for r in caplog.records if r.name.startswith("ishiban.")], (
            "The single native read must not log; only the sweep batch does."
        )
        return
    logger_name = module.__name__
    with caplog.at_level(logging.WARNING, logger=logger_name):
        if probe == "automation":
            await background_tasks._read_automation_sessions("workspace", "lody")
        else:
            await background_schedule.advance_schedule_scan("workspace", "lody")
    drain()
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == logger_name and record.levelno == logging.WARNING
    ]
    assert len(warnings) == 1, "Each failed probe needs one bounded warning."
    assert f"category={category}" in warnings[0], "The failure class must be fixed."
    assert "private" not in warnings[0], "Failure text and identities must be absent."


def test_malformed_native_status_is_unavailable() -> None:
    """The public decode function obeys its documented unusable-result contract."""
    assert (
        live_background_probe.decode_native_background_status(
            b"{", expected_session_id="session-private"
        )
        is None
    ), "Malformed status cannot escape as a decode error."


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        (NativeStatusFacts("idle", "running", "machine", has_active_turn=False), True),
        (
            NativeStatusFacts("running", "running", "machine", has_active_turn=False),
            False,
        ),
        (NativeStatusFacts("idle", "running", "machine", has_active_turn=True), False),
        (NativeStatusFacts("idle", "unknown", "machine", has_active_turn=False), False),
        (NativeStatusFacts("idle", "running", "none", has_active_turn=False), None),
    ],
)
def test_native_status_policy_needs_idle_without_turn_and_machine_presence(
    facts: NativeStatusFacts, *, expected: bool | None
) -> None:
    """Pure status policy distinguishes out-of-turn machine work from a turn."""
    assert classify_native_background(facts) is expected, (
        "Only idle, turn-free machine presence establishes native work."
    )


@pytest.mark.asyncio
async def test_unusable_native_read_returns_fixed_category_without_identity(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A syntactically valid but unusable status read stays a typed outcome."""
    monkeypatch.setattr(
        native_status_reader,
        "read_json_value",
        mock.AsyncMock(return_value=b'{"ok":false,"sessionId":"private"}'),
    )
    with caplog.at_level(logging.WARNING, logger="ishiban.live_background_probe"):
        outcome = await native_status_reader.read_native_status_outcome(
            "workspace", "private", "lody"
        )
    assert outcome.status is None, "An unusable status is unavailable."
    assert outcome.failure_category == "unavailable", (
        "The outcome must carry the fixed unavailable category."
    )
    drain()
    assert not [r for r in caplog.records if r.name.startswith("ishiban.")], (
        "Only the sweep batch may warn; a direct read must stay silent."
    )


def test_catalogue_entry_rejects_inconsistent_background_summary() -> None:
    """A public background flag cannot contradict its source list."""
    with pytest.raises(ValueError, match="Background task flag"):
        CatalogueEntry(
            session_id="session-private",
            machine_id="machine-private",
            title="Task",
            archived=False,
            repo_full_name=None,
            branch_name=None,
            pull_requests=[],
            stage="unclassified",
            stage_reason="No PR evidence",
            has_background_task=True,
            background_task_sources=[],
        )


def test_public_background_elevation_uses_only_projection_facts() -> None:
    """Public shaping is a pure read and leaves retained observer state intact."""
    projection: dict[str, object] = {
        "state": "idle",
        "hasBackgroundTask": True,
        "backgroundTaskSources": ["schedule"],
        "activeTurns": [],
    }
    shaped = public_session(projection)
    assert shaped["state"] == "awaiting_background", (
        "Only the public copy receives effective idle background activity."
    )
    assert projection["state"] == "idle", (
        "The durable projection cannot be rewritten by presentation."
    )


def test_tracker_warns_once_on_source_unavailability_transition(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Repeated unavailable reads retain evidence without repeating warnings."""
    tracker = BackgroundTaskTracker()
    with caplog.at_level(logging.WARNING):
        tracker.update(
            BackgroundTaskLookup(
                automation_sessions=frozenset({"session-private"}),
                automation_available=True,
            )
        )
        tracker.update(BackgroundTaskLookup(automation_available=False))
        tracker.update(BackgroundTaskLookup(automation_available=False))
    drain()
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("ishiban.background")
        and record.levelno == logging.WARNING
    ]
    assert len(warnings) == 1, "An unchanged failure state should be rate-limited."
    assert "category=automation" in warnings[0], "The source label is bounded."
    assert "session-private" not in warnings[0], "No identity may enter diagnostics."
    assert tracker.sources_for("session-private") == ["automation"], (
        "An unavailable source retains its last known members."
    )


@pytest.mark.asyncio
async def test_changed_catalogue_checkpoint_emits_bounded_reset_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Changing eligible IDs discards old progress with an observable reason."""
    scan = background_schedule.ScheduleScan(
        next_offset=30,
        matched_sessions=frozenset({"session-private"}),
        known_session_ids=frozenset({"session-private"}),
    )
    monkeypatch.setattr(
        background_schedule,
        "read_json_value",
        mock.AsyncMock(return_value=b'{"schedules":[]}'),
    )
    with caplog.at_level(logging.WARNING, logger="ishiban.background_schedule"):
        await background_schedule.advance_schedule_scan(
            "workspace",
            "lody",
            request=background_schedule.ScheduleScanRequest(
                scan=scan, known_session_ids=frozenset({"other"})
            ),
        )
    drain()
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == "ishiban.background_schedule"
        and record.levelno == logging.WARNING
    ]
    assert len(warnings) == 1, "A reset must have one operator-visible reason."
    assert "category=catalogue_changed" in warnings[0], "The reason is fixed."
    assert "session-private" not in warnings[0], "The old identity stays private."


def test_native_membership_change_logs_count_without_identity(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A membership transition identifies its size without exposing a session."""
    tracker = BackgroundTaskTracker()
    with caplog.at_level(logging.DEBUG):
        tracker.update_native_background("session-private", is_active=True)
    drain()
    records = [
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("ishiban.background")
        and record.levelno in {logging.DEBUG, logging.INFO}
    ]
    assert len(records) == 1, "One native membership change needs one summary."
    assert "count=1" in records[0], "The summary uses a bounded count."
    assert "session-private" not in records[0], "The identity stays private."
