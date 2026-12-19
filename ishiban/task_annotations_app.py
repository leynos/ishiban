"""Application use case for committing and broadcasting task annotation edits.

For example, one PUT request verifies the task exists, saves the edit while
holding the broadcaster lock, and publishes the committed revision.
"""

import typing as typ

from ishiban.storage.annotations import TaskAnnotationCapacityError

if typ.TYPE_CHECKING:
    import asyncio

    from ishiban.storage import Store
    from ishiban.task_annotation_policy import TaskAnnotationEdit


class TaskAnnotationNotFoundError(Exception):
    """Raised when an annotation targets a task outside this workspace."""


class TaskAnnotationCapacityReachedError(Exception):
    """Raised when a new annotation would exceed the workspace row cap."""


class AnnotationBroadcasterPort(typ.Protocol):
    """Narrow broadcaster surface required by the annotation write use case."""

    lock: asyncio.Lock

    def publish(self, payload: dict[str, object]) -> None:
        """Broadcast one committed annotation payload to live subscribers."""
        ...


async def commit_task_annotation(
    store: Store,
    broadcaster: AnnotationBroadcasterPort,
    task_id: str,
    edit: TaskAnnotationEdit,
) -> dict[str, object]:
    """Persist one task annotation edit and publish its committed revision.

    Returns
    -------
    dict[str, object]
        The committed annotation payload also delivered to SSE subscribers.

    Raises
    ------
    TaskAnnotationNotFoundError
        If the task is not present in this workspace.
    TaskAnnotationCapacityReachedError
        If the save would create a row beyond the workspace cap.
    """
    projection = await store.session_projection(task_id)
    if projection is None:
        raise TaskAnnotationNotFoundError
    async with broadcaster.lock:
        try:
            saved, revision = await store.annotations.save(task_id, edit)
        except TaskAnnotationCapacityError as error:
            raise TaskAnnotationCapacityReachedError from error
        payload: dict[str, object] = {
            "workspaceId": store.workspace_id,
            "taskId": task_id,
            "annotation": saved,
            "revision": revision,
        }
        broadcaster.publish(payload)
    return payload
