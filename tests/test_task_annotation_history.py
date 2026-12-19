"""Check annotation history, injected time, and redacted capacity signals."""

import logging
import pathlib
import tempfile

import hypothesis
import pytest
from falcon import asgi, testing
from hypothesis import strategies as st
from task_annotation_support import journal_url, publish_annotation
from test_task_annotations import _put_annotation, _seed_session

from ishiban.annotation_sse import (
    MAX_SUBSCRIBER_QUEUE,
    AnnotationBroadcaster,
    TaskAnnotationDiagnostics,
)
from ishiban.storage import Store
from ishiban.storage.annotations import TaskAnnotationsStore
from ishiban.task_annotation_policy import TaskAnnotationEdit
from ishiban.task_annotations_api import AnnotationStream, TaskAnnotationsResource
from ishiban.task_annotations_app import TaskAnnotationCoordinator


async def _apply_edit(
    store: TaskAnnotationsStore,
    kind: str,
    value: str,
    current: tuple[str | None, str],
) -> tuple[str | None, str]:
    """Apply one generated field edit and check the resulting row.

    Returns
    -------
    tuple[str | None, str]
        Status and note after the field-specific edit.
    """
    status, note = current
    match kind:
        case "status":
            status = value or None
            saved, _ = await store.save("task-1", TaskAnnotationEdit(status=status))
        case "note":
            note = value
            saved, _ = await store.save("task-1", TaskAnnotationEdit(note=note))
        case _:
            status, note = None, ""
            saved, _ = await store.save(
                "task-1", TaskAnnotationEdit(status=None, note="")
            )
    assert (saved is None) == (status is None and not note), (
        "Only an empty status and note may remove the row."
    )
    if saved is not None:
        assert (saved["status"], saved["note"]) == (status, note), (
            "A partial edit must retain its sibling field."
        )
    return status, note


async def _assert_reopened_history(
    url: str, status: str | None, note: str, revision: int
) -> None:
    """Compare reopened rows and revision with the generated history model."""
    reopened = TaskAnnotationsStore(url, "history")
    await reopened.initialize()
    try:
        rows, persisted_revision = await reopened.read_snapshot()
        assert persisted_revision == revision, (
            "Every save or clear must retain its durable revision."
        )
        assert ("task-1" in rows) == (status is not None or bool(note)), (
            "Reopen must recover the last generated annotation state."
        )
        if "task-1" in rows:
            assert (rows["task-1"]["status"], rows["task-1"]["note"]) == (
                status,
                note,
            ), "Reopened fields must match the final generated edit."
    finally:
        await reopened.close()


async def _exercise_history(url: str, operations: list[tuple[str, str]]) -> None:
    """Save a generated sequence, then reopen its isolated sidecar."""
    store = TaskAnnotationsStore(url, "history")
    await store.initialize()
    current: tuple[str | None, str] = ("blocked", "Initial note")
    try:
        await store.save(
            "task-1",
            TaskAnnotationEdit(status=current[0], note=current[1]),
        )
        for kind, value in operations:
            current = await _apply_edit(store, kind, value, current)
    finally:
        await store.close()
    status, note = current
    await _assert_reopened_history(url, status, note, len(operations) + 1)


@pytest.mark.asyncio
@hypothesis.settings(max_examples=24, deadline=None)
@hypothesis.given(
    operations=st.lists(
        st.tuples(
            st.sampled_from(["status", "note", "clear"]),
            st.sampled_from(["blocked", "prioritized", ""]),
        ),
        min_size=1,
        max_size=12,
    )
)
async def test_generated_partial_edits_and_clears_survive_reopen(
    operations: list[tuple[str, str]],
) -> None:
    """A durable row follows field-specific edits and clear in any short history."""
    with tempfile.TemporaryDirectory() as directory:
        await _exercise_history(
            journal_url(pathlib.Path(directory) / "history.sqlite3"), operations
        )


