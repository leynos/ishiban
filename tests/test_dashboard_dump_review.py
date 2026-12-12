"""Regression contracts for dashboard export parity with the live board."""

import typing as typ

import pytest
from test_dashboard_dump import _sample_session

from ishiban.dashboard_dump import build_dashboard_dump


def _dump(sessions: list[dict[str, object]]) -> dict[str, object]:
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
        {},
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
