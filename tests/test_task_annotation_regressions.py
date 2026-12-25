"""Check field-specific annotation writes and gap-free live subscriptions."""

import asyncio
import logging
import sqlite3
import subprocess  # ruff: ignore[suspicious-subprocess-import] - isolated interpreter probe for default logging.
import sys
import typing as typ
from unittest import mock

import pytest
from board_replay_support import replay_events
from falcon import testing
from task_annotation_support import journal_url, open_annotation_stream
from test_task_annotations import (
    _put_annotation,
    _seed_session,
    _seeded_app,
)

from ishiban.api import create_app
from ishiban.storage import Store
from ishiban.storage.annotations import TaskAnnotationsStore
from ishiban.task_annotation_policy import TaskAnnotationEdit
from ishiban.task_annotations_api import (
    AnnotationStream,
    TaskAnnotationUpdate,
    _validate_update,
)
from ishiban.task_annotations_app import TaskAnnotationCoordinator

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
    store = Store(journal_url(tmp_path / "baseline.sqlite3"), "ws-baseline")
    await store.initialize()
    await _seed_session(store, "root-1")
    await store.annotations.save(
        "root-1", TaskAnnotationEdit(status="blocked", note="Saved offline")
    )
    cursor = await store.current_cursor()
    stream = replay_events(store, AnnotationStream()).tail(cursor)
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
    store, broadcaster, stream = await open_annotation_stream(
        tmp_path,
        filename="failed-baseline.sqlite3",
        workspace_id="ws-baseline",
    )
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
async def test_task_annotation_coordinator_serializes_shared_scopes() -> None:
    """Coordinator scopes keep baseline registration and commits non-overlapping."""
    coordinator = TaskAnnotationCoordinator()
    first_entered = asyncio.Event()
    release_first = asyncio.Event()
    order: list[str] = []

    async def first_scope() -> None:
        """Hold the first coordinator scope until the test releases it."""
        async with coordinator.commit_scope():
            order.append("first-enter")
            first_entered.set()
            await release_first.wait()
        order.append("first-exit")

    async def second_scope() -> None:
        """Enter a second coordinator scope only after the first exits."""
        async with coordinator.commit_scope():
            order.append("second-enter")

    first = asyncio.create_task(first_scope())
    await asyncio.wait_for(first_entered.wait(), timeout=1.0)
    second = asyncio.create_task(second_scope())
    await asyncio.sleep(0)
    assert order == ["first-enter"], (
        "A second coordinator scope must wait for the active scope."
    )
    release_first.set()
    await asyncio.gather(first, second)
    assert order == ["first-enter", "first-exit", "second-enter"], (
        "Coordinator scopes must run in non-overlapping order."
    )


@pytest.mark.asyncio
async def test_annotation_snapshot_keeps_rows_and_clock_in_one_transaction(
    tmp_path: pathlib.Path,
) -> None:
    """A write between the two reads cannot make a mixed GET snapshot."""
    sidecar = TaskAnnotationsStore(journal_url(tmp_path / "snapshot.sqlite3"), "ws")
    await sidecar.initialize()
    await sidecar.save("root-1", TaskAnnotationEdit(note="Before"))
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
            await asyncio.wait_for(
                sidecar.save("root-1", TaskAnnotationEdit(note="After")), timeout=1.0
            )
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
    url = journal_url(tmp_path / "revision.sqlite3")
    first = TaskAnnotationsStore(url, "ws-revision")
    await first.initialize()
    try:
        assert await first.current_revision() == 0, "A new workspace starts at zero."
        await first.save("root-1", TaskAnnotationEdit(status="blocked", note="Review"))
        assert await first.current_revision() == 1, "The save must advance the clock."
        await first.save("root-1", TaskAnnotationEdit(status=None, note=""))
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
    with pytest.raises(ValueError, match="no_fields"):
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


@pytest.mark.asyncio
async def test_concurrent_annotation_sidecar_opens_initialize_once(
    tmp_path: pathlib.Path,
) -> None:
    """Two processes can initialize one fresh sidecar without losing updates."""
    url = journal_url(tmp_path / "concurrent-init.sqlite3")
    stores = [TaskAnnotationsStore(url, "ws-shared") for _ in range(2)]
    try:
        await asyncio.gather(*(store.initialize() for store in stores))
        first, first_revision = await stores[0].save(
            "root-1", TaskAnnotationEdit(note="First")
        )
        second, second_revision = await stores[1].save(
            "root-1", TaskAnnotationEdit(note="Second")
        )
        assert first is not None, (
            "The first concurrently initialized store must persist its annotation."
        )
        assert second is not None, (
            "The second concurrently initialized store must persist its annotation."
        )
        assert first_revision == 1, "The first save must commit revision one."
        assert second_revision == 2, "The second save must commit revision two."
        assert second["note"] == "Second", "The later save must retain its note."
    finally:
        await asyncio.gather(*(store.close() for store in stores))


