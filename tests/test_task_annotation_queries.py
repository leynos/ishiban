"""Check task-annotation queries and SSE baseline setup remain read-only."""

import asyncio
import sqlite3
import typing as typ
from unittest import mock

import pytest
from board_replay_support import replay_events
from falcon import testing
from task_annotation_support import journal_url
from test_task_annotations import _seed_session, _seeded_app

from ishiban.storage import Store
from ishiban.storage.annotations import TaskAnnotationsStore
from ishiban.task_annotation_policy import TaskAnnotationEdit
from ishiban.task_annotations_api import AnnotationStream

if typ.TYPE_CHECKING:
    import pathlib

    from syrupy.assertion import SnapshotAssertion


def _raw_sidecar_state(
    path: pathlib.Path,
) -> tuple[list[tuple[object, ...]], list[tuple[object, ...]]]:
    """Read raw rows and clock so callers can prove queries did not write.

    Returns
    -------
    tuple[list[tuple[object, ...]], list[tuple[object, ...]]]
        Raw annotation rows and workspace clock rows.
    """
    with sqlite3.connect(path) as connection:
        rows = connection.execute(
            "SELECT workspace_id, task_id, status, note, updated_at, revision "
            "FROM task_annotations ORDER BY workspace_id, task_id"
        ).fetchall()
        clock = connection.execute(
            "SELECT workspace_id, revision FROM annotation_clock ORDER BY workspace_id"
        ).fetchall()
    return rows, clock


def _raw_journal_event_count(path: pathlib.Path) -> int:
    """Count durable journal rows without relying on the Store cursor.

    Returns
    -------
    int
        Number of committed source-event journal rows.
    """
    with sqlite3.connect(path) as connection:
        value = connection.execute("SELECT count(*) FROM source_events").fetchone()
    return int(value[0]) if value else 0


@pytest.mark.asyncio
async def test_annotation_queries_leave_rows_and_clock_unchanged(
    tmp_path: pathlib.Path,
    snapshot: SnapshotAssertion,
) -> None:
    """read_snapshot, list_all and current_revision never mutate the sidecar."""
    journal = tmp_path / "queries.sqlite3"
    sidecar_path = tmp_path / "queries.sqlite3.annotations.sqlite3"
    store = TaskAnnotationsStore(
        journal_url(journal), "ws-queries", wall_clock=lambda: 1_700_000_000.0
    )
    await store.initialize()
    try:
        await store.save(
            "root-1", TaskAnnotationEdit(status="blocked", note="Read only")
        )
        before = _raw_sidecar_state(sidecar_path)
        listed = await store.list_all()
        assert listed == snapshot, (
            "list_all must return the persisted public annotation record."
        )
        assert _raw_sidecar_state(sidecar_path) == before, (
            "list_all must not alter annotation rows or the revision clock."
        )
        assert await store.current_revision() == 1, (
            "current_revision must return the committed revision."
        )
        assert _raw_sidecar_state(sidecar_path) == before, (
            "current_revision must not alter annotation rows or the revision clock."
        )
        rows, revision = await store.read_snapshot()
        assert rows["root-1"]["note"] == "Read only", (
            "read_snapshot must return the saved note."
        )
        assert revision == 1, "read_snapshot must return the committed revision."
        assert _raw_sidecar_state(sidecar_path) == before, (
            "read_snapshot must not alter annotation rows or the revision clock."
        )
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_sse_baseline_setup_performs_no_annotation_save_or_journal_write(
    tmp_path: pathlib.Path,
) -> None:
    """Establishing an SSE annotation baseline only reads the sidecar and journal."""
    journal = tmp_path / "baseline-readonly.sqlite3"
    store = Store(journal_url(journal), "ws-readonly")
    await store.initialize()
    await _seed_session(store, "root-1")
    await store.annotations.save(
        "root-1", TaskAnnotationEdit(status="blocked", note="Baseline note")
    )
    sidecar_path = tmp_path / "baseline-readonly.sqlite3.annotations.sqlite3"
    before_cursor = await store.current_cursor()
    before_events = _raw_journal_event_count(journal)
    before_sidecar = _raw_sidecar_state(sidecar_path)
    annotations = AnnotationStream()
    stream = replay_events(store, annotations).tail(before_cursor)
    try:
        with mock.patch.object(
            store.annotations,
            "save",
            side_effect=AssertionError("baseline setup must not save annotations"),
        ):
            baseline = await asyncio.wait_for(anext(stream), timeout=1.0)
        assert baseline.event == "annotation_baseline", (
            "The first stream event must be the read-only sidecar baseline."
        )
        assert _raw_journal_event_count(journal) == before_events, (
            "Baseline setup must not write observation journal rows."
        )
        assert await store.current_cursor() == before_cursor, (
            "Baseline setup must not advance the journal cursor."
        )
        assert _raw_sidecar_state(sidecar_path) == before_sidecar, (
            "Baseline setup must not mutate annotation rows or the clock."
        )
    finally:
        await stream.aclose()
        await store.close()
    assert not annotations.broadcaster._subscribers, (
        "Closing the baseline stream must unregister its subscriber queue."
    )


@pytest.mark.asyncio
async def test_annotation_get_routes_do_not_write_the_sidecar(
    tmp_path: pathlib.Path,
) -> None:
    """GET snapshot and GET annotations are read-only for rows and clock."""
    app = await _seeded_app(tmp_path, "get.sqlite3", "ws-get")
    sidecar_path = tmp_path / "get.sqlite3.annotations.sqlite3"
    async with testing.ASGIConductor(app) as conductor:
        await conductor.simulate_put(
            "/api/v1/task-annotations",
            headers={"content-type": "application/json"},
            body='{"taskId":"root-1","status":"blocked"}',
        )
        before = _raw_sidecar_state(sidecar_path)
        snapshot_response = await conductor.simulate_get("/api/v1/snapshot")
        assert snapshot_response.status_code == 200, "GET snapshot must succeed."
        annotations_response = await conductor.simulate_get("/api/v1/task-annotations")
        assert annotations_response.status_code == 200, (
            "GET task annotations must succeed."
        )
        assert _raw_sidecar_state(sidecar_path) == before, (
            "Annotation GET routes must not mutate rows or the revision clock."
        )
