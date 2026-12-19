"""HTTP endpoints and in-process SSE broadcast for persistent task annotations.

For example, ``PUT /api/v1/task-annotations`` validates a bounded JSON payload,
persists the note and status label in the dedicated annotations database, and
notifies active SSE subscribers without advancing the observation cursor.
"""

import asyncio
import contextlib
import logging
import typing as typ

import falcon
import msgspec

from ishiban import task_annotation_policy as annotation_policy
from ishiban.request_body import read_bounded_body
from ishiban.task_annotations_app import (
    TaskAnnotationCapacityReachedError,
    TaskAnnotationNotFoundError,
    commit_task_annotation,
)

if typ.TYPE_CHECKING:
    from falcon import asgi

    from ishiban.storage import Store
    from ishiban.task_annotation_policy import TaskAnnotationEdit

MAX_ANNOTATION_REQUEST_BYTES = 16_384
MAX_ANNOTATION_REQUEST_ERROR = "Task annotation request exceeds 16,384 bytes."
MAX_SUBSCRIBER_QUEUE = 64
_MAX_DIAGNOSTIC_COUNT = 2_147_483_647
type TaskAnnotationOutcome = typ.Literal[
    "capacity_rejected", "broadcast_overflow_reset"
]
_TASK_ANNOTATION_OUTCOME_COUNTS: dict[TaskAnnotationOutcome, int] = {
    "capacity_rejected": 0,
    "broadcast_overflow_reset": 0,
}
_LOGGER = logging.getLogger(__name__)


def _record_task_annotation_outcome(outcome: TaskAnnotationOutcome) -> None:
    """Saturate one fixed-label process-local annotation counter."""
    _TASK_ANNOTATION_OUTCOME_COUNTS[outcome] = min(
        _MAX_DIAGNOSTIC_COUNT, _TASK_ANNOTATION_OUTCOME_COUNTS[outcome] + 1
    )


def task_annotation_outcome_counts() -> dict[str, int]:
    """Return a fixed-label snapshot of process-local annotation outcomes.

    Returns
    -------
    dict of str to int
        Saturating counts for capacity rejection and broadcast overflow reset.
    """
    return {
        f"task_annotation_api.{outcome}": count
        for outcome, count in _TASK_ANNOTATION_OUTCOME_COUNTS.items()
    }


class TaskAnnotationUpdate(msgspec.Struct, forbid_unknown_fields=True, frozen=True):
    """Strict request payload for updating or clearing one task annotation."""

    task_id: str = msgspec.field(name="taskId")
    status: str | msgspec.UnsetType | None = msgspec.UNSET
    note: str | msgspec.UnsetType = msgspec.UNSET


class AnnotationBroadcaster:
    """Fan out committed task-annotation changes to connected SSE streams.

    For example, editing a task note in one browser tab immediately notifies
    other tabs while keeping per-subscriber memory strictly bounded.
    """

    def __init__(self) -> None:
        """Start with no active SSE subscribers."""
        self._subscribers: set[asyncio.Queue[dict[str, object] | None]] = set()
        self.lock = asyncio.Lock()

    def register(self) -> asyncio.Queue[dict[str, object] | None]:
        """Register one bounded subscriber queue for an active SSE stream.

        Returns
        -------
        asyncio.Queue[dict[str, object] | None]
            Queue receiving annotation update payloads, or ``None`` on overflow.
        """
        queue: asyncio.Queue[dict[str, object] | None] = asyncio.Queue(
            maxsize=MAX_SUBSCRIBER_QUEUE
        )
        self._subscribers.add(queue)
        return queue

    def unregister(self, queue: asyncio.Queue[dict[str, object] | None]) -> None:
        """Remove a closed SSE stream's queue and drop buffered payloads."""
        self._subscribers.discard(queue)
        drain_annotations(queue)

    def publish(self, payload: dict[str, object]) -> None:
        """Broadcast one annotation change without blocking slow subscribers."""
        overflow_count = 0
        for queue in tuple(self._subscribers):
            try:
                queue.put_nowait(payload)
            except asyncio.QueueFull:
                self._signal_reset(queue)
                overflow_count += 1
        if overflow_count:
            _record_task_annotation_outcome("broadcast_overflow_reset")
            _LOGGER.warning(
                "task_annotation_broadcast_overflow "
                "subscribers=%d overflowed=%d queue_max=%d",
                len(self._subscribers),
                overflow_count,
                MAX_SUBSCRIBER_QUEUE,
            )

    @staticmethod
    def _signal_reset(queue: asyncio.Queue[dict[str, object] | None]) -> None:
        """Drain a saturated subscriber queue and enqueue one reset sentinel."""
        while not queue.empty():
            with contextlib.suppress(asyncio.QueueEmpty):
                queue.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            queue.put_nowait(None)


def drain_annotations(
    annotation_queue: asyncio.Queue[dict[str, object] | None] | None,
) -> tuple[list[dict[str, object]], bool]:
    """Drain queued annotation payloads without blocking journal replay.

    Returns
    -------
    tuple[list[dict[str, object]], bool]
        Queued annotation payloads and whether an overflow reset was requested.
    """
    if annotation_queue is None:
        return [], False
    events: list[dict[str, object]] = []
    while True:
        try:
            item = annotation_queue.get_nowait()
        except asyncio.QueueEmpty:
            return events, False
        if item is None:
            return events, True
        events.append(item)