def _seed_legacy_annotation_sidecar(tmp_path: pathlib.Path) -> pathlib.Path:
    """Create a pre-revision journal path with one legacy annotation row.

    Returns
    -------
    pathlib.Path
        Journal path whose sibling ``.annotations.sqlite3`` lacks ``revision``.
    """
    journal = tmp_path / "legacy.sqlite3"
    sidecar_path = tmp_path / "legacy.sqlite3.annotations.sqlite3"
    with sqlite3.connect(sidecar_path) as connection:
        connection.execute(
            "CREATE TABLE task_annotations ("
            "workspace_id TEXT NOT NULL, task_id TEXT NOT NULL, status TEXT, "
            "note TEXT NOT NULL, updated_at TEXT NOT NULL, "
            "PRIMARY KEY (workspace_id, task_id))"
        )
        connection.execute(
            "INSERT INTO task_annotations VALUES (?, ?, ?, ?, ?)",
            ("ws-legacy", "root-1", "blocked", "Legacy note", "2026-12-01T00:00:00Z"),
        )
    return journal


@pytest.mark.asyncio
async def test_legacy_annotation_sidecar_adds_revision_before_clock(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An existing pre-revision sidecar upgrades before the clock is queried."""
    journal = _seed_legacy_annotation_sidecar(tmp_path)
    sidecar = TaskAnnotationsStore(journal_url(journal), "ws-legacy")
    with caplog.at_level(logging.WARNING):
        await sidecar.initialize()
    try:
        saved, revision = await sidecar.save(
            "root-1", TaskAnnotationEdit(note="Updated")
        )
        assert saved is not None, (
            "The legacy row must remain editable after the revision migration."
        )
        assert saved["note"] == "Updated", (
            "The legacy row must return the saved note after migration."
        )
        assert revision == 1, "The first save after migration must advance the clock."
    finally:
        await sidecar.close()
    migration_records = [
        record
        for record in caplog.records
        if record.getMessage().startswith("task_annotation_revision_column_added")
    ]
    assert len(migration_records) == 1, (
        "Legacy sidecar upgrade must emit one revision-migration warning."
    )
    message = migration_records[0].getMessage()
    assert migration_records[0].levelno == logging.WARNING, (
        "Revision migration must log at WARNING for default startup visibility."
    )
    assert message == "task_annotation_revision_column_added workspace_id=ws-legacy", (
        "Revision-migration warning must carry only the fixed event and workspace ID."
    )
    assert "root-1" not in message, "Revision-migration warning must omit task IDs."
    assert "Legacy note" not in message, (
        "Revision-migration warning must omit note text."
    )


def test_legacy_annotation_sidecar_migration_warns_on_stderr(
    tmp_path: pathlib.Path,
) -> None:
    """A command's own handler writes the redacted migration warning."""
    journal = _seed_legacy_annotation_sidecar(tmp_path)
    probe = (
        "import asyncio, pathlib\n"
        "from ishiban import diagnostics\n"
        "from ishiban.storage import Store\n"
        f"journal = pathlib.Path({str(journal)!r})\n"
        "url = 'sqlite+aiosqlite:///' + journal.as_posix()\n"
        "async def main():\n"
        "    store = Store(url, 'ws-legacy')\n"
        "    await store.initialize()\n"
        "    await store.close()\n"
        "with diagnostics.owned_stderr_handler():\n"
        "    asyncio.run(main())\n"
    )
    completed = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - isolated interpreter and fixed probe, no shell.
        [sys.executable, "-c", probe],
        capture_output=True,
        check=True,
        text=True,
        timeout=30,
    )
    assert (
        "task_annotation_revision_column_added workspace_id=ws-legacy"
        in completed.stderr
    ), "Store startup must emit the migration warning through the owned handler."
    assert "root-1" not in completed.stderr, (
        "Default startup stderr output must omit task IDs."
    )
    assert "Legacy note" not in completed.stderr, (
        "Default startup stderr output must omit note text."
    )


@pytest.mark.asyncio
async def test_annotation_put_publishes_committed_revision_without_reread(
    tmp_path: pathlib.Path,
) -> None:
    """A failing post-commit clock read must not block the broadcast payload."""
    store = Store(journal_url(tmp_path / "publish.sqlite3"), "ws-publish")
    await store.initialize()
    await _seed_session(store, "root-1")
    try:
        async with testing.ASGIConductor(create_app(store)) as conductor:
            with mock.patch.object(
                store.annotations,
                "current_revision",
                side_effect=RuntimeError("clock read failed"),
            ):
                response = await _put_annotation(
                    conductor, {"taskId": "root-1", "note": "Committed without reread"}
                )
        assert response.status_code == 200, (
            "Publication must use the revision returned by save()."
        )
        assert response.json["revision"] == 1, (
            "The response must carry the revision committed by the save."
        )
    finally:
        await store.close()
