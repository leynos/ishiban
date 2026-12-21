"""Regression contracts for dashboard export parity with the live board."""

import typing as typ

import pytest
from test_dashboard_dump import _sample_session

from ishiban.dashboard_dump import build_dashboard_dump
from ishiban.public_projection import public_session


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
            "sessions": [public_session(row) for row in sessions],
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


def _assert_activity_projection(
    dump: dict[str, object],
    expected_id: str,
    expected_activity: str,
    other_activity: str,
) -> None:
    """Check that selected tab identity drives fields, counts, and Lody navigation."""
    task = _only_task(dump)
    summary = typ.cast("dict[str, object]", dump["summary"])
    by_activity = typ.cast("dict[str, int]", summary["byActivity"])
    assert task["activitySessionId"] == expected_id, (
        "The exported activity tab must match browser family ordering."
    )
    assert task["activity"] == expected_activity, (
        "The exported activity field must come from the selected tab."
    )
    assert by_activity[expected_activity] == 1, (
        "The summary must count the selected activity."
    )
    assert by_activity[other_activity] == 0, (
        "The unselected member must not affect summary counts."
    )
    expected_url = "https://lody.ai/leynos/sessions/a-root"
    if expected_id != "a-root":
        expected_url += f"?tab=session%3A{expected_id}"
    assert task["lodyUrl"] == expected_url, (
        "The read-only link must open the selected activity tab."
    )


class TimestampCase(typ.NamedTuple):
    """Family recency inputs and the activity member chosen by the board."""

    root_history: str | None
    child_history: str | None
    root_created: str
    child_created: str
    expected_id: str
    expected_activity: str


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            TimestampCase(
                "2026-12-09T12:00:00Z",
                "2026-12-09T12:00:00Z",
                "2026-12-09T10:00:00Z",
                "2026-12-09T11:00:00Z",
                "b-child",
                "running",
            ),
            id="equal-history-newer-creation",
        ),
        pytest.param(
            TimestampCase(
                "2026-11-10T12:00:00.123456100Z",
                "2026-11-10T12:00:00.123456900Z",
                "2026-11-10T10:00:00Z",
                "2026-11-10T10:00:00Z",
                "b-child",
                "running",
            ),
            id="submicrosecond-history",
        ),
        pytest.param(
            TimestampCase(
                "2026-11-10T12:00:00.1234569Z",
                "2026-11-10T13:00:00.123456900+01:00",
                "2026-11-10T10:00:00.0000001Z",
                "2026-11-10T10:00:00.0000002Z",
                "b-child",
                "running",
            ),
            id="offset-normalization-creation-tie",
        ),
        pytest.param(
            TimestampCase(
                "2026-11-10T12:00:00+00:60",
                "2026-11-10T12:00:00Z",
                "2026-11-10T14:00:00Z",
                "2026-11-10T10:00:00Z",
                "a-root",
                "idle",
            ),
            id="invalid-offset-minute-falls-back-to-creation",
        ),
        pytest.param(
            TimestampCase(
                "2026-11-10T12:00:00+24:00",
                "2026-11-10T12:00:00Z",
                "2026-11-10T14:00:00Z",
                "2026-11-10T10:00:00Z",
                "a-root",
                "idle",
            ),
            id="invalid-offset-hour-falls-back-to-creation",
        ),
        pytest.param(
            TimestampCase(
                None,
                None,
                "2026-11-10T11:00:00Z",
                f"2026-11-10T12:00:00.{'1' * 45}Z",
                "b-child",
                "running",
            ),
            id="long-valid-creation-fraction",
        ),
    ],
)
def test_activity_tab_preserves_exact_timestamp_order(case: TimestampCase) -> None:
    """Exported activity follows exact UTC history and creation ordering."""
    root = _sample_session("a-root", state="idle")
    child = _sample_session("b-child", state="running", parent_id="a-root")
    root.update(
        createdAt=case.root_created,
        latestHistoryAt=case.root_history,
        recencyChecked=True,
    )
    child.update(
        createdAt=case.child_created,
        latestHistoryAt=case.child_history,
        recencyChecked=True,
    )

    dump = _dump([root, child])
    _assert_activity_projection(
        dump,
        case.expected_id,
        case.expected_activity,
        "idle" if case.expected_activity == "running" else "running",
    )


@pytest.mark.parametrize(
    ("child_history_fields", "expected_id", "expected_activity"),
    [
        pytest.param({}, "a-root", "waiting", id="unchecked-legacy-history-absent"),
        pytest.param(
            {"latestHistoryAt": None}, "b-child", "idle", id="explicit-empty-history"
        ),
        pytest.param(
            {"recencyChecked": True}, "b-child", "idle", id="checked-empty-history"
        ),
    ],
)
def test_legacy_absent_history_does_not_displace_known_root(
    child_history_fields: dict[str, object], expected_id: str, expected_activity: str
) -> None:
    """An unchecked legacy omission differs from a verified empty history."""
    root = _sample_session("a-root", state="waiting")
    root.update(
        createdAt="2026-12-09T10:00:00Z",
        latestHistoryAt="2026-12-09T15:00:00Z",
        recencyChecked=True,
    )
    child = _sample_session("b-child", state="idle", parent_id="a-root")
    child.update(createdAt="2026-12-09T16:00:00Z", recencyChecked=False)
    child.update(child_history_fields)

    dump = _dump([root, child])
    _assert_activity_projection(
        dump,
        expected_id,
        expected_activity,
        "idle" if expected_activity == "waiting" else "waiting",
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
