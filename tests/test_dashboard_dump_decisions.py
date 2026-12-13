"""Pin family selection, task order and visibility in the read-only export."""

import typing as typ

from test_dashboard_dump import _sample_session
from test_dashboard_dump_review import _dump, _only_task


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
