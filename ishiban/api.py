"""Falcon read API, bounded journal replay and task-annotation routes.

``create_app`` mounts ``TaskAnnotationsResource`` and shares one annotation
stream with ``EventsResource`` so annotation events join SSE journal replay
without advancing the cursor.
"""

import asyncio
import re
import secrets
import typing as typ

import falcon
import msgspec
from falcon import asgi

from ishiban.activity_api import SessionActivityResource
from ishiban.annotation_sse import drain_annotations, wait_for_annotation_or_poll
from ishiban.batch_activity_api import BatchSessionActivityResource
from ishiban.dashboard_dump import DashboardDumpResource
from ishiban.detail_pagination import parse_turn_cursor
from ishiban.health_api import HealthResource
from ishiban.inspector_api import (
    AgentDetailsResource,
    PullRequestDetailsResource,
    requested_session_id,
)
from ishiban.interface_state import InterfaceStateCookies, InterfaceStateResource
from ishiban.lazy_activity import LazyActivity
from ishiban.public_projection import public_session
from ishiban.pull_request_details import PullRequestTitles
from ishiban.session_agent import SessionAgentDetails
from ishiban.session_reads import ApiReaders, ReadCapabilities
from ishiban.session_recency_api import SessionRecencyResource
from ishiban.session_show import SessionShowReader
from ishiban.storage.session_queries import session_queries
from ishiban.task_annotations_api import AnnotationStream, TaskAnnotationsResource

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.storage import Store

CURSOR_PATTERN = re.compile(r"[0-9]{1,19}\Z")
MAX_CURSOR = 9_223_372_036_854_775_807
HEARTBEAT_POLLS = 60
SOURCE_EVENT_TYPES = {"collector": "source"}
type _AnnotationQueue = asyncio.Queue[dict[str, object] | None]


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
    """Keep the database connection lifetime inside Falcon's event loop."""

    def __init__(
        self,
        store: Store,
        activity: LazyActivity,
        show_reader: SessionShowReader,
    ) -> None:
        """Retain the store; for example, dispose it at ASGI shutdown."""
        self.store = store
        self.activity = activity
        self.show_reader = show_reader

    async def process_startup(
        self, scope: cabc.Mapping[str, object], event: cabc.Mapping[str, object]
    ) -> None:
        """Verify the collector-created schema before serving read-only requests."""
        _ = scope, event
        await self.store.initialize(migrate=False)

    async def process_shutdown(
        self, scope: cabc.Mapping[str, object], event: cabc.Mapping[str, object]
    ) -> None:
        """Release SQLAlchemy connections when the server exits."""
        _ = scope, event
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
        annotations, revision = await self.store.annotations.read_snapshot()
        snapshot["taskAnnotations"] = annotations
        snapshot["taskAnnotationRevision"] = revision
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

    def __init__(
        self, store: Store, annotations: AnnotationStream | None = None
    ) -> None:
        """Retain the store and optional shared annotation stream."""
        self.store = store
        self.annotations = annotations

    async def on_get(self, req: asgi.Request, resp: asgi.Response) -> None:
        """Resume after the browser's Last-Event-ID when it is present."""
        cursor = parse_cursor(req.get_header("Last-Event-ID"), req.get_param("after"))
        resp.set_header("X-Accel-Buffering", "no")
        resp.sse = self.tail(cursor)

    async def tail(self, cursor: int) -> cabc.AsyncGenerator[asgi.SSEvent]:
        """Yield immutable post-commit events, annotation updates, and heartbeats.

        For example, a client pausing between batches uses bounded memory and
        can resume the remaining journal after disconnecting.

        Yields
        ------
        asgi.SSEvent
            Committed replay items, annotation updates, or heartbeat comments.
        """
        current_cursor = await self.store.current_cursor()
        if cursor > current_cursor:
            yield self._reset_event("cursor_ahead")
            return
        annotation_queue = None
        baseline = None
        if self.annotations is not None:
            async with self.annotations.coordinator.commit_scope():
                annotations, revision = await self.store.annotations.read_snapshot()
                baseline = {
                    "workspaceId": self.store.workspace_id,
                    "annotations": annotations,
                    "revision": revision,
                }
                annotation_queue = self.annotations.broadcaster.register()
        try:
            if baseline is not None:
                yield asgi.SSEvent(event="annotation_baseline", json=baseline)
            async for event in self._stream_updates(cursor, annotation_queue):
                yield event
        finally:
            if self.annotations is not None and annotation_queue is not None:
                self.annotations.broadcaster.unregister(annotation_queue)

    async def _stream_updates(
        self,
        cursor: int,
        annotation_queue: _AnnotationQueue | None,
    ) -> cabc.AsyncGenerator[asgi.SSEvent]:
        """Interleave journal replay batches with live annotation broadcasts.

        Yields
        ------
        asgi.SSEvent
            Journal replay items, annotation updates, reset notices, or heartbeats.
        """
        idle = 0
        while True:
            annotation_events, needs_reset = drain_annotations(annotation_queue)
            for payload in annotation_events:
                yield asgi.SSEvent(event="annotation", json=payload)
            if needs_reset:
                yield self._reset_event("annotation_overflow")
                return
            rows = await self._current_views(cursor)
            for row in rows:
                cursor = int(str(row["cursor"]))
                category = SOURCE_EVENT_TYPES.get(row["source"], "observation")
                yield asgi.SSEvent(json=row, event=category, event_id=str(cursor))
            idle, event, should_stop = await self._idle_step(
                idle, annotation_queue, has_activity=bool(rows or annotation_events)
            )
            if event is not None:
                yield event
            if should_stop:
                return

    async def _idle_step(
        self,
        idle: int,
        annotation_queue: _AnnotationQueue | None,
        *,
        has_activity: bool,
    ) -> tuple[int, asgi.SSEvent | None, bool]:
        """Reset idle on replay, or wait for an annotation or heartbeat.

        Returns
        -------
        tuple[int, asgi.SSEvent | None, bool]
            Updated idle poll count, optional SSE event, and stream stop flag.
        """
        if has_activity:
            return 0, None, False
        if annotation_queue is None:
            await asyncio.sleep(0.25)
            received, payload = False, None
        else:
            received, payload = await wait_for_annotation_or_poll(annotation_queue)
        if received:
            if payload is None:
                return 0, self._reset_event("annotation_overflow"), True
            return 0, asgi.SSEvent(event="annotation", json=payload), False
        next_idle = idle + 1
        if next_idle >= HEARTBEAT_POLLS:
            return 0, asgi.SSEvent(comment="heartbeat"), False
        return next_idle, None, False

    def _reset_event(self, reason: str) -> asgi.SSEvent:
        """Build one workspace-scoped reset_required SSE event.

        Returns
        -------
        asgi.SSEvent
            The formatted reset event naming the workspace and reason.
        """
        return asgi.SSEvent(
            event="reset_required",
            json={"reason": reason, "workspaceId": self.store.workspace_id},
        )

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


