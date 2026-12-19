"""Shared setup helpers for task-annotation persistence and SSE tests."""

import typing as typ

from ishiban.api import EventsResource
from ishiban.storage import Store
from ishiban.task_annotations_api import AnnotationBroadcaster

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from falcon import asgi


def journal_url(path: pathlib.Path) -> str:
    """Build an async SQLite URL for a temporary journal path.

    Returns
    -------
    str
        An ``aiosqlite`` connection URL targeting ``path``.
    """
    return f"sqlite+aiosqlite:///{path}"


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
    broadcaster = AnnotationBroadcaster()
    stream = EventsResource(store, broadcaster).tail(await store.current_cursor())
    return store, broadcaster, stream
