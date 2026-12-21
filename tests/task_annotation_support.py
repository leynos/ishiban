"""Shared setup helpers for task-annotation persistence and SSE tests."""

import typing as typ

from board_replay_support import replay_events

from ishiban.storage import Store
from ishiban.task_annotations_api import AnnotationStream

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from falcon import asgi

    from ishiban.annotation_sse import AnnotationBroadcaster


def journal_url(path: pathlib.Path) -> str:
    """Build an async SQLite URL for a temporary journal path.

    Returns
    -------
    str
        An ``aiosqlite`` connection URL targeting ``path``.
    """
    return f"sqlite+aiosqlite:///{path}"


def publish_annotation(broadcaster: AnnotationBroadcaster, *, note: str) -> None:
    """Publish one committed annotation with the transport-owned envelope.

    For example, a saturated-queue test can publish many diagnostic candidates
    without rebuilding the envelope fields in each caller.
    """
    broadcaster.publish_committed(
        workspace_id="workspace-1",
        task_id="task-1",
        annotation={
            "status": None,
            "note": note,
            "updatedAt": "2026-12-19T00:00:00Z",
            "revision": 1,
        },
        revision=1,
    )


async def open_annotation_stream(
    tmp_path: pathlib.Path,
    *,
    filename: str,
    workspace_id: str,
) -> tuple[Store, AnnotationBroadcaster, cabc.AsyncGenerator[asgi.SSEvent]]:
    """Open a temporary journal store and its live annotation SSE stream.

    Returns
    -------
    tuple[Store, AnnotationBroadcaster, cabc.AsyncGenerator[asgi.SSEvent]]
        The initialized store, its broadcaster and the live SSE stream.
    """
    store = Store(journal_url(tmp_path / filename), workspace_id)
    await store.initialize()
    annotations = AnnotationStream()
    stream = replay_events(store, annotations).tail(await store.current_cursor())
    return store, annotations.broadcaster, stream
