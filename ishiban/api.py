"""Falcon read API and bounded replay of committed SQLite projections.

For example, start from ``/api/v1/snapshot`` and open ``/api/v1/events?after=N``
using the returned cursor. Every replay item retains its original projection.
"""

import asyncio
import contextlib
import re
import secrets
import typing as typ

import falcon
import msgspec
from falcon import asgi

from ishiban.activity_api import SessionActivityResource
from ishiban.batch_activity_api import BatchSessionActivityResource
from ishiban.detail_pagination import parse_turn_cursor
from ishiban.inspector_api import (
    AgentDetailsResource,
    PullRequestDetailsResource,
    publish_shared_defaults,
    requested_session_id,
)
from ishiban.interface_state import InterfaceStateCookies, InterfaceStateResource
from ishiban.lazy_activity import LazyActivity
from ishiban.public_projection import public_session
from ishiban.pull_request_details import PullRequestTitles
from ishiban.session_agent import SessionAgentDetails
from ishiban.session_recency_api import SessionRecencyResource
from ishiban.session_show import SessionShowReader

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.storage import Store

CURSOR_PATTERN = re.compile(r"[0-9]{1,19}\Z")
MAX_CURSOR = 9_223_372_036_854_775_807
HEARTBEAT_POLLS = 60
DEFAULT_BRANCH_SYNC_SECONDS = 60.0


def parse_cursor(header: str | None, query: str | None) -> int:
    """Parse a safe cursor with Last-Event-ID taking reconnect precedence.

    Returns
    -------
    int
        Validated journal position.

    Raises
    ------
    falcon.HTTPBadRequest
        If the cursor is not a supported nonnegative integer.

    Examples
    --------
    >>> parse_cursor("12", "2")
    12
    """
    value = query if query is not None else "0"
    if header is not None:
        value = header
    if CURSOR_PATTERN.fullmatch(value) is None:
        raise falcon.HTTPBadRequest(description="Cursor must be a nonnegative integer.")
    cursor = int(value)
    if cursor > MAX_CURSOR:
        raise falcon.HTTPBadRequest(description="Cursor exceeds the supported range.")
    return cursor


class Lifecycle:
    """Keep database connections and the cache sync inside the event loop."""

    def __init__(
        self,
        store: Store,
        activity: LazyActivity,
        show_reader: SessionShowReader,
        *,
        pr_reader: PullRequestTitles,
    ) -> None:
        """Retain the store and readers; dispose them at ASGI shutdown."""
        self.store = store
        self.activity = activity
        self.show_reader = show_reader
        self.pr_reader = pr_reader
        self._defaults_task: asyncio.Task[None] | None = None

    async def process_startup(
        self, scope: cabc.Mapping[str, object], event: cabc.Mapping[str, object]
    ) -> None:
        """Verify the schema and start the periodic default-branch sync."""
        _ = scope, event
        await self.store.initialize(migrate=False)
        self._defaults_task = asyncio.create_task(self._sync_defaults())

    async def _sync_defaults(self) -> None:
        """Publish inspector discoveries until the server shuts down."""
        while True:
            await publish_shared_defaults(self.store, self.pr_reader)
            await asyncio.sleep(DEFAULT_BRANCH_SYNC_SECONDS)

    async def process_shutdown(
        self, scope: cabc.Mapping[str, object], event: cabc.Mapping[str, object]
    ) -> None:
        """Stop the cache sync and release connections when the server exits."""
        _ = scope, event
        if self._defaults_task is not None:
            self._defaults_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._defaults_task
        await self.activity.close()
        await self.show_reader.close()
        await self.store.close()

    async def process_response(  # ruff: ignore[no-self-use] - Falcon callback; see developer guide.
        self,
        req: asgi.Request,
        resp: asgi.Response,
        resource: object | None,
        req_succeeded: bool,  # ruff: ignore[boolean-type-hint-positional-argument] - Falcon requires this positional flag.
    ) -> None:
        """Keep local rebuilds and live observations out of heuristic caches.

        For example, reloading after ``bun run build`` fetches the current
        unversioned JavaScript rather than yesterday's interaction handlers.
        """
        _ = req, resource, req_succeeded
        resp.set_header("Cache-Control", "no-store")


class SnapshotResource:
    """Return one transactionally consistent snapshot and its replay cursor."""

    def __init__(
        self, store: Store, workspace_slug: str | None, cookies: InterfaceStateCookies
    ) -> None:
        """Retain the reader; for example, serialize its immutable snapshot."""
        self.store = store
        self.workspace_slug = workspace_slug
        self.cookies = cookies

    async def on_get(self, req: asgi.Request, resp: asgi.Response) -> None:
        """Serve the snapshot; for example, include explicit collector health."""
        snapshot = await self.store.activity_snapshot()
        sessions = typ.cast("list[dict[str, object]]", snapshot["sessions"])
        snapshot["sessions"] = [public_session(session) for session in sessions]
        if self.workspace_slug is not None:
            snapshot["workspaceSlug"] = self.workspace_slug
        snapshot["interfaceState"] = msgspec.to_builtins(self.cookies.read(req))
        resp.media = snapshot


class SessionResource:
    """Expose bounded provenance and paged turn records for inspection."""

    def __init__(self, store: Store) -> None:
        """Retain a reader without opening a long-lived transaction."""
        self.store = store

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
        detail["session"] = public_session(restored)
        resp.media = detail


