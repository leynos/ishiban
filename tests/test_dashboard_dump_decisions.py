"""Pin family selection, task order and visibility in the read-only export."""

import dataclasses as dc
import typing as typ

import pytest
from test_dashboard_dump import _sample_session
from test_dashboard_dump_review import _dump, _only_task

from ishiban.dashboard_dump import build_dashboard_dump
from ishiban.dashboard_families import has_current_recency
from ishiban.public_projection import public_session


def test_stale_recency_watermark_keeps_family_provisional() -> None:
    """A checked history from an older execution remains provisional evidence."""
    root = _sample_session("root", state="idle")
    root.update(
        latestHistoryAt="2026-12-09T15:00:00Z",
        recencyChecked=True,
        lastActivityEventId=3,
        recencyActivityEventId=3,
    )
    child = _sample_session("child", state="idle", parent_id="root")
    child.update(
        createdAt="2026-12-09T16:00:00Z",
        latestHistoryAt="2026-12-09T14:00:00Z",
        recencyChecked=True,
        lastActivityEventId=3,
        recencyActivityEventId=2,
    )
    task = _only_task(_dump([root, child]))
    assert task["recencyIncomplete"] is True, (
        "A checked watermark from an older execution must remain provisional."
    )
    assert task["activitySessionId"] == "root", (
        "Known newer root history must beat the child's older retained history."
    )


def test_running_preference_applies_only_while_recency_is_incomplete() -> None:
    """A running child wins provisionally, while settled newer history wins later."""
    root = _sample_session("root", state="idle")
    root.update(latestHistoryAt="2026-12-09T15:00:00Z", recencyChecked=True)
    child = _sample_session("child", state="running", parent_id="root")
    child.update(latestHistoryAt="2026-12-09T14:00:00Z", recencyChecked=False)

    provisional = _only_task(_dump([root, child]))
    assert provisional["recencyIncomplete"] is True, (
        "The unchecked child must make selection provisional."
    )
    assert provisional["activitySessionId"] == "child", (
        "Running observed activity wins while any recency lookup is pending."
    )

    child["recencyChecked"] = True
    settled = _only_task(_dump([root, child]))
    assert settled["recencyIncomplete"] is False, (
        "Both current checks must settle family recency."
    )
    assert settled["activitySessionId"] == "root", (
        "Settled newer history must beat an older running child."
    )


def test_task_order_includes_closed_unavailable_and_hidden_families() -> None:
    """Exact task order follows visibility, repository, stage and identity."""
    zeta = _sample_session("zeta", stage="planning")
    zeta["repoFullName"] = "zeta/project"
    closed = _sample_session("closed", stage="closed")
    closed["repoFullName"] = "alpha/project"
    unavailable = _sample_session("unavailable", stage="ready")
    unavailable["repoFullName"] = None
    archived = _sample_session("archived", stage="building")
    archived.update(repoFullName="alpha/project", archived=True)
    removed = _sample_session("removed", stage="merged")
    removed.update(repoFullName="alpha/project", removed=True)

    dump = _dump([zeta, closed, unavailable, archived, removed])
    tasks = typ.cast("list[dict[str, object]]", dump["tasks"])
    assert [task["taskId"] for task in tasks] == [
        "closed",
        "unavailable",
        "zeta",
        "archived",
        "removed",
    ], "Visibility, repository and stage must determine exact task order."
    board = typ.cast("dict[str, object]", dump["board"])
    exceptions = typ.cast("dict[str, list[str]]", board["exceptions"])
    assert exceptions["closed"] == ["closed"], (
        "The closed visible task must appear only in the closed exception group."
    )


def test_fully_removed_family_is_hidden_and_failed_turn_counts_once() -> None:
    """Removed members remain inspectable but cannot occupy the visible board."""
    root = _sample_session("root", state="idle")
    root["removed"] = True
    child = _sample_session("child", parent_id="root")
    child["removed"] = True
    failure = _sample_session("failure", state="idle")
    failure["latestTurn"] = {"userTurnId": "u1", "state": "failed"}

    dump = _dump([root, child, failure])
    tasks = typ.cast("list[dict[str, object]]", dump["tasks"])
    removed = next(task for task in tasks if task["taskId"] == "root")
    assert removed["removed"] is True, "A fully removed family must be marked removed."
    assert removed["isVisibleByDefault"] is False, (
        "A removed family must not be visible by default."
    )
    board = typ.cast("dict[str, object]", dump["board"])
    placed = [
        task_id
        for repository in typ.cast("list[dict[str, object]]", board["repositories"])
        for ids in typ.cast("dict[str, list[str]]", repository["stages"]).values()
        for task_id in ids
    ]
    exceptions = typ.cast("dict[str, list[str]]", board["exceptions"])
    placed.extend(task_id for ids in exceptions.values() for task_id in ids)
    assert placed == ["failure"], "Only the visible failed task may occupy the board."
    summary = typ.cast("dict[str, object]", dump["summary"])
    assert summary["failedLastTurn"] == 1, (
        "Only the visible failed latest turn must contribute to the failure count."
    )


def test_demo_session_without_recency_flag_is_current_and_has_no_lody_url() -> None:
    """Demo records count as current recency and never emit an external Lody URL."""
    demo = _sample_session("demo-1", state="idle")
    demo["source"] = "demo"
    demo.pop("recencyChecked", None)

    assert has_current_recency(demo) is True, (
        "Demo sessions must be treated as having current recency."
    )
    task = _only_task(_dump([demo]))
    assert task["recencyIncomplete"] is False, (
        "Demo task recency must be settled even when recencyChecked is absent."
    )
    assert task["lodyUrl"] is None, "Demo tasks must not expose a Lody URL."


