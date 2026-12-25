"""Persist user-authored task notes and status labels outside the journal.

For example, setting a task to ``"blocked"`` with a note stores a workspace-scoped
record in a sibling ``.annotations.sqlite3`` database without mutating the
collector-owned observation journal or the disposable activity cache.
"""

import datetime as dt
import time
import typing as typ

import sqlalchemy as sa
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ishiban import diagnostics
from ishiban import task_annotation_policy as annotation_policy
from ishiban.storage.database import (
    SidecarDatabase,
    SidecarRetryDiagnostics,
    retry_sidecar_initialization,
)
from ishiban.task_annotation_policy import (
    TaskAnnotationDelete,
    TaskAnnotationEdit,
    TaskAnnotationReject,
    TaskAnnotationUpsert,
    plan_task_annotation,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.engine import URL
    from sqlalchemy.ext.asyncio import AsyncConnection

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
_LOGGER = diagnostics.get_logger(__name__)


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
        retry_diagnostics: SidecarRetryDiagnostics | None = None,
    ) -> None:
        """Create an unopened annotations engine for one workspace."""
        super().__init__(
            journal_database_url,
            workspace_id,
            suffix=".annotations.sqlite3",
            table=_TASK_ANNOTATIONS,
        )
        if retry_diagnostics is not None:
            self.retry_diagnostics = retry_diagnostics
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
                    # Emit at WARNING so this one-time migration remains
                    # visible under default standard-library logging in both
                    # collect (before Femtologging setup) and serve startup,
                    # without replacing the root logger (ADR 0014).
                    _LOGGER.warning(
                        "task_annotation_revision_column_added "
                        f"workspace_id={self.workspace_id}",
                    )
                await connection.execute(
                    sa.schema.CreateTable(_ANNOTATION_CLOCK, if_not_exists=True)
                )

        await retry_sidecar_initialization(
            upgrade_annotations,
            operation_name="upgrade_annotations",
            sidecar_suffix=self._suffix,
            diagnostics=self.retry_diagnostics,
        )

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
        edit: TaskAnnotationEdit,
    ) -> tuple[dict[str, object] | None, int]:
        """Apply one domain edit and return its record and committed revision.

        When the resulting status is ``None`` and note is blank, any stored row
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
        async with self._engine.begin() as connection:
            existing_status, existing_note = await self._stored_fields(
                connection, task_id
            )
            plan = plan_task_annotation(
                task_id,
                stored_status=existing_status,
                stored_note=existing_note,
                edit=edit,
            )
            match plan:
                case TaskAnnotationReject():
                    raise ValueError(plan.reason)
                case TaskAnnotationDelete():
                    revision = await self._next_revision(connection)
                    await connection.execute(
                        sa.delete(_TASK_ANNOTATIONS).where(
                            _TASK_ANNOTATIONS.c.workspace_id == self.workspace_id,
                            _TASK_ANNOTATIONS.c.task_id == plan.task_id,
                        )
                    )
                    return None, revision
                case TaskAnnotationUpsert():
                    await self._require_capacity(connection, plan.task_id)
                    revision = await self._next_revision(connection)
                    updated_at = (
                        dt.datetime
                        .fromtimestamp(self._wall_clock(), dt.UTC)
                        .isoformat()
                        .replace("+00:00", "Z")
                    )
                    await self._upsert_record(
                        connection,
                        _annotation_record(plan.status, plan.note, updated_at, revision)
                        | {"workspace_id": self.workspace_id, "task_id": plan.task_id},
                    )
        return (
            _annotation_record(plan.status, plan.note, updated_at, revision),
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
        # The policy owns the workspace cap contract and its exception type.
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
        if (
            count is not None
            and count >= annotation_policy.MAX_ANNOTATIONS_PER_WORKSPACE
        ):
            raise annotation_policy.TaskAnnotationCapacityError