@pytest.mark.asyncio
async def test_store_clock_stamps_annotations_deterministically(
    tmp_path: pathlib.Path,
) -> None:
    """The existing Store wall clock controls task annotation timestamps."""
    store = Store(
        journal_url(tmp_path / "clock.sqlite3"), "clock", wall_clock=lambda: 0.0
    )
    await store.initialize()
    try:
        saved, revision = await store.annotations.save(
            "task-1", TaskAnnotationEdit(note="Clocked")
        )
        assert saved is not None, "A nonempty note must produce a row."
        assert revision == 1, "The save transaction must return its committed clock."
        assert saved["updatedAt"] == "1970-01-01T00:00:00Z", (
            "Annotation timestamps must use the injected Store wall clock."
        )
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_capacity_warning_has_fixed_fields_without_note_text(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One full workspace reports its limit without disclosing task text."""
    monkeypatch.setattr(
        "ishiban.task_annotation_policy.MAX_ANNOTATIONS_PER_WORKSPACE", 1
    )
    store = Store(journal_url(tmp_path / "capacity.sqlite3"), "capacity")
    await store.initialize()
    diagnostics = TaskAnnotationDiagnostics()
    annotations = AnnotationStream(
        AnnotationBroadcaster(diagnostics), TaskAnnotationCoordinator()
    )
    app = asgi.App()
    app.add_route(
        "/api/v1/task-annotations",
        TaskAnnotationsResource(store, annotations),
    )
    before_counts = diagnostics.snapshot()
    try:
        await _seed_session(store, "task-1")
        await _seed_session(store, "task-2")
        async with testing.ASGIConductor(app) as conductor:
            await _put_annotation(
                conductor, {"taskId": "task-1", "note": "Secret note"}
            )
            with caplog.at_level(logging.WARNING):
                rejected = await _put_annotation(
                    conductor, {"taskId": "task-2", "note": "Private overflow text"}
                )
        assert rejected.status_code == 409, "The full workspace must reject a new row."
        records = [
            record
            for record in caplog.records
            if "task_annotation_capacity_rejected" in record.getMessage()
        ]
        assert len(records) == 1, "One capacity rejection must emit one warning."
        assert records[0].levelno == logging.WARNING, (
            "Capacity rejection must log at WARNING."
        )
        assert "workspace_id=capacity" in records[0].getMessage(), (
            "A capacity rejection must be diagnosable by workspace."
        )
        assert "Private overflow text" not in caplog.text, (
            "Capacity diagnostics must never include user notes."
        )
        assert "task-2" not in caplog.text, (
            "Capacity diagnostics must never include task identifiers."
        )
        assert (
            diagnostics.snapshot()["task_annotation_api.capacity_rejected"]
            == before_counts["task_annotation_api.capacity_rejected"] + 1
        ), "A capacity rejection must increment the bounded outcome counter."
    finally:
        await store.close()


def test_overflow_warning_aggregates_without_annotation_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One saturated broadcast emits one bounded, redacted warning."""
    diagnostics = TaskAnnotationDiagnostics()
    broadcaster = AnnotationBroadcaster(diagnostics)
    before_counts = diagnostics.snapshot()
    first = broadcaster.register()
    second = broadcaster.register()
    for _ in range(MAX_SUBSCRIBER_QUEUE):
        publish_annotation(broadcaster, note="Private note")
    with caplog.at_level(logging.WARNING):
        publish_annotation(broadcaster, note="Secret overflow")
    warnings = [
        record
        for record in caplog.records
        if "task_annotation_broadcast_overflow" in record.getMessage()
    ]
    assert len(warnings) == 1, (
        "One broadcast must aggregate all overflowing subscribers."
    )
    assert "overflowed=2" in warnings[0].getMessage(), (
        "The warning must count both full subscriber queues."
    )
    assert "Secret overflow" not in caplog.text, (
        "Warnings must not contain annotation text."
    )
    assert (
        diagnostics.snapshot()["task_annotation_api.broadcast_overflow_reset"]
        == before_counts["task_annotation_api.broadcast_overflow_reset"] + 1
    ), "An overflow reset must increment the bounded outcome counter."
    broadcaster.unregister(first)
    broadcaster.unregister(second)


def test_annotation_diagnostics_recorders_are_isolated() -> None:
    """Each annotation diagnostics instance owns independent counters."""
    first = TaskAnnotationDiagnostics()
    second = TaskAnnotationDiagnostics()
    first.record_capacity_rejected()
    first.record_broadcast_overflow_reset()
    assert first.snapshot() == {
        "task_annotation_api.capacity_rejected": 1,
        "task_annotation_api.broadcast_overflow_reset": 1,
    }, "The first recorder must count only its own outcomes."
    assert second.snapshot() == {
        "task_annotation_api.capacity_rejected": 0,
        "task_annotation_api.broadcast_overflow_reset": 0,
    }, "An independent recorder must start and remain at zero."
