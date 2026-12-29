"""Expose public board reads and guarded local edits through named operations."""

import dataclasses as dc
import typing as typ
from http import HTTPStatus as Status

import msgspec

from ishiban.board_views import dashboard_export, replay, session_detail
from ishiban.detail_pagination import parse_turn_cursor
from ishiban.display_choices import DENSITIES, PRESENTATIONS, InterfaceState
from ishiban.event_log import LogQuery, LogUnavailableError
from ishiban.log_frame import log_frame
from ishiban.mcp_contract import Frame, Tool, ToolError
from ishiban.session_identity import is_safe_session_id
from ishiban.task_annotation_policy import (
    MAX_NOTE_CHARS,
    TASK_STATUSES,
    TaskAnnotationCapacityError,
)
from ishiban.task_annotations_app import (
    TaskAnnotationCommand,
    TaskAnnotationNotFoundError,
    commit_task_annotation,
)

if typ.TYPE_CHECKING:
    from ishiban.board_presentation import BoardPresentation
    from ishiban.storage import Store
    from ishiban.task_annotation_policy import TaskAnnotationEdit
    from ishiban.task_annotations_app import (
        TaskAnnotationCoordinator,
        TaskAnnotationPublisherPort,
    )

_MAX_CURSOR = 2**53 - 1
_CURSOR = {"type": "integer", "minimum": 0, "maximum": _MAX_CURSOR}
_TEXT = {"type": "string", "maxLength": 256}
_ID = {**_TEXT, "minLength": 1}
_MAX_EDIT = 16384


def _schema(**fields: object) -> Frame:
    """Require each field except those prefixed with an underscore.

    Returns
    -------
    dict
        A closed object schema, for example an optional search term.
    """
    return {
        "type": "object",
        "properties": {key.removeprefix("_"): value for key, value in fields.items()},
        "required": [key for key in fields if not key.startswith("_")],
        "additionalProperties": False,
    }


