"""Persist user-authored task notes and status labels outside the journal.

For example, setting a task to ``"blocked"`` with a note stores a workspace-scoped
record in a sibling ``.annotations.sqlite3`` database without mutating the
collector-owned observation journal or the disposable activity cache.
"""

import datetime as dt
import logging
import time
import typing as typ

import msgspec
import sqlalchemy as sa
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ishiban.session_identity import is_safe_session_id
from ishiban.storage.database import SidecarDatabase, retry_sidecar_initialization

if typ.TYPE_CHECKING:
    import collections.abc as cabc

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
    sa.Column("revision", sa.Integer, nullable=False, server_default="0"),
)
_ANNOTATION_CLOCK = sa.Table(
    "annotation_clock",
    _METADATA,
    sa.Column("workspace_id", sa.String, primary_key=True),
    sa.Column("revision", sa.Integer, nullable=False),
)
_LOGGER = logging.getLogger(__name__)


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
    if "\0" in note or len(note) > MAX_NOTE_CHARS:
        raise ValueError
    return task_id, normalized_status, note.strip()


def _annotation_record(
    status: str | None, note: str, updated_at: str, revision: int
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
        "revision": revision,
    }


class TaskAnnotationsStore(SidecarDatabase):
    """Persist user task notes and statuses in a dedicated SQLite sidecar.

    For example, reloading the browser or restarting ``ishiban serve`` retains
    every labelled status and note independently of collector restarts.
    """

    def __init__(
        self,
        journal_database_url: str | URL,
        workspace_id: str,
        *,
        wall_clock: cabc.Callable[[], float] = time.time,
    ) -> None:
        """Create an unopened annotations engine for one workspace."""
        super().__init__(
            journal_database_url,
            workspace_id,
            suffix=".annotations.sqlite3",
            table=_TASK_ANNOTATIONS,
        )
        self._wall_clock = wall_clock

    async def initialize(self) -> None:
        """Open the sidecar and upgrade legacy annotation rows in place."""
        await super().initialize()

        async def upgrade_annotations() -> None:
            """Apply the revision migration and clock table idempotently."""
            async with self._engine.begin() as connection:
                columns = await connection.exec_driver_sql(
                    "PRAGMA table_info(task_annotations)"
                )
                if "revision" not in {row.name for row in columns}:
                    migration = (
                        "ALTER TABLE task_annotations ADD COLUMN revision "
                        "INTEGER NOT NULL DEFAULT 0"
                    )
                    await connection.exec_driver_sql(migration)
                    _LOGGER.info(
                        "task_annotation_revision_column_added workspace_id=%s",
                        self.workspace_id,
                    )
                await connection.execute(
                    sa.schema.CreateTable(_ANNOTATION_CLOCK, if_not_exists=True)
                )

        await retry_sidecar_initialization(upgrade_annotations)

    async def current_revision(self) -> int:
        """Read the workspace annotation revision, including cleared records.

        Returns
        -------
        int
            Last committed annotation change, or zero before the first save.
        """
        async with self._engine.connect() as connection:
            return await self._read_clock(connection)

    async def _read_clock(self, connection: AsyncConnection) -> int:
        """Read the committed workspace clock inside a caller's transaction.

        Returns
        -------
        int
            Last committed annotation revision, including deleted rows.
        """
        value = await connection.scalar(
            sa.select(_ANNOTATION_CLOCK.c.revision).where(
                _ANNOTATION_CLOCK.c.workspace_id == self.workspace_id
            )
        )
        return int(value or 0)

    async def _next_revision(self, connection: AsyncConnection) -> int:
        """Advance one workspace clock inside the annotation transaction.

        Returns
        -------
        int
            New durable revision for this save or clear.

        Raises
        ------
        RuntimeError
            If SQLite does not return the committed clock value.
        """
        statement = sqlite_insert(_ANNOTATION_CLOCK).values(
            workspace_id=self.workspace_id, revision=1
        )
        statement = statement.on_conflict_do_update(
            index_elements=[_ANNOTATION_CLOCK.c.workspace_id],
            set_={"revision": _ANNOTATION_CLOCK.c.revision + 1},
        ).returning(_ANNOTATION_CLOCK.c.revision)
        value = await connection.scalar(statement)
        if value is None:
            message = "Annotation revision was not returned."
            raise RuntimeError(message)
        return int(value)

    async def list_all(self) -> dict[str, dict[str, object]]:
        """Read every saved task annotation for this workspace.

        Returns
        -------
        dict[str, dict[str, object]]
            Mapping from canonical task root ID to its public annotation record.
        """
        self._require_initialized()
        async with self._engine.connect() as connection:
            return await self._read_records(connection)

    async def read_snapshot(self) -> tuple[dict[str, dict[str, object]], int]:
        """Read annotation rows and their clock from one SQLite snapshot.

        Returns
        -------
        tuple[dict[str, dict[str, object]], int]
            Public rows and their consistent committed revision.
        """
        self._require_initialized()
        async with self._engine.connect() as connection:
            records = await self._read_records(connection)
            revision = await self._read_clock(connection)
        return records, revision

    async def _read_records(
        self, connection: AsyncConnection
    ) -> dict[str, dict[str, object]]:
        """Read current annotation rows inside a caller's transaction.

        Returns
        -------
        dict[str, dict[str, object]]
            Public records keyed by task identity.
        """
        result = await connection.execute(
            sa
            .select(
                _TASK_ANNOTATIONS.c.task_id,
                _TASK_ANNOTATIONS.c.status,
                _TASK_ANNOTATIONS.c.note,
                _TASK_ANNOTATIONS.c.updated_at,
                _TASK_ANNOTATIONS.c.revision,
            )
            .where(_TASK_ANNOTATIONS.c.workspace_id == self.workspace_id)
            .order_by(_TASK_ANNOTATIONS.c.task_id.asc())
        )
        return {
            row.task_id: _annotation_record(
                row.status, row.note, row.updated_at, row.revision
            )
            for row in result
        }

    async def save(
        self,
        task_id: str,
        *,
        status: str | msgspec.UnsetType | None = msgspec.UNSET,
        note: str | msgspec.UnsetType = msgspec.UNSET,
    ) -> tuple[dict[str, object] | None, int]:
        """Upsert or delete one task annotation and return its record and revision.

        When both ``status`` is ``None`` and ``note`` is blank, any stored row
        is deleted and the record is ``None``. The revision comes from the same
        transaction, so callers can publish the committed change without a
        second read.

        Returns
        -------
        tuple[dict[str, object] | None, int]
            The persisted public annotation or ``None`` when cleared, and the
            durable workspace revision committed by this save.

        Raises
        ------
        ValueError
            If the task identity or edited fields violate annotation bounds.
        """
        self._require_initialized()
        if not is_safe_session_id(task_id):
            raise ValueError
        async with self._engine.begin() as connection:
            existing_status, existing_note = await self._stored_fields(
                connection, task_id
            )
            valid_id, valid_status, clean_note = validate_task_annotation(
                task_id,
                status=existing_status if status is msgspec.UNSET else status,
                note=existing_note if note is msgspec.UNSET else note,
            )
            revision = await self._next_revision(connection)
            if valid_status is None and not clean_note:
                await connection.execute(
                    sa.delete(_TASK_ANNOTATIONS).where(
                        _TASK_ANNOTATIONS.c.workspace_id == self.workspace_id,
                        _TASK_ANNOTATIONS.c.task_id == valid_id,
                    )
                )
                return None, revision
            await self._require_capacity(connection, valid_id)
            updated_at = (
                dt.datetime
                .fromtimestamp(self._wall_clock(), dt.UTC)
                .isoformat()
                .replace("+00:00", "Z")
            )
            await self._upsert_record(
                connection,
                _annotation_record(valid_status, clean_note, updated_at, revision)
                | {"workspace_id": self.workspace_id, "task_id": valid_id},
            )
        return (
            _annotation_record(valid_status, clean_note, updated_at, revision),
            revision,
        )

    async def _stored_fields(
        self, connection: AsyncConnection, task_id: str
    ) -> tuple[str | None, str]:
        """Read current fields so a partial edit preserves its sibling field.

        Returns
        -------
        tuple[str | None, str]
            Saved status and note, or empty defaults for a new task.
        """
        existing = (
            await connection.execute(
                sa.select(_TASK_ANNOTATIONS.c.status, _TASK_ANNOTATIONS.c.note).where(
                    _TASK_ANNOTATIONS.c.workspace_id == self.workspace_id,
                    _TASK_ANNOTATIONS.c.task_id == task_id,
                )
            )
        ).first()
        return (existing.status, existing.note) if existing else (None, "")

    @staticmethod
    async def _upsert_record(
        connection: AsyncConnection, record: dict[str, object]
    ) -> None:
        """Write a validated annotation inside its clock transaction."""
        statement = sqlite_insert(_TASK_ANNOTATIONS).values(
            workspace_id=record["workspace_id"],
            task_id=record["task_id"],
            status=record["status"],
            note=record["note"],
            updated_at=record["updatedAt"],
            revision=record["revision"],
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
                "revision": excluded.revision,
            },
        )
        await connection.execute(upsert)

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
