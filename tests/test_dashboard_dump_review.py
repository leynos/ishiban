"""Regression contracts for dashboard export parity with the live board."""

import typing as typ

import pytest
from test_dashboard_dump import _sample_session

from ishiban.dashboard_dump import build_dashboard_dump


def _dump(
    sessions: list[dict[str, object]],
    annotations: dict[str, dict[str, object]] | None = None,
) -> dict[str, object]:
    """Build a deterministic read-only dashboard from public session facts.

    Returns
    -------
    dict[str, object]
        The complete dashboard response for the supplied sessions.
    """
    return build_dashboard_dump(
        {
            "workspaceId": "ws-review",
            "cursor": 3,
            "collector": {"state": "following", "generation": 1},
            "sessions": sessions,
        },
        annotations or {},
        workspace_slug="leynos",
        generated_at="2026-12-09T21:00:00Z",
    )


def _only_task(dump: dict[str, object]) -> dict[str, object]:
    """Return the task from a single-family dashboard fixture.

    Returns
    -------
    dict[str, object]
        The only exported task record.
    """
    tasks = typ.cast("list[dict[str, object]]", dump["tasks"])
    assert len(tasks) == 1, "The fixture must export one logical family."
    return tasks[0]


def _annotation(status: str, note: str, updated_at: str) -> dict[str, object]:
    """Build one typed annotation for family-selection regressions.

    Returns
    -------
    dict[str, object]
        A saved status and note with its deterministic update time.
    """
    return {"status": status, "note": note, "updatedAt": updated_at}


def test_activity_tab_breaks_equal_history_ties_by_newer_creation() -> None:
    """The exported activity tab must match the board's creation-time tie rule."""
    root = _sample_session("a-root", state="idle")
    child = _sample_session("b-child", state="running", parent_id="a-root")
    root["createdAt"] = "2026-12-09T10:00:00Z"
    child["createdAt"] = "2026-12-09T11:00:00Z"
    for member in (root, child):
        member["latestHistoryAt"] = "2026-12-09T12:00:00Z"
        member["recencyChecked"] = True

    task = _only_task(_dump([root, child]))

    assert task["activitySessionId"] == "b-child", (
        "Equal history timestamps must choose the newer-created child tab."
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("primaryPrUrl", "https://github.com/leynos/ishiban/pull/94"),
        ("activitySource", "lazy"),
    ],
)
def test_dashboard_task_keeps_primary_identity_and_runtime_provenance(
    field: str, value: str
) -> None:
    """Agents need the same PR identity and evidence provenance as the board."""
    session = _sample_session("a-root")
    session[field] = value

    task = _only_task(_dump([session]))

    assert task[field] == value, (
        "The full task record must retain the selected source field."
    )


def test_bounded_active_turn_preview_exposes_its_revision_and_truncation() -> None:
    """A bounded turn preview must advertise the omitted members and revision."""
    session = _sample_session("a-root")
    session["activeTurns"] = [
        {"userTurnId": f"turn-{index:03d}", "state": "running"} for index in range(101)
    ]

    task = _only_task(_dump([session]))

    assert task["activeTurnCount"] == 101, "The full turn count must be retained."
    assert task["activeTurnsTruncated"] is True, (
        "Agents must know that the 100-turn preview omitted a member."
    )
    assert isinstance(task["activeTurnsRevision"], str), (
        "The preview must include the stable full-set revision."
    )


def test_parent_arrival_keeps_former_root_annotation_in_export() -> None:
    """A task note follows the member when its canonical parent appears."""
    child = _sample_session("child", parent_id="root")
    root = _sample_session("root", state="idle")
    note = _annotation("blocked", "Waiting for review", "2026-12-09T12:00:00Z")
    annotations = {"child": note}

    before = _dump([child], annotations)
    after = _dump([child, root], annotations)
    task = _only_task(after)
    summary = typ.cast("dict[str, object]", after["summary"])
    by_status = typ.cast("dict[str, int]", summary["byTaskStatus"])

    assert _only_task(before)["annotation"] == note, "The child starts as its own task."
    assert task["taskId"] == "root", "The arriving parent becomes the family root."
    assert task["annotation"] == note, "The former root's note must remain visible."
    assert summary["withNotes"] == 1, "The retained note must count once."
    assert by_status["blocked"] == 1, "The retained status must count once."
    assert after["annotations"] == annotations, "The raw annotation map stays intact."


def test_parent_annotation_wins_when_former_member_also_has_one() -> None:
    """The current root wins a collision while both raw records remain exported."""
    child = _sample_session("child", parent_id="root")
    root = _sample_session("root", state="idle")
    child_note = _annotation("blocked", "Old note", "2026-12-09T12:00:00Z")
    root_note = _annotation("prioritized", "Current note", "2026-12-09T13:00:00Z")
    annotations = {"child": child_note, "root": root_note}

    dump = _dump([child, root], annotations)
    summary = typ.cast("dict[str, object]", dump["summary"])
    by_status = typ.cast("dict[str, int]", summary["byTaskStatus"])

    assert _only_task(dump)["annotation"] == root_note, (
        "The current root annotation takes precedence."
    )
    assert by_status["prioritized"] == 1, "Only the visible root status counts."
    assert by_status["blocked"] == 0, "The superseded status must not count twice."
    assert summary["withNotes"] == 1, "The family has one selected note."
    assert dump["annotations"] == annotations, "Both durable records stay available."