@dc.dataclass(slots=True)
class BoardTools:
    """Bind one session's display choices to shared workspace services."""

    store: Store
    board: BoardPresentation
    coordinator: TaskAnnotationCoordinator
    publisher: TaskAnnotationPublisherPort
    display: InterfaceState = dc.field(default_factory=InterfaceState)

    def tools(self) -> list[Tool]:
        """Describe board, viewer, log and annotation operations.

        Returns
        -------
        list
            The same operations for each local session.
        """
        return [
            Tool(
                "board_snapshot",
                "Read the current public board and both revision clocks.",
                _schema(),
                self.snapshot,
            ),
            Tool(
                "board_changes",
                "Replay up to 100 rows after a cursor. Resnapshot on resetRequired.",
                _schema(workspaceId=_ID, after=_CURSOR, annotationRevision=_CURSOR),
                self.changes,
            ),
            Tool(
                "dashboard_export",
                "Export the public dashboard as JSON.",
                _schema(),
                self.export,
            ),
            Tool(
                "session_search",
                "Search the visible session directory literally.",
                _schema(_q=_TEXT, _includeArchived={"type": "boolean"}),
                self.search,
            ),
            Tool(
                "session_detail",
                "Inspect one session and a bounded page of turns.",
                _schema(sessionId=_ID, _turnCursor={"type": "string", "minLength": 1}),
                self.detail,
            ),
            Tool(
                "event_log",
                "Page observations. Retry a missing index after five seconds.",
                _schema(
                    _before={**_CURSOR, "minimum": 1},
                    _repository=_TEXT,
                    _config=_TEXT,
                    _q=_TEXT,
                ),
                self.log,
            ),
            Tool(
                "annotations_get", "Read task annotations.", _schema(), self.annotations
            ),
            Tool(
                "annotation_update",
                "Edit at the observed revision. Omit unchanged fields.",
                _schema(
                    workspaceId=_ID,
                    taskId=_ID,
                    expectedRevision=_CURSOR,
                    _status={"enum": [*sorted(TASK_STATUSES), None]},
                    _note={"type": "string", "maxLength": MAX_NOTE_CHARS},
                ),
                self.update,
                writes=True,
            ),
            Tool(
                "interface_get",
                "Read this MCP session's display choices.",
                _schema(),
                self.preferences,
            ),
            Tool(
                "interface_update",
                "Replace this MCP session's display choices.",
                _schema(
                    density={"enum": sorted(DENSITIES)},
                    presentation={"enum": sorted(PRESENTATIONS)},
                ),
                self.preferences,
                writes=True,
            ),
            Tool(
                "health",
                "Check worker liveness and optionally database readiness.",
                _schema(_ready={"type": "boolean"}),
                self.health,
            ),
        ]

    async def health(self, args: Frame) -> Frame:
        """Check liveness or readiness.

        Returns
        -------
        dict
            OK after the requested check.
        """
        if args.get("ready"):
            await self.store.events(0, limit=1)
        return {"status": "ok"}

    async def preferences(self, args: Frame) -> Frame:
        """Read or replace client-local preferences.

        Returns
        -------
        dict
            Current density and presentation.
        """
        if args:
            self.display = msgspec.convert(args, type=InterfaceState)
        return msgspec.to_builtins(self.display)

    async def public(self) -> Frame:
        """Resolve public session ownership before exposing any rows.

        Returns
        -------
        dict
            The current workspace projection.
        """
        return await self.board.snapshot(await self.store.activity_snapshot())

    async def snapshot(self, _args: Frame) -> Frame:
        """Read public activity and the independent annotation baseline.

        Returns
        -------
        dict
            A complete resynchronization point.
        """
        data = await self.public()
        data["interfaceState"] = await self.preferences({})
        (
            data["taskAnnotations"],
            data["taskAnnotationRevision"],
        ) = await self.store.annotations.read_snapshot()
        return data

    async def export(self, _args: Frame) -> Frame:
        """Export a point-in-time public board.

        Returns
        -------
        dict
            The same dashboard format as the downloadable file.
        """
        return dashboard_export(
            self.store, await self.public(), await self.store.annotations.list_all()
        )

    async def search(self, args: Frame) -> Frame:
        """Match repository, title, branch and identity without reading history.

        Returns
        -------
        dict
            Up to 200 matching sessions and the total match count.
        """
        data = await self.public()
        needle = str(args.get("q", "")).lower()
        keys = ("repoFullName", "title", "branchName", "sessionId")
        matches = [
            row
            for row in typ.cast("list[Frame]", data["sessions"])
            if (args.get("includeArchived") or not row.get("archived"))
            and needle in " ".join(str(row.get(key) or "") for key in keys).lower()
        ]
        return {
            "workspaceId": self.store.workspace_id,
            "sessions": matches[:200],
            "total": len(matches),
        }

    async def detail(self, args: Frame) -> Frame:
        """Validate the selected session and its turn continuation.

        Returns
        -------
        dict
            One public session detail page.

        Raises
        ------
        ToolError
            For invalid identifiers, foreign cursors or absent sessions.
        """
        identity = str(args["sessionId"])
        if not is_safe_session_id(identity):
            raise ToolError(Status.BAD_REQUEST, "Invalid session.")
        try:
            after = parse_turn_cursor(
                typ.cast("str|None", args.get("turnCursor")),
                self.store.workspace_id,
                identity,
            )
        except ValueError:
            raise ToolError(Status.BAD_REQUEST, "Invalid turn cursor.") from None
        page = await session_detail(self.store, self.board, identity, after)
        if page is None:
            raise ToolError(Status.NOT_FOUND, "Unknown session.")
        return page

    async def log(self, args: Frame) -> Frame:
        """Read a bounded log page with literal filters.

        Returns
        -------
        dict
            Public entries with continuation information.

        Raises
        ------
        ToolError
            If the local index is unavailable.
        """
        query = LogQuery(
            before=typ.cast("int|None", args.get("before")),
            repository=str(args.get("repository", "")).strip(),
            config=str(args.get("config", "")).strip(),
            search=str(args.get("q", "")).strip(),
        )
        try:
            return log_frame(await self.store.log.reader.page(query))
        except LogUnavailableError:
            raise ToolError(
                Status.SERVICE_UNAVAILABLE, "Retry in five seconds."
            ) from None

    def _scope(self, args: Frame) -> None:
        """Guard changes against a foreign baseline.

        Raises
        ------
        ToolError
            If the client selected another workspace.
        """
        if args["workspaceId"] != self.store.workspace_id:
            raise ToolError(Status.CONFLICT, "Workspace changed.")

    async def changes(self, args: Frame) -> Frame:
        """Replay committed rows and replace changed annotation state.

        Returns
        -------
        dict
            A reset signal if either supplied clock is ahead.
        """
        self._scope(args)
        after = typ.cast("int", args["after"])
        revision = typ.cast("int", args["annotationRevision"])
        current = await self.store.annotations.current_revision()
        result: Frame = {"workspaceId": self.store.workspace_id, "resetRequired": False}
        if after > await self.store.current_cursor() or revision > current:
            return {**result, "resetRequired": True}
        result["events"] = await replay(self.store, self.board, after)
        if current != revision:
            result.update(await self.annotations({}))
        return result

    async def annotations(self, _args: Frame) -> Frame:
        """Read the annotation sidecar atomically.

        Returns
        -------
        dict
            All local annotations and their revision.
        """
        annotations, revision = await self.store.annotations.read_snapshot()
        return {
            "workspaceId": self.store.workspace_id,
            "annotations": annotations,
            "revision": revision,
        }

    async def update(self, args: Frame) -> Frame:
        """Commit a revision-guarded edit and notify browser subscribers.

        Returns
        -------
        dict
            Saved state including a new revision.

        Raises
        ------
        ToolError
            For invalid, missing or conflicting edits.
        """
        self._scope(args)
        task = str(args["taskId"])
        edit = typ.cast(
            "TaskAnnotationEdit", {k: args[k] for k in ("status", "note") if k in args}
        )
        if not edit or not is_safe_session_id(task):
            raise ToolError(Status.BAD_REQUEST, "Invalid task edit.")
        if len(msgspec.json.encode({"taskId": task, **edit})) > _MAX_EDIT:
            raise ToolError(Status.REQUEST_ENTITY_TOO_LARGE, "Edit too large.")

        async def check_revision() -> None:
            """Reject stale writes while holding the shared writer lock.

            Raises
            ------
            ToolError
                When another editor committed first.
            """
            if (
                await self.store.annotations.current_revision()
                != args["expectedRevision"]
            ):
                raise ToolError(Status.CONFLICT, "Read annotations before retrying.")

        try:
            saved, revision = await commit_task_annotation(
                self.store,
                self.coordinator,
                self.publisher,
                TaskAnnotationCommand(task, edit, precondition=check_revision),
            )
        except TaskAnnotationNotFoundError:
            raise ToolError(Status.NOT_FOUND, "Unknown task.") from None
        except TaskAnnotationCapacityError:
            raise ToolError(Status.CONFLICT, "Annotation limit reached.") from None
        return {
            "workspaceId": self.store.workspace_id,
            "taskId": task,
            "annotation": saved,
            "revision": revision,
        }