def create_app(
    store: Store,
    assets: pathlib.Path | None = None,
    *,
    sources: ApiReaders | None = None,
    cookie_secret: bytes | None = None,
) -> asgi.App:
    """Build the read-only ASGI application and optional same-origin static UI.

    For example, ``create_app(store, Path('dist'))`` serves a Bun-built board.

    Returns
    -------
    asgi.App
        Application with read-only API routes and optional static assets.
    """
    sources = sources or ApiReaders()
    slug = sources.workspace_slug or store.workspace_id
    activity = LazyActivity(store.workspace_id, slug)
    show_reader = SessionShowReader(store.workspace_id, slug)
    readers = sources.bind(
        session_queries(store),
        ReadCapabilities(
            activity=activity.read,
            agent=SessionAgentDetails(
                store.workspace_id, slug, show_reader=show_reader
            ).read,
            recency=show_reader.read,
        ),
    )
    pr_details = PullRequestDetailsResource(store, PullRequestTitles())
    cookies = InterfaceStateCookies(cookie_secret or secrets.token_bytes(32))
    annotations = AnnotationStream()
    app: asgi.App = asgi.App(middleware=[Lifecycle(store, activity, show_reader)])
    app.add_route("/.json", DashboardDumpResource(store, sources.workspace_slug))
    app.add_route(
        "/api/v1/snapshot", SnapshotResource(store, sources.workspace_slug, cookies)
    )
    app.add_route(
        "/api/v1/task-annotations", TaskAnnotationsResource(store, annotations)
    )
    app.add_route("/api/v1/sessions/{session_id}", SessionResource(store))
    app.add_route("/api/v1/session-detail", SessionResource(store))
    activity_resource = SessionActivityResource(store, readers)
    app.add_route("/api/v1/sessions/{session_id}/activity", activity_resource)
    app.add_route("/api/v1/session-activity", activity_resource)
    app.add_route(
        "/api/v1/sessions/activity", BatchSessionActivityResource(store, readers)
    )
    app.add_route("/api/v1/sessions/recency", SessionRecencyResource(store, readers))
    app.add_route(
        "/api/v1/sessions/{session_id}/agent", AgentDetailsResource(store, readers)
    )
    app.add_route("/api/v1/session-agent", AgentDetailsResource(store, readers))
    app.add_route("/api/v1/sessions/{session_id}/pull-requests", pr_details)
    app.add_route("/api/v1/session-pull-requests", pr_details)
    app.add_route("/api/v1/interface-state", InterfaceStateResource(cookies))
    app.add_route("/api/v1/events", EventsResource(store, annotations))
    app.add_route("/health", HealthResource())
    app.add_route("/ready", HealthResource(store))
    if assets is not None and assets.is_dir():
        app.add_static_route("/", assets, fallback_filename="index.html")
    return app
