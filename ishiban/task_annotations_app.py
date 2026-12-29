"""Application use case and write coordination for task annotations.

For example, one PUT request checks the task-existence precondition, saves the
edit under the shared application coordinator, and publishes the committed
record and revision through narrow repository and transport ports without
constructing public envelopes.

The existence check is a precondition, not an atomic cross-database
guarantee: the observation journal and annotation sidecar are separate SQLite
databases.
"""

import asyncio
import contextlib
import dataclasses as dc
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.task_annotation_policy import TaskAnnotationEdit


class TaskAnnotationNotFoundError(Exception):
    """Raised when an annotation targets a task outside this workspace."""


@dc.dataclass(frozen=True, slots=True)
class TaskAnnotationCommand:
    """One validated annotation edit for a task identity."""

    task_id: str
    edit: TaskAnnotationEdit
    precondition: cabc.Callable[[], cabc.Awaitable[None]] | None = dc.field(
        default=None, kw_only=True
    )


class TaskAnnotationCoordinator:
    """Coordinate annotation commits with live-stream baseline registration.

    For example, a commit and a new SSE subscription hold one application lock
    so a baseline cannot miss a concurrently committed revision.
    """

    def __init__(self) -> None:
        """Create an unlocked coordinator for one API worker."""
        self._lock = asyncio.Lock()

    @contextlib.asynccontextmanager
    async def commit_scope(self) -> cabc.AsyncIterator[None]:
        """Hold write coordination for one commit or baseline registration.

        Yields
        ------
        None
            Exclusive access while the caller reads or writes one annotation
            snapshot and performs its coordinated transport registration.
        """
        async with self._lock:
            yield


class TaskAnnotationSavePort(typ.Protocol):
    """Narrow persistence port for one task-annotation save."""

    async def save(
        self, task_id: str, edit: TaskAnnotationEdit
    ) -> tuple[dict[str, object] | None, int]:
        """Persist one edit and return its committed record and revision."""
        ...


class TaskAnnotationRepositoryPort(typ.Protocol):
    """Narrow port for task existence, annotation saves and workspace identity."""

    @property
    def workspace_id(self) -> str:
        """Identify the workspace bound to this repository."""
        ...

    @property
    def annotations(self) -> TaskAnnotationSavePort:
        """Expose the narrow annotation save port."""
        ...

    async def session_projection(self, session_id: str) -> object | None:
        """Return a projection when the task exists, as a precondition check."""
        ...


class TaskAnnotationPublisherPort(typ.Protocol):
    """Transport-neutral port notified of committed annotation changes."""

    def publish_committed(
        self,
        *,
        workspace_id: str,
        task_id: str,
        annotation: dict[str, object] | None,
        revision: int,
    ) -> None:
        """Serialize and deliver one committed annotation change."""
        ...


async def commit_task_annotation(
    store: TaskAnnotationRepositoryPort,
    coordinator: TaskAnnotationCoordinator,
    publisher: TaskAnnotationPublisherPort,
    commit: TaskAnnotationCommand,
) -> tuple[dict[str, object] | None, int]:
    """Persist one task annotation edit and publish its committed revision.

    For example, a valid edit returns the public annotation record and durable
    revision while notifying live subscribers. The task-existence check is a
    precondition checked against the separate journal database; a task removal
    racing with the annotation write is not prevented atomically. If the save
    would create a row beyond the workspace cap, the policy-owned
    ``TaskAnnotationCapacityError`` propagates unchanged.

    Returns
    -------
    tuple[dict[str, object] or None, int]
        The committed annotation record or ``None`` when cleared, and the
        durable revision from the same save transaction.

    Raises
    ------
    TaskAnnotationNotFoundError
        If the task-existence precondition finds no task in this workspace.
    """
    projection = await store.session_projection(commit.task_id)
    if projection is None:
        raise TaskAnnotationNotFoundError
    async with coordinator.commit_scope():
        if commit.precondition is not None:
            await commit.precondition()
        saved, revision = await store.annotations.save(commit.task_id, commit.edit)
        publisher.publish_committed(
            workspace_id=store.workspace_id,
            task_id=commit.task_id,
            annotation=saved,
            revision=revision,
        )
    return saved, revision
