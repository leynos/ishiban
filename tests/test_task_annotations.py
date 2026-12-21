"""Verify persistent task annotations sidecar, HTTP API, SSE broadcast, and bounds."""

import asyncio
import json
import typing as typ

import hypothesis
import pytest
from board_replay_support import replay_events
from falcon import asgi, testing
from hypothesis import strategies as st
from task_annotation_support import journal_url

from ishiban.api import create_app
from ishiban.domain import CatalogueEntry
from ishiban.storage import Store
from ishiban.storage.annotations import TaskAnnotationsStore
from ishiban.task_annotation_policy import (
    MAX_NOTE_CHARS,
    TaskAnnotationCapacityError,
    TaskAnnotationEdit,
    validate_task_annotation,
)
from ishiban.task_annotations_api import (
    MAX_ANNOTATION_REQUEST_BYTES,
    AnnotationStream,
)

if typ.TYPE_CHECKING:
    import pathlib


async def _seed_session(store: Store, session_id: str) -> None:
    """Commit one catalogue session so task annotation endpoints recognize it."""
    generation = await store.begin_generation()
    entry = CatalogueEntry(
        session_id=session_id,
        machine_id="machine-1",
        title="Observed task",
        archived=False,
        repo_full_name="leynos/ishiban",
        branch_name="feat/annotations",
        pull_requests=[],
        stage="planning",
        stage_reason="No associated PR",
    )
    await store.catalogue(entry, generation)


async def _seed_and_check_initial_annotations(url: str) -> None:
    """Save initial blocked and prioritized records and assert normalized fields."""
    first = TaskAnnotationsStore(url, "ws-1")
    await first.initialize()
    try:
        saved = (
            await first.save(
                "task-1",
                TaskAnnotationEdit(status="blocked", note="  Waiting on review  "),
            )
        )[0]
        prioritized = (
            await first.save(
                "task-2", TaskAnnotationEdit(status="prioritized", note="")
            )
        )[0]
        assert saved is not None, (
            "Non-empty status and note must return a saved record."
        )
        assert prioritized is not None, (
            "Prioritized status without note must return a saved record."
        )
        assert saved["status"] == "blocked", (
            "Saved status must match the validated enum."
        )
        assert prioritized["status"] == "prioritized", (
            "Saved prioritized status must match the validated enum."
        )
        assert saved["note"] == "Waiting on review", "Saved note must be trimmed."
        assert isinstance(saved["updatedAt"], str), (
            "Saved record must include updatedAt."
        )
    finally:
        await first.close()


async def _verify_reopened_annotations_and_clears(url: str) -> None:
    """Reopen the sidecar, assert isolation, and verify clearing deletes rows."""
    second = TaskAnnotationsStore(url, "ws-1")
    other_workspace = TaskAnnotationsStore(url, "ws-2")
    await asyncio.gather(second.initialize(), other_workspace.initialize())
    try:
        listed = await second.list_all()
        assert sorted(listed) == ["task-1", "task-2"], (
            "Reopened store must recover persisted task IDs."
        )
        assert listed["task-2"]["status"] == "prioritized", (
            "Reopened store must retain Prioritized status."
        )
        assert listed["task-1"]["status"] == "blocked", "Reopened status must match."
        assert listed["task-1"]["note"] == "Waiting on review", (
            "Reopened note must match."
        )
        assert await other_workspace.list_all() == {}, (
            "Annotations must remain isolated by workspace identifier."
        )
        cleared = (
            await second.save("task-1", TaskAnnotationEdit(status=None, note="   "))
        )[0]
        assert cleared is None, "Clearing status and note must return None."
        assert list(await second.list_all()) == ["task-2"], (
            "Clearing one annotation must preserve other tasks."
        )
        cleared = (
            await second.save("task-2", TaskAnnotationEdit(status=None, note=""))
        )[0]
        assert cleared is None, (
            "Clearing prioritized status with empty note must return None."
        )
        assert await second.list_all() == {}, "Cleared annotation rows must be deleted."
    finally:
        await asyncio.gather(second.close(), other_workspace.close())


@pytest.mark.asyncio
async def test_annotations_persist_across_reopen_and_delete_when_cleared(
    tmp_path: pathlib.Path,
) -> None:
    """Saved status and notes survive reopen in the sidecar and delete on clear."""
    url = journal_url(tmp_path / "observatory.sqlite3")
    await _seed_and_check_initial_annotations(url)
    sidecar = tmp_path / "observatory.sqlite3.annotations.sqlite3"
    assert sidecar.is_file(), (
        "Annotations must persist in a dedicated sibling SQLite file."
    )
    await _verify_reopened_annotations_and_clears(url)


