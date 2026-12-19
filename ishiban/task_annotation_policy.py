"""Pure validation, planning and capacity contract for task annotations.

For example, applying a status-only edit to a task with a saved note keeps the
note unchanged without opening a database connection, while the bounded row
cap raises ``TaskAnnotationCapacityError`` across persistence and transport
boundaries.
"""

import dataclasses as dc
import typing as typ

from ishiban.session_identity import is_safe_session_id

TASK_STATUSES: frozenset[str] = frozenset({"blocked", "prioritized"})
type TaskStatus = typ.Literal["blocked", "prioritized"]

MAX_NOTE_CHARS = 4_096
MAX_ANNOTATIONS_PER_WORKSPACE = 10_000


class TaskAnnotationCapacityError(Exception):
    """Raised when a new annotation would exceed the workspace row cap."""


class TaskAnnotationEdit(typ.TypedDict, total=False):
    """Explicit optional fields supplied by one partial annotation edit.

    Omitting a key leaves the stored value unchanged. A present ``status`` key
    with ``None`` clears that field.
    """

    status: str | None
    note: str


@dc.dataclass(frozen=True, slots=True)
class TaskAnnotationUpsert:
    """Normalized annotation fields to persist for one valid task."""

    task_id: str
    status: TaskStatus | None
    note: str


@dc.dataclass(frozen=True, slots=True)
class TaskAnnotationDelete:
    """Instruction to remove one task's annotation after its fields clear."""

    task_id: str


type TaskAnnotationRejectionReason = typ.Literal[
    "no_fields",
    "invalid_task_id",
    "invalid_status",
    "invalid_note",
]


@dc.dataclass(frozen=True, slots=True)
class TaskAnnotationReject:
    """Reason an annotation edit violates the domain contract."""

    reason: TaskAnnotationRejectionReason


type TaskAnnotationPlan = (
    TaskAnnotationUpsert | TaskAnnotationDelete | TaskAnnotationReject
)


def validate_task_annotation(
    task_id: str, *, status: str | None, note: str
) -> tuple[str, TaskStatus | None, str]:
    """Validate and normalize one complete task annotation.

    For example, whitespace-only notes normalize to ``""`` while unsupported
    status labels or oversized notes raise ``ValueError``.

    Returns
    -------
    tuple[str, TaskStatus | None, str]
        Validated task identifier, status literal or ``None``, and trimmed note.

    Raises
    ------
    ValueError
        If the task ID, status enumeration, or note exceeds contract bounds.
    """
    edit: TaskAnnotationEdit = {"status": status, "note": note}
    plan = plan_task_annotation(
        task_id,
        stored_status=None,
        stored_note="",
        edit=edit,
    )
    match plan:
        case TaskAnnotationReject():
            raise ValueError(plan.reason)
        case TaskAnnotationUpsert():
            return task_id, plan.status, plan.note
        case TaskAnnotationDelete():
            return task_id, None, ""


def _validate_status_and_note(
    status: str | None, note: str
) -> TaskAnnotationRejectionReason | None:
    """Return a bounded rejection reason for invalid status or note fields.

    Returns
    -------
    TaskAnnotationRejectionReason | None
        ``"invalid_status"`` or ``"invalid_note"`` when invalid, else ``None``.
    """
    if status is not None and status not in TASK_STATUSES:
        return "invalid_status"
    if "\0" in note or len(note) > MAX_NOTE_CHARS:
        return "invalid_note"
    return None


def plan_task_annotation(
    task_id: str,
    *,
    stored_status: str | None,
    stored_note: str,
    edit: TaskAnnotationEdit,
) -> TaskAnnotationPlan:
    """Resolve a partial edit against stored fields without persistence.

    For example, a note-only edit for a stored ``blocked`` status plans an
    upsert that keeps ``blocked`` while trimming the new note.

    Returns
    -------
    TaskAnnotationPlan
        An upsert or delete plan, or a bounded rejection reason.
    """
    if not edit:
        return TaskAnnotationReject("no_fields")
    if not is_safe_session_id(task_id):
        return TaskAnnotationReject("invalid_task_id")
    status = edit.get("status", stored_status)
    note = edit.get("note", stored_note)
    if (reason := _validate_status_and_note(status, note)) is not None:
        return TaskAnnotationReject(reason)
    clean_note = note.strip()
    normalized_status = typ.cast("TaskStatus | None", status)
    if normalized_status is None and not clean_note:
        return TaskAnnotationDelete(task_id)
    return TaskAnnotationUpsert(
        task_id=task_id, status=normalized_status, note=clean_note
    )
