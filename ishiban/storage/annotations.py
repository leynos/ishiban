"""Persist user-authored task notes and status labels outside the journal.

For example, setting a task to ``"blocked"`` with a note stores a workspace-scoped
record in a sibling ``.annotations.sqlite3`` database without mutating the
collector-owned observation journal or the disposable activity cache.
"""

import datetime as dt
import typing as typ

import sqlalchemy as sa
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ishiban.session_identity import is_safe_session_id
from ishiban.storage.database import SidecarDatabase

if typ.TYPE_CHECKING:
    from sqlalchemy.engine import URL
    from sqlalchemy.ext.asyncio import AsyncConnection

TASK_STATUSES: frozenset[str] = frozenset({"blocked", "prioritized"})
type TaskStatus = typ.Literal["blocked", "prioritized"]

MAX_NOTE_CHARS = 4_096
MAX_ANNOTATIONS_PER_WORKSPACE = 10_000

_METADATA = sa.MetaData()
_TASK_ANNOTATIONS = sa.Table(
    "task_annotations",
    _METADATA,
    sa.Column("workspace_id", sa.String, primary_key=True),
    sa.Column("task_id", sa.String, primary_key=True),
    sa.Column("status", sa.String, nullable=True),
    sa.Column("note", sa.Text, nullable=False),
    sa.Column("updated_at", sa.String, nullable=False),
)


class TaskAnnotationCapacityError(Exception):
    """Raised when a workspace reaches its bounded task-annotation limit."""


def validate_task_annotation(
    task_id: str, *, status: str | None, note: str
) -> tuple[str, TaskStatus | None, str]:
    """Validate and normalize one task annotation before persistence.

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
    if not is_safe_session_id(task_id):
        raise ValueError
    if status is not None and status not in TASK_STATUSES:
        raise ValueError
    normalized_status = typ.cast("TaskStatus | None", status)
    return task_id, normalized_status, _normalized_note(note)


def _normalized_note(note: str) -> str:
    """Trim a bounded note after rejecting invalid source text.

    Returns
    -------
    str
        Note text with surrounding whitespace removed.

    Raises
    ------
    ValueError
        If the note contains NUL or exceeds the input length limit.
    """
    if "\0" in note or len(note) > MAX_NOTE_CHARS:
        raise ValueError
    return note.strip()


def _utc_now_iso() -> str:
    """Return the current UTC wall-clock time as an ISO-8601 string.

    Returns
    -------
    str
        UTC timestamp formatted with a trailing ``Z`` suffix.
    """
    return dt.datetime.now(dt.UTC).isoformat().replace("+00:00", "Z")


def _annotation_record(
    status: str | None, note: str, updated_at: str
) -> dict[str, object]:
    """Format one public task-annotation payload.

    Returns
    -------
    dict[str, object]
        Public JSON-serializable annotation dictionary.
    """
    return {
        "status": status,
        "note": note,
        "updatedAt": updated_at,
    }


class TaskAnnotationsStore(SidecarDatabase):
    """Persist user task notes and statuses in a dedicated SQLite sidecar.

    For example, reloading the browser or restarting ``ishiban serve`` retains
    every labelled status and note independently of collector restarts.
    """

    def __init__(self, journal_database_url: str | URL, workspace_id: str) -> None:
        """Create an unopened annotations engine for one workspace."""
        super().__init__(
            journal_database_url,
            workspace_id,
            suffix=".annotations.sqlite3",
            table=_TASK_ANNOTATIONS,
        )

    async def list_all(self) -> dict[str, dict[str, object]]:
        """Read every saved task annotation for this workspace.

        Returns
        -------
        dict[str, dict[str, object]]
            Mapping from canonical task root ID to its public annotation record.
        """
        self._require_initialized()
        async with self._engine.connect() as connection:
            result = await connection.execute(
                sa
                .select(
                    _TASK_ANNOTATIONS.c.task_id,
                    _TASK_ANNOTATIONS.c.status,
                    _TASK_ANNOTATIONS.c.note,
                    _TASK_ANNOTATIONS.c.updated_at,
                )
                .where(_TASK_ANNOTATIONS.c.workspace_id == self.workspace_id)
                .order_by(_TASK_ANNOTATIONS.c.task_id.asc())
            )
            return {
                row.task_id: _annotation_record(row.status, row.note, row.updated_at)
                for row in result
            }

    async def save(
        self, task_id: str, *, status: str | None, note: str
    ) -> dict[str, object] | None:
        """Upsert or delete one task annotation and return its public record.

        When both ``status`` is ``None`` and ``note`` is blank, any stored row
        is deleted and ``None`` is returned.

        Returns
        -------
        dict[str, object] or None
            The persisted public annotation, or ``None`` when cleared.
        """
        self._require_initialized()
        valid_id, valid_status, clean_note = validate_task_annotation(
            task_id, status=status, note=note
        )
        if valid_status is None and not clean_note:
            await self._delete(valid_id)
            return None
        updated_at = _utc_now_iso()
        async with self._engine.begin() as connection:
            await self._require_capacity(connection, valid_id)
            statement = sqlite_insert(_TASK_ANNOTATIONS).values(
                workspace_id=self.workspace_id,
                task_id=valid_id,
                status=valid_status,
                note=clean_note,
                updated_at=updated_at,
            )
            excluded = statement.excluded
            upsert = statement.on_conflict_do_update(
                index_elements=[
                    _TASK_ANNOTATIONS.c.workspace_id,
                    _TASK_ANNOTATIONS.c.task_id,
                ],
                set_={
                    "status": excluded.status,
                    "note": excluded.note,
                    "updated_at": excluded.updated_at,
                },
            )
            await connection.execute(upsert)
        return _annotation_record(valid_status, clean_note, updated_at)

    async def _delete(self, task_id: str) -> None:
        """Remove one workspace-scoped task annotation when cleared."""
        async with self._engine.begin() as connection:
            await connection.execute(
                sa.delete(_TASK_ANNOTATIONS).where(
                    _TASK_ANNOTATIONS.c.workspace_id == self.workspace_id,
                    _TASK_ANNOTATIONS.c.task_id == task_id,
                )
            )

    async def _require_capacity(
        self, connection: AsyncConnection, task_id: str
    ) -> None:
        """Reject new rows above the workspace cap while allowing updates.

        Raises
        ------
        TaskAnnotationCapacityError
            If inserting a new row would exceed ``MAX_ANNOTATIONS_PER_WORKSPACE``.
        """
        existing = await connection.scalar(
            sa.select(sa.literal(1)).where(
                _TASK_ANNOTATIONS.c.workspace_id == self.workspace_id,
                _TASK_ANNOTATIONS.c.task_id == task_id,
            )
        )
        if existing is not None:
            return
        count = await connection.scalar(
            sa
            .select(sa.func.count())
            .select_from(_TASK_ANNOTATIONS)
            .where(_TASK_ANNOTATIONS.c.workspace_id == self.workspace_id)
        )
        if count is not None and count >= MAX_ANNOTATIONS_PER_WORKSPACE:
            raise TaskAnnotationCapacityError