async def wait_for_annotation_or_poll(
    annotation_queue: asyncio.Queue[dict[str, object] | None],
) -> tuple[bool, dict[str, object] | None]:
    """Wait one poll interval or wake immediately on an annotation broadcast.

    Returns
    -------
    tuple[bool, dict[str, object] | None]
        Whether a queue item arrived, and that payload or ``None`` on overflow.
    """
    try:
        async with asyncio.timeout(0.25):
            payload = await annotation_queue.get()
    except TimeoutError:
        return False, None
    return True, payload


def _is_json_content_type(content_type: str | None) -> bool:
    """Accept application/json requests with or without media parameters.

    Returns
    -------
    bool
        Whether the declared media type is ``application/json``.
    """
    media_type = (content_type or "").partition(";")[0].strip().lower()
    return media_type == "application/json"


class TaskAnnotationsResource:
    """Read and persist workspace-scoped task status labels and notes."""

    def __init__(self, store: Store, broadcaster: AnnotationBroadcaster) -> None:
        """Bind the resource to the workspace store and SSE broadcaster."""
        self.store = store
        self.broadcaster = broadcaster

    async def on_get(self, _req: asgi.Request, resp: asgi.Response) -> None:
        """Return every persisted task annotation for this workspace."""
        annotations, revision = await self.store.annotations.read_snapshot()
        resp.media = {
            "workspaceId": self.store.workspace_id,
            "annotations": annotations,
            "revision": revision,
        }

    async def on_put(self, req: asgi.Request, resp: asgi.Response) -> None:
        """Validate, persist, and broadcast one task annotation update.

        Raises
        ------
        falcon.HTTPUnsupportedMediaType
            If the request does not declare ``application/json``.
        falcon.HTTPNotFound
            If ``taskId`` does not belong to this workspace.
        falcon.HTTPConflict
            If the workspace has reached its bounded annotation limit.
        """
        if not _is_json_content_type(req.content_type):
            raise falcon.HTTPUnsupportedMediaType
        body = await read_bounded_body(
            req,
            max_bytes=MAX_ANNOTATION_REQUEST_BYTES,
            error_message=MAX_ANNOTATION_REQUEST_ERROR,
        )
        update = _decode_update(body)
        try:
            payload = await commit_task_annotation(
                self.store,
                self.broadcaster,
                update.task_id,
                _annotation_edit(update),
            )
        except TaskAnnotationNotFoundError as error:
            raise falcon.HTTPNotFound(description="Unknown task identifier.") from error
        except TaskAnnotationCapacityReachedError as error:
            _record_task_annotation_outcome("capacity_rejected")
            _LOGGER.warning(
                "task_annotation_capacity_rejected workspace_id=%s limit=%d",
                self.store.workspace_id,
                annotation_policy.MAX_ANNOTATIONS_PER_WORKSPACE,
            )
            raise falcon.HTTPConflict(
                description="Workspace task annotation limit reached."
            ) from error
        resp.media = payload


def _decode_update(body: bytes) -> TaskAnnotationUpdate:
    """Decode and validate one annotation update payload.

    Returns
    -------
    TaskAnnotationUpdate
        Validated task identifier, status, and note text.

    Raises
    ------
    falcon.HTTPBadRequest
        If decoding fails or any field violates annotation bounds.
    """
    try:
        update = msgspec.json.decode(body, type=TaskAnnotationUpdate)
        _validate_update(update)
    except (msgspec.DecodeError, ValueError) as error:
        allowed = ", ".join(sorted(annotation_policy.TASK_STATUSES))
        max_chars = annotation_policy.MAX_NOTE_CHARS
        message = (
            "Task annotation requires a valid taskId, status in "
            f"{{{allowed}}} or null, and a note of at most {max_chars} characters."
        )
        raise falcon.HTTPBadRequest(description=message) from error
    return update


def _annotation_edit(update: TaskAnnotationUpdate) -> TaskAnnotationEdit:
    """Translate the strict wire update into a domain-neutral partial edit.

    Returns
    -------
    TaskAnnotationEdit
        Only the fields explicitly present in the request payload.
    """
    edit: TaskAnnotationEdit = {}
    if update.status is not msgspec.UNSET:
        edit["status"] = update.status
    if update.note is not msgspec.UNSET:
        edit["note"] = update.note
    return edit


def _validate_update(update: TaskAnnotationUpdate) -> None:
    """Require at least one edited field and validate supplied values.

    Raises
    ------
    ValueError
        If the update is empty or any field violates annotation bounds.
    """
    if update.status is msgspec.UNSET and update.note is msgspec.UNSET:
        message = "Task annotation update has no edited fields."
        raise ValueError(message)
    annotation_policy.validate_task_annotation(
        update.task_id,
        status=None if update.status is msgspec.UNSET else update.status,
        note="" if update.note is msgspec.UNSET else update.note,
    )
