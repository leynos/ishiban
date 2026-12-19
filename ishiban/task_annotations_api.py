"""HTTP endpoints and response envelopes for persistent task annotations.

For example, ``PUT /api/v1/task-annotations`` validates a bounded JSON payload,
persists the note and status label in the dedicated annotations database, and
constructs the public HTTP response envelope for the committed change without
advancing the observation cursor.
"""

import dataclasses as dc
import logging
import typing as typ

import falcon
import msgspec

from ishiban import task_annotation_policy as annotation_policy
from ishiban.annotation_sse import AnnotationBroadcaster
from ishiban.request_body import read_bounded_body
from ishiban.task_annotations_app import (
    TaskAnnotationCommand,
    TaskAnnotationCoordinator,
    TaskAnnotationNotFoundError,
    commit_task_annotation,
)

if typ.TYPE_CHECKING:
    from falcon import asgi

    from ishiban.storage import Store
    from ishiban.task_annotation_policy import TaskAnnotationEdit

MAX_ANNOTATION_REQUEST_BYTES = 16_384
MAX_ANNOTATION_REQUEST_ERROR = "Task annotation request exceeds 16,384 bytes."
_LOGGER = logging.getLogger(__name__)


class TaskAnnotationUpdate(msgspec.Struct, forbid_unknown_fields=True, frozen=True):
    """Strict request payload for updating or clearing one task annotation."""

    task_id: str = msgspec.field(name="taskId")
    status: str | msgspec.UnsetType | None = msgspec.UNSET
    note: str | msgspec.UnsetType = msgspec.UNSET


def _is_json_content_type(content_type: str | None) -> bool:
    """Accept application/json requests with or without media parameters.

    Returns
    -------
    bool
        Whether the declared media type is ``application/json``.
    """
    media_type = (content_type or "").partition(";")[0].strip().lower()
    return media_type == "application/json"


@dc.dataclass(frozen=True, slots=True)
class AnnotationStream:
    """Share one annotation broadcaster and coordinator within an API worker."""

    broadcaster: AnnotationBroadcaster = dc.field(default_factory=AnnotationBroadcaster)
    coordinator: TaskAnnotationCoordinator = dc.field(
        default_factory=TaskAnnotationCoordinator
    )


class TaskAnnotationsResource:
    """Read and persist workspace-scoped task status labels and notes."""

    def __init__(self, store: Store, annotations: AnnotationStream) -> None:
        """Bind the resource to the store and shared annotation stream."""
        self.store = store
        self.broadcaster = annotations.broadcaster
        self.coordinator = annotations.coordinator
        self.diagnostics = annotations.broadcaster.diagnostics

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
            saved, revision = await commit_task_annotation(
                self.store,
                self.coordinator,
                self.broadcaster,
                TaskAnnotationCommand(update.task_id, _annotation_edit(update)),
            )
        except TaskAnnotationNotFoundError as error:
            raise falcon.HTTPNotFound(description="Unknown task identifier.") from error
        except annotation_policy.TaskAnnotationCapacityError as error:
            self.diagnostics.record_capacity_rejected()
            _LOGGER.warning(
                "task_annotation_capacity_rejected workspace_id=%s limit=%d",
                self.store.workspace_id,
                annotation_policy.MAX_ANNOTATIONS_PER_WORKSPACE,
            )
            raise falcon.HTTPConflict(
                description="Workspace task annotation limit reached."
            ) from error
        resp.media = {
            "workspaceId": self.store.workspace_id,
            "taskId": update.task_id,
            "annotation": saved,
            "revision": revision,
        }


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
    """Validate one partial update through the pure annotation policy.

    Raises
    ------
    ValueError
        If the update is empty or any field violates annotation bounds.
    """
    plan = annotation_policy.plan_task_annotation(
        update.task_id,
        stored_status=None,
        stored_note="",
        edit=_annotation_edit(update),
    )
    match plan:
        case annotation_policy.TaskAnnotationReject():
            raise ValueError(plan.reason)
        case (
            annotation_policy.TaskAnnotationUpsert()
            | annotation_policy.TaskAnnotationDelete()
        ):
            return