class EventsResource:
    """Replay bounded committed batches before continuously polling for updates."""

    def __init__(self, store: Store) -> None:
        """Retain the store; for example, query SQLite after every completed batch."""
        self.store = store

    async def on_get(self, req: asgi.Request, resp: asgi.Response) -> None:
        """Resume after the browser's Last-Event-ID when it is present."""
        cursor = parse_cursor(req.get_header("Last-Event-ID"), req.get_param("after"))
        resp.set_header("X-Accel-Buffering", "no")
        resp.sse = self.tail(cursor)

    async def tail(self, cursor: int) -> cabc.AsyncGenerator[asgi.SSEvent]:
        """Yield immutable post-commit events, with periodic comment heartbeats.

        For example, a client pausing between batches uses bounded memory and
        can resume the remaining journal after disconnecting.

        Yields
        ------
        asgi.SSEvent
            Committed replay items or heartbeat comments.
        """
        current_cursor = await self.store.current_cursor()
        if cursor > current_cursor:
            yield asgi.SSEvent(
                event="reset_required",
                json={"reason": "cursor_ahead", "workspaceId": self.store.workspace_id},
            )
            return
        idle = 0
        while True:
            rows = await self._current_views(cursor)
            for row in rows:
                cursor = int(str(row["cursor"]))
                category = "source" if row["source"] == "collector" else "observation"
                yield asgi.SSEvent(json=row, event=category, event_id=str(cursor))
            if rows:
                idle = 0
                continue
            idle += 1
            if idle >= HEARTBEAT_POLLS:
                yield asgi.SSEvent(comment="heartbeat")
                idle = 0
            await asyncio.sleep(0.25)

    async def _current_views(self, cursor: int) -> list[dict[str, object]]:
        """Overlay sidecar activity on one committed replay batch.

        For example, a restored failure changes the emitted view, not the
        journal row or its durable cursor.

        Returns
        -------
        list[dict[str, object]]
            Replay rows with current cached activity overlaid.
        """
        rows = await self.store.events(cursor, limit=100)
        session_rows = [row for row in rows if "sessionId" in row]
        projections = [
            msgspec.convert(row["projection"], type=dict[str, object])
            for row in session_rows
        ]
        views = await self.store.restore_activity(projections)
        for row, view in zip(session_rows, views, strict=True):
            row["projection"] = public_session(view)
        return rows


class HealthResource:
    """Distinguish process liveness from database readiness and source health."""

    def __init__(self, store: Store | None = None) -> None:
        """Select readiness when a store is supplied; otherwise report liveness."""
        self.store = store

    async def on_get(self, _req: asgi.Request, resp: asgi.Response) -> None:
        """Return HTTP 200 only after the requested local health check succeeds."""
        if self.store is not None:
            await self.store.events(0, limit=1)
        resp.media = {"status": "ok"}


def create_app(
    store: Store,
    assets: pathlib.Path | None = None,
    *,
    workspace_slug: str | None = None,
    cookie_secret: bytes | None = None,
) -> asgi.App:
    """Build the read-only ASGI application and optional same-origin static UI.

    For example, ``create_app(store, Path('dist'))`` serves a Bun-built board.

    Returns
    -------
    asgi.App
        Application with read-only API routes and optional static assets.
    """
    activity = LazyActivity(store.workspace_id, workspace_slug or store.workspace_id)
    show_reader = SessionShowReader(
        store.workspace_id, workspace_slug or store.workspace_id
    )
    agent_reader = SessionAgentDetails(
        store.workspace_id,
        workspace_slug or store.workspace_id,
        show_reader=show_reader,
    )
    title_reader = PullRequestTitles()
    cookies = InterfaceStateCookies(cookie_secret or secrets.token_bytes(32))
    app: asgi.App = asgi.App(
        middleware=[Lifecycle(store, activity, show_reader, pr_reader=title_reader)]
    )
    app.add_route("/api/v1/snapshot", SnapshotResource(store, workspace_slug, cookies))
    app.add_route("/api/v1/sessions/{session_id}", SessionResource(store))
    app.add_route("/api/v1/session-detail", SessionResource(store))
    app.add_route(
        "/api/v1/sessions/{session_id}/activity",
        SessionActivityResource(store, activity),
    )
    app.add_route("/api/v1/session-activity", SessionActivityResource(store, activity))
    app.add_route(
        "/api/v1/sessions/activity", BatchSessionActivityResource(store, activity)
    )
    app.add_route(
        "/api/v1/sessions/recency", SessionRecencyResource(store, show_reader)
    )
    app.add_route(
        "/api/v1/sessions/{session_id}/agent", AgentDetailsResource(store, agent_reader)
    )
    app.add_route("/api/v1/session-agent", AgentDetailsResource(store, agent_reader))
    app.add_route(
        "/api/v1/sessions/{session_id}/pull-requests",
        PullRequestDetailsResource(store, title_reader),
    )
    app.add_route(
        "/api/v1/session-pull-requests", PullRequestDetailsResource(store, title_reader)
    )
    app.add_route("/api/v1/interface-state", InterfaceStateResource(cookies))
    app.add_route("/api/v1/events", EventsResource(store))
    app.add_route("/health", HealthResource())
    app.add_route("/ready", HealthResource(store))
    if assets is not None and assets.is_dir():
        app.add_static_route("/", assets, fallback_filename="index.html")
    return app