@pytest.mark.asyncio
async def test_annotations_store_enforces_workspace_capacity(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """New rows beyond the workspace cap fail while updates and deletes succeed."""
    monkeypatch.setattr(
        "ishiban.task_annotation_policy.MAX_ANNOTATIONS_PER_WORKSPACE", 2
    )
    store = TaskAnnotationsStore(journal_url(tmp_path / "cap.sqlite3"), "ws-cap")
    await store.initialize()
    try:
        await store.save("t1", TaskAnnotationEdit(status="blocked", note=""))
        await store.save("t2", TaskAnnotationEdit(status=None, note="Second note"))
        with pytest.raises(TaskAnnotationCapacityError):
            await store.save(
                "t3", TaskAnnotationEdit(status="blocked", note="Over capacity")
            )
        updated, _ = await store.save(
            "t1", TaskAnnotationEdit(status="blocked", note="Updated existing")
        )
        assert updated is not None, "Updating an existing row at capacity must succeed."
        assert updated["note"] == "Updated existing", "Updated note must persist."
        cleared, _ = await store.save("t2", TaskAnnotationEdit(status=None, note=""))
        assert cleared is None, "Clearing an existing row must free capacity."
        created, _ = await store.save(
            "t3", TaskAnnotationEdit(status="blocked", note="Now fits")
        )
        assert created is not None, "Inserting after clearing must succeed."
    finally:
        await store.close()


async def _seeded_app(
    tmp_path: pathlib.Path, filename: str, workspace_id: str
) -> asgi.App:
    """Initialize a store with one seeded task and return its ASGI app.

    Returns
    -------
    falcon.asgi.App
        Application bound to the seeded temporary workspace store.
    """
    store = Store(journal_url(tmp_path / filename), workspace_id)
    await store.initialize()
    await _seed_session(store, "root-1")
    return create_app(store)


async def _put_annotation(
    conductor: testing.ASGIConductor, payload: dict[str, object]
) -> testing.Result:
    """Send one JSON PUT /api/v1/task-annotations request through the ASGI app.

    Returns
    -------
    falcon.testing.Result
        Simulated ASGI HTTP response.
    """
    return await conductor.simulate_put(
        "/api/v1/task-annotations",
        headers={"content-type": "application/json"},
        body=json.dumps(payload),
    )


@pytest.mark.asyncio
async def test_annotations_api_persists_without_advancing_journal_cursor(
    tmp_path: pathlib.Path,
) -> None:
    """PUT /api/v1/task-annotations updates snapshots without mutating the journal."""
    app = await _seeded_app(tmp_path, "journal.sqlite3", "ws-api")
    async with testing.ASGIConductor(app) as conductor:
        before = (await conductor.simulate_get("/api/v1/snapshot")).json
        baseline_cursor = before["cursor"]
        assert before["taskAnnotations"] == {}, (
            "Fresh workspace starts with no annotations."
        )

        put_resp = await _put_annotation(
            conductor,
            {
                "taskId": "root-1",
                "status": "blocked",
                "note": "Waiting for dependency PR",
            },
        )
        assert put_resp.status_code == 200, (
            "Valid annotation save must return HTTP 200."
        )
        assert put_resp.json["annotation"]["status"] == "blocked", (
            "Response must echo persisted status."
        )
        assert put_resp.json["annotation"]["note"] == "Waiting for dependency PR", (
            "Response must echo persisted note."
        )

        after = (await conductor.simulate_get("/api/v1/snapshot")).json
        assert after["cursor"] == baseline_cursor, (
            "Saving a task annotation must not advance the observation journal cursor."
        )
        assert after["taskAnnotations"]["root-1"]["status"] == "blocked", (
            "Snapshot must include persisted task annotations."
        )

        listed = await conductor.simulate_get("/api/v1/task-annotations")
        assert listed.status_code == 200, "GET /api/v1/task-annotations must succeed."
        assert listed.json["annotations"]["root-1"]["note"] == (
            "Waiting for dependency PR"
        ), "GET route must return persisted annotations."

        cleared = await _put_annotation(
            conductor, {"taskId": "root-1", "status": None, "note": ""}
        )
        assert cleared.status_code == 200, (
            "Clearing an annotation must return HTTP 200."
        )
        assert cleared.json["annotation"] is None, "Cleared response must return null."
        final_snap = (await conductor.simulate_get("/api/v1/snapshot")).json
        assert final_snap["taskAnnotations"] == {}, (
            "Cleared annotation must disappear from snapshot."
        )
        assert final_snap["cursor"] == baseline_cursor, (
            "Clearing an annotation must not advance the observation journal cursor."
        )


@pytest.mark.asyncio
async def test_annotations_api_rejects_invalid_requests(
    tmp_path: pathlib.Path,
) -> None:
    """Validation rejects non-JSON, oversized bodies, unknown statuses, and IDs."""
    app = await _seeded_app(tmp_path, "invalid.sqlite3", "ws-invalid")
    async with testing.ASGIConductor(app) as conductor:
        non_json = await conductor.simulate_put(
            "/api/v1/task-annotations",
            headers={"content-type": "text/plain"},
            body="{}",
        )
        assert non_json.status_code == 415, "Non-JSON payloads must return HTTP 415."

        oversized = await conductor.simulate_put(
            "/api/v1/task-annotations",
            headers={"content-type": "application/json"},
            body="x" * (MAX_ANNOTATION_REQUEST_BYTES + 1),
        )
        assert oversized.status_code == 413, "Bodies above 16 KiB must return HTTP 413."

        bad_status = await _put_annotation(
            conductor, {"taskId": "root-1", "status": "urgent", "note": ""}
        )
        assert bad_status.status_code == 400, (
            "Unsupported status enum values must return HTTP 400."
        )

        extra_field = await _put_annotation(
            conductor, {"taskId": "root-1", "status": None, "extra": True}
        )
        assert extra_field.status_code == 400, (
            "Unknown JSON fields must return HTTP 400."
        )

        long_note = await _put_annotation(
            conductor,
            {"taskId": "root-1", "status": None, "note": "a" * (MAX_NOTE_CHARS + 1)},
        )
        assert long_note.status_code == 400, (
            "Notes over 4,096 chars must return HTTP 400."
        )

        unknown_task = await _put_annotation(
            conductor, {"taskId": "missing-task", "status": "blocked", "note": ""}
        )
        assert unknown_task.status_code == 404, "Unknown task IDs must return HTTP 404."


@pytest.mark.asyncio
async def test_annotations_broadcast_over_sse_without_event_id(
    tmp_path: pathlib.Path,
) -> None:
    """Annotation saves stream live SSE events without modifying Last-Event-ID."""
    store = Store(journal_url(tmp_path / "sse.sqlite3"), "ws-sse")
    await store.initialize()
    await _seed_session(store, "root-1")
    annotations = AnnotationStream()
    broadcaster = annotations.broadcaster
    cursor = await store.current_cursor()
    stream = replay_events(store, annotations).tail(cursor)
    try:
        assert (await asyncio.wait_for(anext(stream), timeout=2.0)).event == (
            "annotation_baseline"
        ), "Subscriptions must first establish a quiet sidecar baseline."
        saved, revision = await store.annotations.save(
            "root-1",
            TaskAnnotationEdit(status="blocked", note="Live tab sync"),
        )
        assert saved is not None, "The saved note must return its public record."
        broadcaster.publish_committed(
            workspace_id=store.workspace_id,
            task_id="root-1",
            annotation=saved,
            revision=revision,
        )
        event = await asyncio.wait_for(anext(stream), timeout=2.0)
    finally:
        await stream.aclose()
        await store.close()

    assert event.event == "annotation", (
        "Broadcast must use the annotation SSE category."
    )
    assert event.event_id is None, (
        "Annotation SSE events must omit event_id so the journal cursor stays intact."
    )
    assert isinstance(event.json, dict), "Annotation SSE payload must be JSON."
    payload = typ.cast("dict[str, object]", event.json)
    assert payload["taskId"] == "root-1", "SSE payload must name the annotated task."
    assert payload["revision"] == revision, (
        "SSE payload must carry the revision committed with the save."
    )
    annotation = typ.cast("dict[str, object]", payload["annotation"])
    assert annotation["status"] == "blocked", "SSE payload must carry updated status."
    assert annotation["note"] == "Live tab sync", "SSE payload must carry updated note."


@hypothesis.given(
    status=st.sampled_from([None, "blocked", "prioritized"]),
    note=st.text(
        alphabet=st.characters(blacklist_characters="\0"),
        max_size=200,
    ),
)
def test_validate_task_annotation_normalizes_valid_inputs(
    status: str | None, note: str
) -> None:
    """All valid status/note inputs normalize without NULs or surrounding whitespace."""
    task_id, normalized_status, normalized_note = validate_task_annotation(
        "task-root", status=status, note=note
    )
    assert task_id == "task-root", "Task ID must remain exact and unnormalized."
    assert normalized_status == status, "Valid status must be preserved."
    assert normalized_note == note.strip(), "Valid note must be trimmed."
