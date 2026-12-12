"""Check field-specific annotation writes and gap-free live subscriptions."""

import asyncio
import typing as typ
from unittest import mock

import pytest
from falcon import testing
from test_task_annotations import (
    _journal_url,
    _put_annotation,
    _seed_session,
    _seeded_app,
)

from ishiban.api import EventsResource
from ishiban.storage import Store
from ishiban.storage.annotations import TaskAnnotationsStore
from ishiban.task_annotations_api import (
    AnnotationBroadcaster,
    TaskAnnotationUpdate,
    _validate_update,
)

if typ.TYPE_CHECKING:
    import pathlib

    from sqlalchemy.ext.asyncio import AsyncConnection


@pytest.mark.asyncio
async def test_status_only_update_preserves_a_note_saved_by_another_view(
    tmp_path: pathlib.Path,
) -> None:
    """A status edit must not send an old note over a newer note commit."""
    app = await _seeded_app(tmp_path, "fields.sqlite3", "ws-fields")
    async with testing.ASGIConductor(app) as conductor:
        await _put_annotation(
            conductor, {"taskId": "root-1", "status": None, "note": "New note"}
        )
        response = await _put_annotation(
            conductor, {"taskId": "root-1", "status": "blocked"}
        )
        assert response.json["annotation"]["note"] == "New note", (
            "A field-specific status save must retain the current stored note."
        )


@pytest.mark.asyncio
async def test_annotation_subscription_begins_with_current_sidecar_baseline(
    tmp_path: pathlib.Path,
) -> None:
    """Each connection must recover edits committed before queue registration."""
    store = Store(_journal_url(tmp_path / "baseline.sqlite3"), "ws-baseline")
    await store.initialize()
    await _seed_session(store, "root-1")
    await store.annotations.save("root-1", status="blocked", note="Saved offline")
    cursor = await store.current_cursor()
    stream = EventsResource(store, AnnotationBroadcaster()).tail(cursor)
    try:
        event = await asyncio.wait_for(anext(stream), timeout=1.0)
        assert event.event == "annotation_baseline", (
            "Every SSE subscription must start with authoritative sidecar state."
        )
        baseline = typ.cast("dict[str, object]", event.json)
        annotations = typ.cast("dict[str, dict[str, object]]", baseline["annotations"])
        assert annotations["root-1"]["note"] == "Saved offline", (
            "The baseline must include a note committed before the connection."
        )
        assert baseline["revision"] == await store.annotations.current_revision(), (
            "The baseline rows and revision must come from the same serialized state."
        )
    finally:
        await stream.aclose()
        await store.close()


@pytest.mark.asyncio
async def test_failed_annotation_baseline_releases_subscriber(
    tmp_path: pathlib.Path,
) -> None:
    """A failed sidecar read must leave no subscriber registered for SSE."""
    store = Store(_journal_url(tmp_path / "failed-baseline.sqlite3"), "ws-baseline")
    await store.initialize()
    broadcaster = AnnotationBroadcaster()
    stream = EventsResource(store, broadcaster).tail(await store.current_cursor())
    try:
        with (
            mock.patch.object(
                store.annotations,
                "read_snapshot",
                side_effect=RuntimeError("baseline read failed"),
            ),
            pytest.raises(RuntimeError, match="baseline read failed"),
        ):
            await anext(stream)
        assert not broadcaster._subscribers, (
            "A failed baseline must not strand the queue in the broadcaster."
        )
    finally:
        await stream.aclose()
        await store.close()


@pytest.mark.asyncio
async def test_annotation_snapshot_keeps_rows_and_clock_in_one_transaction(
    tmp_path: pathlib.Path,
) -> None:
    """A write between the two reads cannot make a mixed GET snapshot."""
    sidecar = TaskAnnotationsStore(_journal_url(tmp_path / "snapshot.sqlite3"), "ws")
    await sidecar.initialize()
    await sidecar.save("root-1", note="Before")
    rows_read = asyncio.Event()
    resume_clock = asyncio.Event()
    original_clock = sidecar._read_clock

    async def delayed_clock(connection: AsyncConnection) -> int:
        """Let a second connection commit after the snapshot reads rows.

        Returns
        -------
        int
            Revision visible within the original read transaction.
        """
        rows_read.set()
        await resume_clock.wait()
        return await original_clock(connection)

    try:
        with mock.patch.object(sidecar, "_read_clock", side_effect=delayed_clock):
            snapshot_task = asyncio.create_task(sidecar.read_snapshot())
            await asyncio.wait_for(rows_read.wait(), timeout=1.0)
            await asyncio.wait_for(sidecar.save("root-1", note="After"), timeout=1.0)
            resume_clock.set()
            rows, revision = await asyncio.wait_for(snapshot_task, timeout=1.0)
        assert rows["root-1"]["note"] == "Before", (
            "The transaction must retain the earlier row after a concurrent save."
        )
        assert revision == 1, (
            "The clock must describe the same row version as the GET snapshot."
        )
    finally:
        resume_clock.set()
        await sidecar.close()


@pytest.mark.asyncio
async def test_clear_revision_survives_sidecar_reopen(tmp_path: pathlib.Path) -> None:
    """A deleted row still advances the durable clock used by reconnects."""
    url = _journal_url(tmp_path / "revision.sqlite3")
    first = TaskAnnotationsStore(url, "ws-revision")
    await first.initialize()
    try:
        assert await first.current_revision() == 0, "A new workspace starts at zero."
        await first.save("root-1", status="blocked", note="Review")
        assert await first.current_revision() == 1, "The save must advance the clock."
        await first.save("root-1", status=None, note="")
        assert await first.current_revision() == 2, "A clear must advance the clock."
    finally:
        await first.close()

    reopened = TaskAnnotationsStore(url, "ws-revision")
    await reopened.initialize()
    try:
        assert await reopened.list_all() == {}, "Cleared records must remain absent."
        assert await reopened.current_revision() == 2, (
            "A reconnect must recover the revision of the clear, not the last row."
        )
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_empty_annotation_update_does_not_advance_clock(
    tmp_path: pathlib.Path,
) -> None:
    """An omitted status and note are rejected before any sidecar write."""
    with pytest.raises(ValueError, match="no edited fields"):
        _validate_update(TaskAnnotationUpdate(task_id="root-1"))

    app = await _seeded_app(tmp_path, "empty-update.sqlite3", "ws-empty")
    async with testing.ASGIConductor(app) as conductor:
        before = (await conductor.simulate_get("/api/v1/snapshot")).json
        rejected = await _put_annotation(conductor, {"taskId": "root-1"})
        after = (await conductor.simulate_get("/api/v1/snapshot")).json
        assert rejected.status_code == 400, "An empty update must fail HTTP validation."
        assert after["taskAnnotationRevision"] == before["taskAnnotationRevision"], (
            "Rejected input must not advance the annotation clock."
        )
