"""Serve snapshots, dashboard exports and inspector detail through Falcon."""

import datetime as dt
import typing as typ

import falcon
import msgspec

from ishiban import diagnostics
from ishiban.dashboard_dump import build_dashboard_dump
from ishiban.detail_pagination import parse_turn_cursor
from ishiban.diagnostics import ReadOutcome, identity_tag, record_read_outcome
from ishiban.inspector_api import requested_session_id
from ishiban.storage.collector_boundary import StorageUnavailableError

if typ.TYPE_CHECKING:
    from falcon import asgi

    from ishiban.board_presentation import BoardPresentation
    from ishiban.interface_state import InterfaceStateCookies
    from ishiban.storage import Store


LOGGER = diagnostics.get_logger(__name__)


type BoardSurface = typ.Literal["snapshot", "session", "export", "events"]
_OWNER_FAILURES: dict[BoardSurface, ReadOutcome] = {
    "snapshot": "session_binding.owners.snapshot",
    "session": "session_binding.owners.session",
    "export": "session_binding.owners.export",
    "events": "session_binding.owners.events",
}


def report_owner_failure(
    workspace_id: str, batch_size: int, *, surface: BoardSurface
) -> None:
    """Report one failed board response without logging SQL or identifiers."""
    record_read_outcome(_OWNER_FAILURES[surface])
    LOGGER.warning(
        "operation=session_binding.owners category=storage_unavailable "
        f"surface={surface} batch_size={batch_size} "
        f"workspace_tag={identity_tag(workspace_id)}",
    )


async def _board_snapshot(
    store: Store,
    board: BoardPresentation,
    *,
    surface: typ.Literal["snapshot", "export"],
) -> dict[str, object]:
    """Resolve owners before serving either snapshot or dashboard export.

    Returns
    -------
    dict[str, object]
        For example, both endpoints use the same capabilities for a peer.

    Raises
    ------
    falcon.HTTPServiceUnavailable
        If an ownership query fails and the snapshot would be misleading.
    """
    snapshot = await store.activity_snapshot()
    try:
        return await board.snapshot(snapshot)
    except StorageUnavailableError:
        report_owner_failure(
            store.workspace_id,
            len(typ.cast("list[object]", snapshot["sessions"])),
            surface=surface,
        )
        raise falcon.HTTPServiceUnavailable from None


class SnapshotResource:
    """Return one transactionally consistent snapshot and its replay cursor."""

    def __init__(
        self, store: Store, board: BoardPresentation, cookies: InterfaceStateCookies
    ) -> None:
        """Retain the reader; for example, serialize its immutable snapshot."""
        self.store = store
        self.board = board
        self.cookies = cookies

    async def on_get(self, req: asgi.Request, resp: asgi.Response) -> None:
        """Serve the snapshot; for example, include explicit collector health."""
        snapshot = await _board_snapshot(self.store, self.board, surface="snapshot")
        snapshot["interfaceState"] = msgspec.to_builtins(self.cookies.read(req))
        annotations, revision = await self.store.annotations.read_snapshot()
        snapshot["taskAnnotations"] = annotations
        snapshot["taskAnnotationRevision"] = revision
        resp.media = snapshot


class SessionResource:
    """Expose bounded provenance and paged turn records for inspection."""

    def __init__(self, store: Store, board: BoardPresentation) -> None:
        """Retain a reader without opening a long-lived transaction."""
        self.store = store
        self.board = board

    async def on_get(
        self, req: asgi.Request, resp: asgi.Response, session_id: str | None = None
    ) -> None:
        """Read a session; for example, unknown identities return HTTP 404.

        Raises
        ------
        falcon.HTTPNotFound
            If the requested session identity is unknown.
        falcon.HTTPBadRequest
            If the supplied turn continuation is invalid or foreign.
        falcon.HTTPServiceUnavailable
            If the registry cannot resolve the session owner.
        """
        session_id = requested_session_id(req, session_id)
        try:
            after = parse_turn_cursor(
                req.get_param("turnCursor"), self.store.workspace_id, session_id
            )
        except ValueError as exc:
            raise falcon.HTTPBadRequest(description="Invalid turn cursor.") from exc
        detail = await self.store.detail(session_id, after)
        if detail is None:
            raise falcon.HTTPNotFound
        projection = msgspec.convert(detail["session"], type=dict[str, object])
        restored = (await self.store.restore_activity([projection]))[0]
        try:
            detail["session"] = (await self.board.sessions([restored]))[0]
        except StorageUnavailableError:
            report_owner_failure(self.store.workspace_id, 1, surface="session")
            raise falcon.HTTPServiceUnavailable from None
        resp.media = detail


class DashboardDumpResource:
    """Serve ``GET /.json`` with a read-only full JSON dump of the dashboard."""

    def __init__(self, store: Store, board: BoardPresentation) -> None:
        """Bind the dashboard dump resource to the workspace store."""
        self.store = store
        self.board = board

    async def on_get(self, _req: asgi.Request, resp: asgi.Response) -> None:
        """Return the full dashboard JSON dump without advancing the cursor.

        The observation snapshot is cursor-consistent; task annotations are
        read from the separate annotation sidecar and are not consistent with
        the observation cursor.
        """
        snapshot = await _board_snapshot(self.store, self.board, surface="export")
        annotations = await self.store.annotations.list_all()
        generated_at = (
            dt.datetime
            .fromtimestamp(self.store.wall_clock(), dt.UTC)
            .isoformat()
            .replace("+00:00", "Z")
        )
        resp.media = build_dashboard_dump(
            snapshot,
            annotations,
            generated_at=generated_at,
            workspace_slug=typ.cast("str | None", snapshot.get("workspaceSlug")),
        )