@pytest.mark.parametrize("workspace_slug", ["ws-1", "UpperCase", "bad slug!"])
def test_invalid_or_matching_workspace_slug_uses_native_lody_url(
    workspace_slug: str,
) -> None:
    """An invalid or ID-matching slug falls back to the native lody:// URL."""
    snapshot: dict[str, object] = {
        "workspaceId": "ws-1",
        "cursor": 1,
        "collector": {"state": "connected"},
        "sessions": [_sample_session("s1")],
    }
    dump = build_dashboard_dump(
        snapshot,
        {},
        generated_at="2026-12-09T15:00:00Z",
        workspace_slug=workspace_slug,
    )
    task = _only_task(dump)
    assert task["lodyUrl"] == "lody://session/s1?workspace=ws-1", (
        "Invalid or ID-matching slugs must emit the native lody:// URL."
    )


def _checked_session(
    session_id: str,
    *,
    created_at: str,
    latest_history_at: str | None,
    parent_id: str | None = None,
) -> dict[str, object]:
    """Build an idle session with checked recency and explicit timestamps.

    Returns
    -------
    dict[str, object]
        Session dictionary ready for dashboard export decision checks.
    """
    session = _sample_session(session_id, state="idle", parent_id=parent_id)
    session.update(
        createdAt=created_at,
        latestHistoryAt=latest_history_at,
        recencyChecked=True,
    )
    return session


@dc.dataclass(frozen=True, slots=True)
class _ActivityCase:
    """Two-member family input and expected winning session ID."""

    first_id: str
    first_history: str | None
    first_created: str
    second_id: str
    second_history: str | None
    second_created: str
    expected_id: str
    reason: str


@pytest.mark.parametrize(
    "case",
    [
        _ActivityCase(
            first_id="overlong",
            first_history="2026-12-09T23:00:00." + ("9" * 60) + "Z",
            first_created="2026-12-09T14:00:00Z",
            second_id="valid",
            second_history=None,
            second_created="2026-12-09T12:00:00Z",
            expected_id="overlong",
            reason=(
                "Overlong latestHistoryAt must fall back to createdAt rather "
                "than being treated as unknown."
            ),
        ),
        _ActivityCase(
            first_id="b-session",
            first_history="2026-12-09T15:00:00Z",
            first_created="2026-12-09T12:00:00Z",
            second_id="a-session",
            second_history="2026-12-09T15:00:00Z",
            second_created="2026-12-09T12:00:00Z",
            expected_id="a-session",
            reason=(
                "Equal history and creation timestamps must select the lower "
                "session ID."
            ),
        ),
    ],
    ids=["overlong-history", "tied-timestamps"],
)
def test_activity_selection_handles_overlong_history_and_id_ties(
    case: _ActivityCase,
) -> None:
    """Overlong history is ignored and tied timestamps break ties by session ID."""
    first = _checked_session(
        case.first_id,
        created_at=case.first_created,
        latest_history_at=case.first_history,
    )
    second = _checked_session(
        case.second_id,
        created_at=case.second_created,
        latest_history_at=case.second_history,
        parent_id=case.first_id,
    )
    assert _only_task(_dump([first, second]))["activitySessionId"] == (
        case.expected_id
    ), case.reason


@pytest.mark.parametrize("flag", [1, "true"])
def test_truthy_non_bool_recency_checked_is_not_current(flag: object) -> None:
    """Only literal True marks a session's recency check as current."""
    session = _sample_session("s1", state="idle")
    session["recencyChecked"] = flag
    assert has_current_recency(session) is False, (
        "Truthy non-boolean recencyChecked values must not count as current."
    )


def test_active_turns_revision_is_order_independent_and_tracks_state() -> None:
    """The activeTurnsRevision digest is order-independent and tracks hidden turns."""
    turns = [{"userTurnId": f"u{idx:03d}", "state": "running"} for idx in range(101)]
    reordered_turns = list(reversed(turns))
    changed_turns = [
        *turns[:100],
        {"userTurnId": turns[100]["userTurnId"], "state": "failed"},
    ]
    first = _sample_session("s1", state="running")
    first["activeTurns"] = turns
    reordered = _sample_session("s1", state="running")
    reordered["activeTurns"] = reordered_turns
    changed = _sample_session("s1", state="running")
    changed["activeTurns"] = changed_turns

    expected = public_session(first)["activeTurnsRevision"]
    first_task = _only_task(_dump([first]))
    reordered_task = _only_task(_dump([reordered]))
    changed_task = _only_task(_dump([changed]))

    assert first_task["activeTurnsTruncated"] is True, (
        "More than 100 active turns must set activeTurnsTruncated."
    )
    assert first_task["activeTurnsRevision"] == expected, (
        "Exported activeTurnsRevision must match the derived full-set revision."
    )
    assert reordered_task["activeTurnsRevision"] == expected, (
        "Reordering all 101 activeTurns must not change activeTurnsRevision."
    )
    assert changed_task["activeTurnsRevision"] != expected, (
        "Changing a turn beyond the 100-turn preview must change activeTurnsRevision."
    )
